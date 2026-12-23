"""Bounded Wikidata metadata collection; review-only staging, never a graph importer."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

from . import config
from .db import name_key
from .http import Blocked, Fetcher, FetchError
from .runner import RunContext

POLICY = "https://www.wikidata.org/wiki/Wikidata:Data_access"
TERMS = "https://www.wikidata.org/wiki/Wikidata:Licensing"
ROSTER = config.WORK_ROOT / "work/editorial/artist_enrichment_roster.json"
DIMENSIONS = ("identity", "dates", "movements", "media", "works", "holdings", "exhibitions", "explanation_sources")
PROPERTIES = {
    "P569": "birth", "P570": "death", "P135": "movement", "P27": "citizenship",
    "P937": "place_of_activity", "P106": "occupation", "P800": "notable_work",
    "P214": "VIAF", "P245": "ULAN", "P31": "instance_of", "P101": "field_of_work",
    "P170": "creator", "P195": "collection", "P186": "material", "P136": "genre",
    "P571": "inception", "P276": "location", "P361": "part_of", "P279": "subclass_of",
}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def scratch_root():
    name = os.environ.get("ARTREND_SCRATCH", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{7,99}", name):
        raise ValueError("Set ARTREND_SCRATCH=ArtistEnrichment20261215 or an explicit unique scratch name (8+ characters)")
    base = (config.WORK_ROOT / "work/dev" / name).resolve()
    base.relative_to((config.WORK_ROOT / "work/dev").resolve())
    for path in (config.DB_PATH, config.RAW_ROOT, config.HTTP_CACHE, config.RUNS_ROOT):
        path.resolve().relative_to(base)
    output = base / "artist_enrichment"
    output.resolve().relative_to(base)
    return output


def load_roster(path=ROSTER):
    roster = json.loads(path.read_text(encoding="utf-8"))
    rows = roster["artists"]
    if len(rows) != 100 or len({r["sample_id"] for r in rows}) != 100:
        raise ValueError("Roster must contain exactly 100 distinct sample IDs")
    qids = [r["qid"] for r in rows if r.get("qid")]
    if len(set(qids)) != len(qids) or any(not re.fullmatch(r"Q[1-9][0-9]*", q) for q in qids):
        raise ValueError("Duplicate or invalid roster QID")
    return roster


def statements(entity):
    # Preserve snak types (including unknown/no value), date precision, calendars,
    # statement GUIDs, ranks, qualifiers and complete structured references.
    return {p: [s for s in values if s.get("rank") != "deprecated"]
            for p, values in entity.get("claims", {}).items() if p in PROPERTIES}


def item_ids(claims, prop):
    return list(dict.fromkeys(s.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id")
                             for s in claims.get(prop, [])
                             if isinstance(s.get("mainsnak", {}).get("datavalue", {}).get("value"), dict)
                             and s["mainsnak"]["datavalue"]["value"].get("id")))


def identity_matches(row, entity):
    names = [v["value"] for v in entity.get("labels", {}).values()]
    names += [v["value"] for values in entity.get("aliases", {}).values() for v in values]
    return entity.get("id") == row.get("qid") and bool(
        {name_key(n) for n in row["expected_names"]} & {name_key(n) for n in names})


def value_count(claims, prop):
    return sum(s.get("mainsnak", {}).get("snaktype") == "value"
               and "datavalue" in s.get("mainsnak", {}) for s in claims.get(prop, []))


def snapshot(entity, response):
    return {"source_id": "wikidata:" + entity["id"], "qid": entity["id"],
            "labels": entity.get("labels", {}), "aliases": entity.get("aliases", {}),
            "description_metadata": entity.get("descriptions", {}),
            "description_is_importance_explanation": False, "statements": statements(entity),
            "provenance": {"url": response.url, "final_url": response.final_url,
                           "fetched_at": response.fetched_at, "sha256": response.sha256,
                           "raw_path": response.raw_path,
                           "http_status": response.status, "license": "CC0", "terms_url": TERMS,
                           "policy_url": POLICY}, "pending_review": True}


class Collector:
    def __init__(self, ctx, root, roster, cap=350):
        self.ctx, self.root, self.roster, self.cap = ctx, root, roster, min(cap, 350)
        root.mkdir(parents=True, exist_ok=True)
        path = root / "state.json"
        self.state = json.loads(path.read_text()) if path.exists() else {
            "roster_sha256": digest(roster), "requests_accounted": 0, "outcomes": [],
            "entities": {}, "blocked": None}
        if self.state["roster_sha256"] != digest(roster):
            raise ValueError("Roster changed: use a new unique scratch")
        self.state.setdefault("resolutions", {})
        candidate_path = root.parent / "studio_coverage_candidates.json"
        self.local_candidates = {}
        if candidate_path.exists():
            source = json.loads(candidate_path.read_text())
            for candidate in source.get("rows", []):
                key = name_key(candidate.get("name", ""))
                external_ids = candidate.get("external_ids")
                for external_id in external_ids if isinstance(external_ids, list) else []:
                    if isinstance(external_id, str) and re.fullmatch(r"wikidata:Q[1-9][0-9]*", external_id):
                        self.local_candidates.setdefault(key, set()).add(external_id.split(":")[1])

    def checkpoint(self):
        save(self.root / "state.json", self.state)

    def get(self, qid, purpose, search_name=None):
        if qid in self.state["entities"]:
            return self.state["entities"][qid]
        if self.state["blocked"] or self.state["requests_accounted"] + 7 > self.cap:
            return None
        # Failed IDs are not repeatedly fetched on resume. A new scratch is an explicit retry.
        if any(o["qid"] == qid for o in self.state["outcomes"]):
            return None
        url = f"https://www.wikidata.org/wiki/Special:EntityData/{qid}.json"
        params = None
        if search_name:
            url = "https://www.wikidata.org/w/api.php"
            params = {"action": "wbsearchentities", "format": "json", "search": search_name,
                      "language": "en", "uselang": "en", "type": "item", "limit": 10}
        before = self.ctx.stats.get("http_requests", 0) + self.ctx.stats.get("http_errors", 0)
        outcome = {"qid": qid, "url": url, "purpose": purpose, "attempted_at": config.iso_now()}
        # Reserve maximum transport attempts + robots before I/O so interrupted
        # processes never reset their request allowance.
        self.state["requests_accounted"] += 4
        self.state["outcomes"].append(outcome)
        outcome["status"] = "interrupted_or_inflight"
        self.checkpoint()
        try:
            response = self.ctx.fetch(url, accept="application/json", params=params)
            if search_name:
                payload = response.json()
                outcome.update(status="search_results", candidates=payload.get("search", []),
                               truncated="search-continue" in payload, sha256=response.sha256,
                               raw_path=response.raw_path, fetched_at=response.fetched_at)
                return outcome
            entity = response.json().get("entities", {}).get(qid)
            if not entity or entity.get("missing") is not None or entity.get("id") != qid:
                raise ValueError("Entity missing or redirected; manual identity review required")
            result = snapshot(entity, response)
            self.state["entities"][qid] = result
            outcome.update(status="ok", sha256=response.sha256, fetched_at=response.fetched_at)
        except Blocked as exc:
            self.state["blocked"] = {"kind": exc.kind, "url": exc.url, "status": exc.status, "detail": exc.detail}
            outcome.update(status="blocked", reason=str(exc))
            result = None
        except (FetchError, ValueError, KeyError) as exc:
            outcome.update(status="error", reason=str(exc))
            result = None
        finally:
            after = self.ctx.stats.get("http_requests", 0) + self.ctx.stats.get("http_errors", 0)
            # Counting errors as well as responses deliberately overcounts HTTP
            # errors but also accounts for Fetcher's transport failures.
            self.state["requests_accounted"] += max(1, after - before) - 4
            self.checkpoint()
        return result

    def resolve_identity(self, row):
        key = row["sample_id"]
        if key in self.state["resolutions"]:
            return self.state["resolutions"][key].get("qid")
        qid = row.get("qid")
        local = set()
        for name in row["expected_names"]:
            local.update(self.local_candidates.get(name_key(name), set()))
        if len(local) == 1:
            qid = next(iter(local))
        candidate = self.get(qid, "artist_identity") if qid else None
        if candidate and identity_matches({**row, "qid": qid}, {"id": qid, **candidate}) and "Q5" in item_ids(candidate["statements"], "P31"):
            self.state["resolutions"][key] = {
                "qid": qid, "status": "label_alias_human_candidate_unverified",
                "candidate_basis": "local_explicit_external_id" if local else "editorial_roster",
                "provenance": candidate["provenance"], "pending_review": True}
            self.checkpoint()
            return qid
        if qid and candidate is None:
            return qid
        outcome = self.get("search:" + key, "identity_discovery", search_name=row["name"])
        if not outcome:
            return None
        expected = {name_key(n) for n in row["expected_names"]}
        candidates = [c["id"] for c in outcome["candidates"]
                      if re.fullmatch(r"Q[1-9][0-9]*", c.get("id", ""))
                      and expected.intersection({name_key(c.get("label", "")),
                                                 name_key(c.get("match", {}).get("text", ""))})]
        candidates = list(dict.fromkeys(candidates))
        resolution = {"qid": None, "status": "ambiguous_or_unresolved", "candidates": candidates,
                      "search_provenance": outcome, "pending_review": True}
        if len(candidates) == 1 and not outcome["truncated"]:
            found = self.get(candidates[0], "discovered_identity")
            if found and identity_matches({**row, "qid": candidates[0]}, {"id": candidates[0], **found}) and "Q5" in item_ids(found["statements"], "P31"):
                resolution.update(qid=candidates[0], status="unique_label_alias_human_candidate_unverified")
        self.state["resolutions"][key] = resolution
        self.checkpoint()
        return resolution["qid"]

    def collect(self, limit=100, works_per_artist=2, label_limit=100):
        rows = []
        # Fetch all identities first: work-rich artists must not starve the sample.
        for row in self.roster["artists"][:limit]:
            resolved = self.resolve_identity(row)
            rows.append({**row, "qid": resolved})
        for row in rows:
            artist = self.state["entities"].get(row.get("qid"))
            if not artist or not identity_matches(row, {"id": artist["qid"], **artist}):
                continue
            for qid in item_ids(artist["statements"], "P800")[:works_per_artist]:
                self.get(qid, "notable_work")
        labels = []
        for record in list(self.state["entities"].values()):
            for prop in ("P135", "P186", "P136", "P195", "P106", "P27", "P937", "P31", "P101"):
                labels.extend(item_ids(record["statements"], prop))
        for qid in [q for q in dict.fromkeys(labels) if q not in self.state["entities"]][:label_limit]:
            self.get(qid, "taxonomy_label")
        self.checkpoint()


def collect_labels(root, state):
    """Resolve staged taxonomy labels in documented batches, under the same budget."""
    taxonomy = json.loads((root / "taxonomy.json").read_text())
    labels = state.setdefault("label_entities", {})
    missing = [n["source_id"].split(":", 1)[1] for n in taxonomy["nodes"]
               if not n.get("labels") and n["source_id"].split(":", 1)[1] not in labels]
    stats = {}
    fetcher = Fetcher("artist_enrichment_wikidata", "staged-labels", True, stats,
                      max_requests=max(1, 350 - state["requests_accounted"]), api_policy_url=POLICY)
    ctx = RunContext(None, "artist-enrichment-labels", "artist_enrichment_wikidata",
                     "incremental", {}, fetcher, stats)
    try:
        for offset in range(0, len(missing), 50):
            if state["blocked"] or state["requests_accounted"] + 7 > 350:
                break
            batch = missing[offset:offset + 50]
            before = stats.get("http_requests", 0) + stats.get("http_errors", 0)
            state["requests_accounted"] += 7
            outcome = {"purpose": "taxonomy_labels", "qids": batch,
                       "status": "interrupted_or_inflight", "attempted_at": config.iso_now()}
            state["outcomes"].append(outcome)
            save(root / "state.json", state)
            try:
                response = ctx.fetch("https://www.wikidata.org/w/api.php",
                                     params={"action": "wbgetentities", "format": "json",
                                             "ids": "|".join(batch), "props": "labels",
                                             "languages": "en|ko|ja|zh|fr|es|ar"},
                                     accept="application/json")
                payload = response.json()
                if "entities" not in payload:
                    raise ValueError("Missing entities in label response")
                for qid, entity in payload["entities"].items():
                    if qid in batch and "missing" not in entity:
                        labels[qid] = {"labels": entity.get("labels", {}),
                                       "provenance": {"url": response.url, "sha256": response.sha256,
                                                      "raw_path": response.raw_path,
                                                      "fetched_at": response.fetched_at}}
                outcome.update(status="ok", raw_path=response.raw_path, sha256=response.sha256)
            except Blocked as exc:
                state["blocked"] = {"kind": exc.kind, "url": exc.url, "status": exc.status}
                outcome.update(status="blocked", reason=str(exc))
            except (FetchError, ValueError) as exc:
                outcome.update(status="error", reason=str(exc))
            finally:
                after = stats.get("http_requests", 0) + stats.get("http_errors", 0)
                state["requests_accounted"] += max(1, after - before) - 7
                save(root / "state.json", state)
    finally:
        fetcher.cache.close()
        fetcher.s.close()


def audit_database(path, rows):
    """Only confirmed external-ID joins; never names, candidate aliases or writes."""
    audit = {"path": str(path), "status": "missing", "tables": [], "artists": {}}
    if not path.exists():
        return audit
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        audit.update(status="read_only_snapshot", tables=sorted(tables),
                     alt_ids_status="present" if "alt_ids" in tables else "absent; magazine schema uses aliases")
        required = {"entities", "aliases", "works", "events", "event_participants", "relationships"}
        if not required.issubset(tables):
            audit["status"] = "unsupported_schema_no_joins"
            return audit
        for row in rows:
            qid = row.get("qid")
            if not qid:
                continue
            matches = con.execute("SELECT * FROM entities WHERE entity_id IN ("
                                  "SELECT entity_id FROM entities WHERE id_namespace='wikidata' AND id_value=? AND verification_status='confirmed' "
                                  "UNION SELECT entity_id FROM aliases WHERE namespace='wikidata' AND external_id=? AND match_status='confirmed')",
                                  (qid, qid)).fetchall()
            if len(matches) != 1:
                candidates = con.execute(
                    "SELECT entity_id FROM entities WHERE id_namespace='wikidata' AND id_value=? "
                    "UNION SELECT entity_id FROM aliases WHERE namespace='wikidata' AND external_id=?",
                    (qid, qid)).fetchall()
                audit["artists"][row["sample_id"]] = {
                    "status": "ambiguous_external_id" if matches else (
                        "external_id_present_not_verified" if candidates else "external_id_not_observed"),
                    "unverified_candidate_local_ids": [r[0] for r in candidates]}
                continue
            entity = dict(matches[0])
            eid = entity["entity_id"]
            works = [dict(r) for r in con.execute("SELECT * FROM works WHERE artist_entity_id=?", (eid,))]
            events = [dict(r) for r in con.execute("SELECT e.* FROM events e JOIN event_participants p USING(event_id) WHERE p.entity_id=? AND e.event_type='exhibition'", (eid,))]
            relationships = [dict(r) for r in con.execute("SELECT * FROM relationships WHERE subject_entity_id=? OR object_entity_id=?", (eid, eid))]
            aliases = [dict(r) for r in con.execute("SELECT * FROM aliases WHERE entity_id=?", (eid,))]
            audit["artists"][row["sample_id"]] = {"status": "verified_external_id", "entity": entity,
                "aliases": aliases, "works": works, "exhibitions": events, "relationships": relationships,
                "counts": {"identity": 1, "dates": sum(entity[k] is not None for k in ("birth_year", "death_year")),
                           "movements": None, "media": sum(bool(w["medium"]) for w in works),
                           "works": len(works), "holdings": sum(bool(w["holding_entity_id"]) for w in works),
                           "exhibitions": len(events), "explanation_sources": None}}
    finally:
        con.close()
    return audit


def export(root, roster, state, audit):
    entities = state["entities"]
    records, coverage, nodes, edges = [], [], {}, []
    for original in roster["artists"]:
        resolution = state.get("resolutions", {}).get(original["sample_id"])
        row = {**original, "qid": resolution["qid"]} if resolution else original
        rec = entities.get(row.get("qid"))
        matched = bool(rec and identity_matches(row, {"id": rec["qid"], **rec})
                       and "Q5" in item_ids(rec["statements"], "P31"))
        status = "label_alias_matched_unverified" if matched else ("qid_name_mismatch" if rec else "unresolved")
        claims = rec["statements"] if matched else {}
        works = [entities[q] for q in item_ids(claims, "P800")[:2] if q in entities]
        verified_works = [w for w in works if row["qid"] in item_ids(w["statements"], "P170")]
        prior = audit.get("artists", {}).get(row["sample_id"], {})
        counts = {"identity": int(matched), "dates": value_count(claims, "P569") + value_count(claims, "P570"),
                  "movements": value_count(claims, "P135"),
                  "media": sum(value_count(w["statements"], "P186") for w in verified_works),
                  "works": len(verified_works),
                  "holdings": sum(value_count(w["statements"], "P195") for w in verified_works),
                  "exhibitions": 0, "explanation_sources": 0}
        record = {"sample": row, "source_id": "wikidata:" + row["qid"] if row.get("qid") else "sample:" + row["sample_id"],
                  "identity_status": status, "identity_verified": False, "pending_review": True,
                  "existing_graph_uid": None, "existing_local_entity_id": prior.get("entity", {}).get("entity_id") if matched else None,
                  "snapshot": rec, "works": works,
                  "identity_resolution": resolution,
                  "work_creator_verified_ids": [w["source_id"] for w in verified_works]}
        records.append(record)
        cov = {"sample_id": row["sample_id"], "name": row["name"], "qid": row.get("qid"),
               "editorial_region": row["editorial_region"], "period": row["period"], "identity_status": status,
               "production_mapping": prior.get("status", audit["status"])}
        gaps = []
        for dimension in DIMENSIONS:
            before = prior.get("counts", {}).get(dimension)
            added = counts[dimension]
            cov[dimension + "_before"] = before
            cov[dimension + "_staged"] = added
            # Not a sum: overlap cannot be resolved before review. This is an
            # observed lower bound across local/staged evidence, not world coverage.
            cov[dimension + "_after_lower_bound"] = max(before or 0, added) if before is not None or added else None
            cov[dimension + "_status"] = "observed_pending_review" if added else ("local_only" if before else "not_observed")
            if not added and not before:
                gaps.append(dimension)
        cov["gaps"] = ";".join(gaps)
        coverage.append(cov)
        if matched:
            nodes[rec["source_id"]] = {"source_id": rec["source_id"], "proposed_class": "Artist", "pending_review": True, "existing_graph_uid": None}
            for subject in [rec] + verified_works:
                nodes.setdefault(subject["source_id"], {"source_id": subject["source_id"], "proposed_class": "Artwork", "pending_review": True, "existing_graph_uid": None})
                for prop, relation in PROPERTIES.items():
                    for target in item_ids(subject["statements"], prop):
                        tid = "wikidata:" + target
                        nodes.setdefault(tid, {"source_id": tid, "proposed_class": {"P135": "ArtMovement", "P186": "Material", "P195": "Collection", "P937": "Place", "P27": "Country", "P800": "Artwork", "P170": "Artist"}.get(prop, "Concept"), "pending_review": True, "existing_graph_uid": None})
                        edges.append({"source_id": f"{subject['source_id']}:{prop}:{target}", "subject": subject["source_id"], "object": tid,
                                      "property_id": prop, "proposed_relation": relation, "pending_review": True,
                                      "statement_ids": [s.get("id") for s in subject["statements"].get(prop, []) if target in item_ids({prop: [s]}, prop)],
                                      "provenance": subject["provenance"]})
    for node in nodes.values():
        qid = node["source_id"].split(":", 1)[1]
        snap = entities.get(qid) or state.get("label_entities", {}).get(qid)
        node["labels"] = snap["labels"] if snap else {}
        node["label_status"] = "fetched" if snap else "not_fetched_budgeted"
        node["label_provenance"] = snap.get("provenance") if snap else None
    edges = list({edge["source_id"]: edge for edge in edges}.values())
    save(root / "records.json", records)
    save(root / "production_audit.json", audit)
    save(root / "taxonomy.json", {"nodes": list(nodes.values()), "edges": edges})
    save(root / "import_bundle.json", {"stage_only": True, "pending_review": True, "automatic_merge": False,
         "schema_approval_required": True, "immediately_importable": False,
         "proposed_taxonomy_requires_schema_extension": True,
         "compatible_artist_attrs_candidates": [
             {"source_id": r["source_id"], "existing_graph_uid": None,
              "attrs_merge_patch": {"movements": item_ids(r["snapshot"]["statements"], "P135")},
              "application_rule": "Review source IDs; parse existing attrs JSON, preserve existing keys and values, then merge and serialize. Never replace attrs wholesale.",
              "pending_review": True, "requires_verified_graph_mapping": True}
             for r in records if r["identity_status"] == "label_alias_matched_unverified"],
         "class_mappings": {c: c for c in sorted({n["proposed_class"] for n in nodes.values()})},
         "relation_mappings": PROPERTIES, "records": records, "nodes": list(nodes.values()), "edges": edges,
         "source_snapshots": list(entities.values()), "terms_urls": [TERMS, POLICY]})
    with (root / "coverage.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(coverage[0]))
        writer.writeheader()
        writer.writerows(coverage)
    files = ("records.json", "production_audit.json", "taxonomy.json", "import_bundle.json", "coverage.csv", "state.json")
    manifest = {"sample_type": roster["sample_type"], "sample_count": len(records),
                "matched_unverified": sum(r["identity_status"] == "label_alias_matched_unverified" for r in records),
                "snapshot_count": len(entities), "nodes": len(nodes), "edges": len(edges),
                "requests_accounted": state["requests_accounted"], "request_cap": 350,
                "blocked": state["blocked"], "outcomes": state["outcomes"], "terms_urls": [TERMS, POLICY],
                "coverage_gaps": [{"sample_id": c["sample_id"], "gaps": c["gaps"]} for c in coverage if c["gaps"]],
                "limitations": ["Editorial sample, not a definitive global canon", "Identity label match is not verified identity or merge approval",
                                "Editorial region is not citizenship", "Zero staged counts mean not observed, never absence in the world",
                                "Descriptions are metadata, not importance explanations", "Exhibitions and explanations require independent official sources",
                                "After counts are lower bounds, not deduplicated totals", "No Studio UID mapping is inferred from SQLite entity IDs"],
                "files": {f: hashlib.sha256((root / f).read_bytes()).hexdigest() for f in files}}
    save(root / "manifest.json", manifest)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("collect", "labels", "export", "validate"))
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--max-requests", type=int, default=350)
    parser.add_argument("--label-limit", type=int, default=100)
    parser.add_argument("--production-db", type=Path, default=config.WORK_ROOT / "db/artrend_magazine.sqlite")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 100 or not 4 <= args.max_requests <= 350 or not 0 <= args.label_limit <= 100:
        parser.error("limit must be 1..100; max-requests 4..350; label-limit 0..100")
    root = scratch_root()
    roster = load_roster()
    root.mkdir(parents=True, exist_ok=True)
    if args.command == "collect":
        stats = {}
        fetcher = Fetcher("artist_enrichment_wikidata", "staged", True, stats,
                          max_requests=args.max_requests, api_policy_url=POLICY)
        ctx = RunContext(None, "artist-enrichment", "artist_enrichment_wikidata", "incremental", {}, fetcher, stats)
        try:
            collector = Collector(ctx, root, roster, args.max_requests)
            collector.collect(args.limit, label_limit=args.label_limit)
            state = collector.state
        finally:
            fetcher.cache.close()
            fetcher.s.close()
    else:
        state = json.loads((root / "state.json").read_text())
        if state["roster_sha256"] != digest(roster):
            raise ValueError("Roster differs from stage")
    if args.command == "labels":
        collect_labels(root, state)
    if args.command == "validate":
        manifest = json.loads((root / "manifest.json").read_text())
        for filename, expected in manifest["files"].items():
            if hashlib.sha256((root / filename).read_bytes()).hexdigest() != expected:
                raise ValueError("Artifact hash mismatch: " + filename)
        with (root / "coverage.csv").open(newline="", encoding="utf-8") as stream:
            if len(list(csv.DictReader(stream))) != 100:
                raise ValueError("Coverage must contain 100 artists")
        if state["requests_accounted"] > 350:
            raise ValueError("Request allowance exceeded")
        print("Validated staged artifacts: 100 coverage rows; no import performed")
        return
    resolved_rows = [{**r, "qid": state.get("resolutions", {}).get(r["sample_id"], {}).get("qid", r.get("qid"))}
                     for r in roster["artists"]]
    save(root / "resolved_roster.json", {**roster, "artists": resolved_rows, "pending_review": True})
    audit = audit_database(args.production_db, resolved_rows)
    manifest = export(root, roster, state, audit)
    print(json.dumps({k: manifest[k] for k in ("sample_count", "matched_unverified", "snapshot_count", "requests_accounted", "blocked")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
