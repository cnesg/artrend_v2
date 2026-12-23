"""Bounded, resumable Met metadata sample; staging only, never a graph import.

Run with ARTREND_SCRATCH=<name> python -m artrend_mag.artist_museum_enrichment.
Blocked checkpoints are terminal: resuming does not retry a blocked source.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from . import config
from .http import BLOCK_STATUSES, Blocked, FetchError, Fetcher
from .runner import RunContext

SOURCE = "met_artist_supplement"
POLICY = "https://metmuseum.github.io/"
SEARCH = "https://collectionapi.metmuseum.org/public/collection/v1.1/search"
DETAIL = "https://collectionapi.metmuseum.org/public/collection/v1/objects/"
MAX_REQUESTS = 350
MAX_ARTISTS = 100


def safe_child(root: Path, name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) or name in {".", ".."}:
        raise ValueError("Expected a single safe path component")
    path = root / name
    if path.is_symlink() or path.resolve().parent != root.resolve():
        raise ValueError("Symlink or escaping output path")
    return path


def output_root() -> Path:
    scratch = os.environ.get("ARTREND_SCRATCH", "")
    dev = config.WORK_ROOT / "work" / "dev"
    if dev.resolve() != config.WORK_ROOT.resolve() / "work" / "dev":
        raise ValueError("Scratch parent must not traverse symlinks")
    base = safe_child(dev, scratch)
    # Config is evaluated at import time; refuse stale or unsafe redirection.
    for path in (config.HTTP_CACHE, config.RAW_ROOT):
        if base.resolve() not in path.resolve().parents:
            raise ValueError("Set ARTREND_SCRATCH before starting Python")
    return safe_child(base, "museum")


def atomic_text(root: Path, name: str, text: str) -> None:
    target = safe_child(root, name)
    temporary = safe_child(root, name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(target)


def save_json(root: Path, name: str, data) -> None:
    atomic_text(root, name, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def qid(value):
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"Q[1-9][0-9]*", value):
        return value
    parsed = urlsplit(value)
    if parsed.scheme in {"http", "https"} and parsed.hostname in {"www.wikidata.org", "wikidata.org"}:
        match = re.fullmatch(r"/(?:wiki|entity)/(Q[1-9][0-9]*)/?", parsed.path)
        return match.group(1) if match else None
    return None


def name_key(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def identity(artist, obj):
    expected = qid(artist.get("qid"))
    actual = qid(obj.get("artistWikidata_URL"))
    names = [artist["name"]] + (artist.get("expected_names") or [])
    same_name = name_key(obj.get("artistDisplayName")) in {name_key(n) for n in names}
    if expected and actual == expected:
        status = "verified_id"
    elif actual and expected and actual != expected:
        status = "conflicting_id"
    elif same_name:
        status = "candidate"
    else:
        status = "unmatched"
    return {"sample_id": artist["sample_id"], "roster_qid": expected,
            "returned_qid": actual, "status": status, "manual_review": status != "verified_id",
            "original_identity_evidence": {key: obj.get(key) for key in
                ("artistDisplayName", "artistWikidata_URL", "artistULAN_URL", "artistRole",
                 "artistPrefix", "artistSuffix", "artistDisplayBio", "constituents")}}


def normalize_object(obj, artist, evidence):
    object_id = obj.get("objectID")
    if type(object_id) is not int or object_id <= 0:
        raise ValueError("Missing or invalid Met objectID")
    fields = ("title", "objectDate", "objectBeginDate", "objectEndDate", "medium", "classification",
              "objectName", "tags", "objectWikidata_URL", "objectURL", "accessionNumber", "creditLine",
              "repository", "department", "rightsAndReproduction", "isPublicDomain", "artistDisplayName",
              "artistWikidata_URL", "artistULAN_URL", "artistRole", "artistPrefix", "artistSuffix",
              "artistDisplayBio", "constituents")
    return {"id": f"met:object:{object_id}", "uid": None, "type": "CollectionArtwork",
            "source_id": SOURCE, "object_id": object_id,
            **{key: obj.get(key) for key in fields},
            "date_precision": ("source_reported_year_bounds" if any(
                obj.get(key) is not None for key in ("objectBeginDate", "objectEndDate")) else None),
            "date_bounds_note": "Source numeric bounds retained without inferring exact creation dates.",
            "metadata_license": "CC0", "image_rights": "not_assessed; no images downloaded",
            "sample_scope": "sample_not_exhaustive", "representative_work": False,
            "holding_claim": "source_reported; not proof of current display",
            "evidence": evidence, "artist_matches": [identity(artist, obj)]}


def import_bundle(works):
    mappings = []
    for work in works:
        linked_qids = set()
        for match in work["artist_matches"]:
            if match["status"] == "verified_id" and match["roster_qid"] not in linked_qids:
                linked_qids.add(match["roster_qid"])
                # Identity is verified, not unqualified authorship; preserve all attribution.
                mappings.append({"type": "COLLECTION_BY_ARTIST", "from_id": work["id"], "from_uid": None,
                                 "to_id": "wikidata:" + match["roster_qid"], "to_uid": None,
                                 "status": "proposed", "identity_status": "verified_id",
                                 "attribution_status": "pending_review",
                                 "attribution": match["original_identity_evidence"],
                                 "evidence": work["evidence"]})
        if work.get("repository"):
            mappings.append({"type": "HELD_BY", "from_id": work["id"], "from_uid": None,
                             "to_id": "met:museum", "to_uid": None, "status": "proposed",
                             "repository": work["repository"], "claim": work["holding_claim"],
                             "evidence": work["evidence"]})
    return {"staging_only": True, "studio_lookup_performed": False,
            "nodes": works, "mappings": mappings, "sample_scope": "sample_not_exhaustive"}


def load_roster(path):
    roster = json.loads(path.read_text(encoding="utf-8"))
    artists = roster.get("artists")
    if not isinstance(artists, list) or not artists:
        raise ValueError("Roster must contain artists")
    seen = set()
    for artist in artists:
        sid = artist.get("sample_id")
        if not isinstance(sid, str) or not sid or sid in seen:
            raise ValueError("Roster sample_id values must be nonempty unique strings")
        if not isinstance(artist.get("name"), str) or not artist["name"].strip():
            raise ValueError("Roster artist name missing")
        if not isinstance(artist.get("expected_names", []), list):
            raise ValueError("expected_names must be a list")
        seen.add(sid)
    return roster


class RequestBudget:
    """Guard the existing Fetcher transport, including robots, retries and redirects.

    Attempts are checkpointed *before* dispatch, so failed requests and interrupted
    calls consume budget too. Only the documented HTTPS API host is allowed.
    """
    def __init__(self, state, persist, clock=time.monotonic, sleep=time.sleep):
        self.state, self.persist = state, persist
        self.clock, self.sleep, self.last = clock, sleep, None

    def wrap(self, send):
        def guarded(request, **kwargs):
            parts = urlsplit(request.url)
            if parts.scheme != "https" or parts.netloc != "collectionapi.metmuseum.org":
                raise Blocked("off_source_redirect", request.url, None)
            if self.state["request_attempts"] >= MAX_REQUESTS:
                raise FetchError("Museum cumulative request cap reached")
            if self.last is not None:
                self.sleep(max(0, 3.0 - (self.clock() - self.last)))
            self.state["request_attempts"] += 1
            self.persist()
            self.last = self.clock()
            response = send(request, **kwargs)
            if response.status_code in BLOCK_STATUSES:
                raise Blocked("http_block", request.url, response.status_code)
            return response
        return guarded

    def install(self, fetcher):
        for prefix in ("https://", "http://"):
            adapter = fetcher.s.get_adapter(prefix)
            adapter.send = self.wrap(adapter.send)


def export(root, roster, state):
    works = sorted(state["works"].values(), key=lambda work: work["id"])
    save_json(root, "museum_works.json", {"sample_scope": "sample_not_exhaustive", "works": works})
    save_json(root, "import_bundle.json", import_bundle(works))
    buffer = io.StringIO()
    columns = ["sample_id", "name", "status", "search_total", "detail_attempts", "works", "verified_id",
               "candidate", "sample_scope", "error"]
    writer = csv.DictWriter(buffer, fieldnames=columns)
    writer.writeheader()
    for artist in roster["artists"][:state["limit"]]:
        progress = state["artists"].get(artist["sample_id"], {})
        matches = [m for work in works for m in work["artist_matches"] if m["sample_id"] == artist["sample_id"]]
        writer.writerow({"sample_id": artist["sample_id"], "name": artist["name"],
                         "status": progress.get("status", "not_attempted"), "search_total": progress.get("total"),
                         "detail_attempts": len(progress.get("attempted", [])), "works": len(matches),
                         "verified_id": sum(m["status"] == "verified_id" for m in matches),
                         "candidate": sum(m["status"] == "candidate" for m in matches),
                         "sample_scope": "sample_not_exhaustive", "error": progress.get("error")})
    atomic_text(root, "coverage.csv", buffer.getvalue())
    save_json(root, "source_manifest.json", {
        "source_id": SOURCE, "policy_url": POLICY, "search_endpoint": SEARCH, "detail_endpoint": DETAIL,
        "metadata_license": "CC0", "api_key_required": False, "images_downloaded": False,
        "state": state["status"], "errors": state["errors"], "request_attempts": state["request_attempts"],
        "request_cap": MAX_REQUESTS, "min_interval_seconds": 3, "limit": state["limit"],
        "sample_type": roster.get("sample_type"), "selection_rationale": roster.get("selection_rationale"),
        "roster_sha256": state["roster_sha256"], "robots": state.get("robots", {}),
        "sample_scope": "sample_not_exhaustive", "holding_claim": "source_reported; not proof of current display",
        "resume_policy": "Resume unfinished work; blocked source is terminal and never automatically retried.",
        "http_cache": "Existing Fetcher scratch cache only; no production or graph DB writes.",
        "updated_at": config.iso_now()})


def collect(ctx, root, roster, state):
    def persist():
        save_json(root, "checkpoint.json", state)

    def fetch_json(url, **kwargs):
        response = ctx.fetch(url, accept="application/json", store=False, conditional=False, **kwargs)
        raw_name = "raw-" + hashlib.sha256(response.content).hexdigest() + ".json"
        atomic_text(root, raw_name, response.content.decode("utf-8"))
        evidence = {"url": response.url, "final_url": response.final_url, "fetched_at": response.fetched_at,
                    "sha256": response.sha256, "raw_path": str(safe_child(root, raw_name).relative_to(config.WORK_ROOT))}
        return response.json(), evidence

    if state["status"] in {"blocked", "request_cap"}:
        export(root, roster, state)
        return state
    state["status"] = "running"
    try:
        for artist in roster["artists"][:state["limit"]]:
            sid = artist["sample_id"]
            progress = state["artists"].setdefault(sid, {"status": "pending", "attempted": []})
            if progress["status"] in {"complete", "error", "interrupted_search"}:
                continue
            if "ids" not in progress:
                # A killed search cannot safely be repeated under the one-search limit.
                if progress.get("search_attempted"):
                    progress.update(status="interrupted_search", error="Search interrupted; not retried")
                    state["errors"].append({"sample_id": sid, "error": progress["error"]})
                    persist()
                    continue
                progress["search_attempted"] = True
                persist()
                result, evidence = fetch_json(SEARCH, params={"artistOrCulture": "true", "q": artist["name"],
                                                              "limit": 3, "offset": 0})
                ids = result.get("objectIDs") or []
                if not isinstance(ids, list):
                    raise ValueError("Invalid search objectIDs")
                progress.update(ids=list(dict.fromkeys(i for i in ids if type(i) is int and i > 0))[:2],
                                total=result.get("total"), search_evidence=evidence)
                persist()
            for object_id in progress["ids"]:
                key = f"met:object:{object_id}"
                if key in state["works"]:
                    work = state["works"][key]
                    if not any(m["sample_id"] == sid for m in work["artist_matches"]):
                        work["artist_matches"].append(identity(artist, work))
                    persist()
                    continue
                if object_id in progress["attempted"]:
                    if not progress.get("error"):
                        progress["error"] = "Detail interrupted; not retried"
                        state["errors"].append({"sample_id": sid, "object_id": object_id,
                                                "error": progress["error"]})
                    continue
                progress["attempted"].append(object_id)
                persist()
                try:
                    obj, evidence = fetch_json(DETAIL + str(object_id))
                    if obj.get("objectID") != object_id:
                        raise ValueError("Detail objectID differs from requested object")
                    state["works"][key] = normalize_object(obj, artist, evidence)
                except (FetchError, ValueError, TypeError) as exc:
                    if state["request_attempts"] >= MAX_REQUESTS:
                        raise FetchError("Museum cumulative request cap reached") from exc
                    progress["error"] = str(exc)
                    state["errors"].append({"sample_id": sid, "object_id": object_id, "error": str(exc)})
                persist()
            progress["status"] = "error" if progress.get("error") else "complete"
            persist()
        state["status"] = "partial" if state["errors"] else "complete"
    except Blocked as exc:
        state["status"] = "blocked"
        state["errors"].append({"kind": exc.kind, "url": exc.url, "status": exc.status, "error": str(exc)})
    except (FetchError, ValueError, TypeError) as exc:
        state["status"] = "request_cap" if state["request_attempts"] >= MAX_REQUESTS else "partial"
        state["errors"].append({"error": str(exc)})
    finally:
        state["robots"] = dict(getattr(ctx.fetcher, "_robots_state", {}))
        persist()
        export(root, roster, state)
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--roster", type=Path,
                        default=config.WORK_ROOT / "work/editorial/artist_enrichment_roster.json",
                        help="Read-only roster JSON, including a resolved roster staged in scratch")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= MAX_ARTISTS:
        parser.error("--limit must be between 1 and 100")
    root = output_root()
    roster = load_roster(args.roster)
    fingerprint = hashlib.sha256(json.dumps(roster, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    root.mkdir(parents=True, exist_ok=True)
    checkpoint = safe_child(root, "checkpoint.json")
    state = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {
        "roster_sha256": fingerprint, "status": "pending", "request_attempts": 0,
        "artists": {}, "works": {}, "errors": [], "limit": args.limit}
    if state["roster_sha256"] != fingerprint:
        raise ValueError("Roster changed; refusing to mix checkpoints")
    state["limit"] = args.limit
    if state["status"] in {"blocked", "request_cap"}:
        export(root, roster, state)
        print(json.dumps({"state": state["status"], "output": str(root)}))
        return
    stats = {}
    fetcher = Fetcher(SOURCE, "artist-museum", False, stats, max_requests=MAX_REQUESTS,
                      api_policy_url=POLICY, min_interval=3.0)
    guard = RequestBudget(state, lambda: save_json(root, "checkpoint.json", state))
    guard.install(fetcher)
    ctx = RunContext(con=None, run_id="artist-museum", source_id=SOURCE, mode="incremental",
                     meta={"api_policy_url": POLICY}, fetcher=fetcher, stats=stats)
    try:
        collect(ctx, root, roster, state)
    finally:
        fetcher.cache.close()
        fetcher.s.close()
    print(json.dumps({"state": state["status"], "works": len(state["works"]), "output": str(root)}))


if __name__ == "__main__":
    main()
