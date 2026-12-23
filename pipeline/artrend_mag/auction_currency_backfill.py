"""Draft missing-currency evidence from exact, public Phillips lot URLs only.

This verifier never applies a manifest, changes auction rows, or retains pages.
A blocked source stops the run; redirects and transient failures are not retried.
Retry-After is recorded and respected by making no subsequent requests after it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests
from bs4 import BeautifulSoup

from . import auction_enrichments as E
from .config import WORK_ROOT, iso_now
from .http import BLOCK_STATUSES, CHALLENGE_MARKERS, Blocked, FetchError, Fetcher
from .market import AUCTION_DB, clean_artist

USER_AGENT = "ARTRENDResearchBot/0.1 (+contact: cnesg@users.noreply.github.com)"
DEFAULT_OUT_DIR = WORK_ROOT / "work" / "audit" / "currency_backfill"
OUTCOMES = ("validated", "unresolved", "blocked", "budget_not_processed")
MAX_HTML_CHARS = 8_000_000
_MONTHS = {name: index for index, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"), 1)}
_PUNCTUATION = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "‑": "-"})
_SCALAR = r'"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null'
_LOT_HEADING = re.compile(r"(?:Lot\s+)?([1-9][0-9]*)[\s✱Ο◆\ufe0e\ufe0f]*", re.I)


class RequestBudgetExhausted(FetchError):
    pass


def canonical_lot_url(url: str) -> tuple[str, str]:
    """Only canonical public HTML lot identities, never APIs or discovery URLs."""
    if not isinstance(url, str) or url != url.strip():
        raise ValueError("original lot URL must be a trimmed string")
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname not in {"phillips.com", "www.phillips.com"}
            or parts.username is not None or parts.password is not None or parts.port not in (None, 443)
            or parts.query or parts.fragment or any(ord(c) < 33 for c in url)):
        raise ValueError("not an exact official public Phillips lot URL")
    path = parts.path[:-1] if parts.path.endswith("/") else parts.path
    match = re.fullmatch(r"/detail/(?:[^/?#]+/)+([1-9][0-9]*)", path)
    decoded = unquote(path)
    if (match is None or decoded != path or any(p in {".", ".."} for p in path.split("/"))
            or ".data" in path.lower()):
        raise ValueError("original URL must end in an unambiguous numeric /detail/ lot identity")
    return "https://www.phillips.com" + path, match.group(1)


class _SingleAttemptSession(requests.Session):
    """Constrain Fetcher's transport without changing its process-wide settings."""

    def __init__(self, owner, urls):
        super().__init__()
        self.owner = owner
        self.urls = frozenset(urls)
        self.robots_urls = frozenset(
            f"https://{urlsplit(url).netloc}/robots.txt" for url in self.urls)
        self.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en"})
        self.trust_env = False  # No implicit .netrc authentication or proxy credentials.
        self.last_request = {}
        self.request_count = 0

    def get(self, url, **kwargs):
        if url not in self.urls and url not in self.robots_urls:
            raise FetchError("request outside the supplied official lot URLs and their robots.txt")
        if self.request_count >= self.owner.max_requests:
            raise RequestBudgetExhausted(f"request cap {self.owner.max_requests} reached")
        host = urlsplit(url).netloc
        last = self.last_request.get(host)
        if last is not None:
            delay = self.owner._interval(url) - (time.monotonic() - last)
            if delay > 0:
                time.sleep(delay)
        self.last_request[host] = time.monotonic()
        self.request_count += 1  # Count attempts, including robots, errors and blocked responses.
        kwargs["allow_redirects"] = False
        try:
            response = super().get(url, **kwargs)
        except requests.RequestException as exc:
            # FetchError deliberately escapes Fetcher's built-in request retry loop.
            if url in self.robots_urls:
                raise Blocked("robots_unavailable", url, None, f"single-attempt {type(exc).__name__}") from exc
            raise FetchError(f"single-attempt {type(exc).__name__}: {url}") from exc
        status = response.status_code
        if status in BLOCK_STATUSES:
            raise Blocked("http_block", url, status)
        if status in (429, 503):
            raise Blocked("rate_limited", url, status,
                          f"Retry-After={response.headers.get('Retry-After')}; stopped without retry")
        head = response.content[:4000].decode("utf-8", "ignore")
        if len(response.content) < 60000 and any(marker in head for marker in CHALLENGE_MARKERS):
            raise Blocked("challenge_page", url, status)
        if url in self.robots_urls and (300 <= status < 400 or status >= 500):
            raise Blocked("robots_unavailable", url, status, "redirect/error; stopped without retry")
        if 300 <= status < 400:
            raise FetchError(f"redirect_not_followed HTTP {status}: {url}")
        if status >= 500:
            raise FetchError(f"single-attempt HTTP {status}: {url}")
        return response


class PublicLotFetcher(Fetcher):
    """Reuse Fetcher's robots, pacing and response handling, with no disk cache.

    Fetcher.__init__ opens a shared writable cache, so this restricted subclass
    initializes its state locally. Its inherited get() still uses store_raw=False,
    but its transport prevents that method's retries, redirects and cap overshoot.
    """

    def __init__(self, urls, max_requests=100):
        if type(max_requests) is not int or max_requests < 0:
            raise ValueError("max_requests must be a nonnegative integer")
        urls = tuple(urls)
        for url in urls:
            canonical_lot_url(url)
        self.source_id = "phillips_currency_verification"
        self.run_stamp = iso_now()
        self.store_raw = False
        self.stats = {}
        self.max_requests = max_requests
        self.api_policy_url = None
        self.min_interval = 3.0
        self._robots, self._robots_state, self._last = {}, {}, {}
        self.cache = sqlite3.connect(":memory:")
        self.cache.execute("CREATE TABLE c(url TEXT PRIMARY KEY, etag TEXT, last_modified TEXT, raw_path TEXT, "
                           "sha256 TEXT, content_type TEXT)")
        self.s = _SingleAttemptSession(self, urls)

    @property
    def request_count(self):
        return self.s.request_count

    def allowed(self, url):
        robots = self._load_robots(url)
        return bool(robots and robots.can_fetch(USER_AGENT, url))

    def _interval(self, url):
        robots = self._robots.get(urlsplit(url).netloc)
        delay = robots.crawl_delay(USER_AGENT) if robots else None
        return max(3.0, float(delay or 0))

    def get(self, url, *, accept="text/html", conditional=False, store=False):
        if conditional or store:
            raise ValueError("currency verification cannot cache or store raw pages")
        if self.request_count >= self.max_requests:
            raise RequestBudgetExhausted(f"request cap {self.max_requests} reached")
        # Robots consumes the same budget. Do not let Fetcher's generic cap error
        # misclassify a lot that was never requested after its robots check.
        if self.allowed(url) and self.request_count >= self.max_requests:
            raise RequestBudgetExhausted(f"request cap {self.max_requests} reached after robots.txt")
        return super().get(url, accept=accept, conditional=False, store=False)

    def close(self):
        self.s.close()
        self.cache.close()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON-LD field")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f"non-finite JSON-LD constant: {value}")


def _json_value(text):
    try:
        return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except RecursionError as exc:
        raise ValueError("excessively nested JSON-LD") from exc


def _object_sources(text):
    """Yield exact object substrings, respecting quoted/escaped braces."""
    starts, quoted, escaped = [], False, False
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "{":
            starts.append(index)
        elif char == "}" and starts:
            yield text[starts.pop():index + 1]


def _visible(element):
    for parent in [element, *element.parents]:
        if (parent.name in {"template", "script", "style", "noscript", "head"}
                or parent.has_attr("hidden") or str(parent.get("aria-hidden", "")).lower() == "true"
                or re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", str(parent.get("style", "")), re.I)):
            return False
    return True


def parse_public_html(html: str) -> dict:
    """Pure structural parsing. Keep exact JSON-LD text and decoded metadata."""
    if not isinstance(html, str) or not html.strip() or len(html) > MAX_HTML_CHARS:
        raise ValueError("empty, invalid or oversized public HTML")
    soup = BeautifulSoup(html, "html.parser")
    products = []
    for script in soup.find_all("script"):
        if str(script.get("type", "")).strip().lower() != "application/ld+json":
            continue
        source = script.string
        if not isinstance(source, str):
            raise ValueError("empty or malformed JSON-LD script")
        _json_value(source)  # Reject malformed JSON, duplicate keys, NaN and Infinity.
        for excerpt in _object_sources(source):
            value = _json_value(excerpt)
            types = value.get("@type")
            if types == "Product" or (isinstance(types, list) and "Product" in types):
                products.append({"value": value, "source": excerpt})
    metadata = {"description": [], "keywords": []}
    for meta in soup.find_all("meta"):
        name = str(meta.get("name", "")).strip().lower()
        if name in metadata:
            content = meta.get("content")
            if not isinstance(content, str) or not content.strip():
                raise ValueError("empty lot metadata")
            metadata[name].append(content)
    headings = ["".join(text for text in heading.strings if _visible(text.parent)).strip()
                for heading in soup.find_all("h2") if _visible(heading)]
    return {"products": products, "metadata": metadata, "headings": headings}


def _display(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("missing or ambiguous display text")
    return " ".join(unicodedata.normalize("NFC", value).translate(_PUNCTUATION).casefold().split())


def _scalar_excerpt(source, field, expected):
    pattern = re.compile(r'"' + re.escape(field) + r'"\s*:\s*(' + _SCALAR + r')')
    matches = [match.group() for match in pattern.finditer(source)
               if _json_value(match.group(1)) == expected]
    if len(matches) != 1 or len(matches[0]) > 300:
        raise ValueError(f"no unique bounded original JSON-LD excerpt for {field}")
    return matches[0]


def _nested_source(source, expected):
    matches = [excerpt for excerpt in _object_sources(source) if _json_value(excerpt) == expected]
    if len(matches) != 1:
        raise ValueError("ambiguous JSON-LD object evidence")
    return matches[0]


def _evidence(url, checked_at, excerpt):
    if not isinstance(excerpt, str) or not excerpt.strip() or len(excerpt) > 300:
        raise ValueError("evidence excerpt must contain at most 300 characters")
    excerpt = excerpt.strip()  # Still an exact substring of the decoded source value.
    return dict(url=url, checked_at=checked_at, excerpt=excerpt,
                sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest())


def validate_public_lot(target: dict, parsed: dict, *, final_url: str, checked_at: str) -> tuple[dict, dict]:
    """Pure fail-closed validation; only currency_after is learned from HTML."""
    if target.get("source_conflicts"):
        raise ValueError("original source conflict: " + "; ".join(target["source_conflicts"]))
    if target.get("house") != "Phillips" or target.get("currency") is not None or target.get("status") != "sold":
        raise ValueError("original row is not a sold missing-currency Phillips target")
    E._positive(target.get("price_native"), "original price_native")
    identity, sku = canonical_lot_url(target.get("source_url"))
    if canonical_lot_url(final_url)[0] != identity:
        raise ValueError("final lot URL identity mismatch")
    matches = [product for product in parsed["products"] if str(product["value"].get("sku")) == sku]
    if len(matches) != 1:
        raise ValueError("expected exactly one Product with the original numeric URL SKU")
    product, source = matches[0]["value"], matches[0]["source"]
    if product.get("sku") != sku:
        raise ValueError("Product SKU must be the exact original numeric identifier string")
    brand, offer = product.get("brand"), product.get("offers")
    if not isinstance(brand, dict) or not isinstance(brand.get("name"), str) or not isinstance(offer, dict):
        raise ValueError("missing or ambiguous Product brand/offers")
    if canonical_lot_url(offer.get("url"))[0] != identity:
        raise ValueError("canonical offer URL identity mismatch")
    if offer.get("availability") != "https://schema.org/SoldOut":
        raise ValueError("public offer is not SoldOut")
    E._positive(offer.get("price"), "public offer price")
    if offer["price"] != target["price_native"]:
        raise ValueError("public price differs from original native amount")
    currency = offer.get("priceCurrency")
    if not isinstance(currency, str) or currency not in E._CURRENCIES:
        raise ValueError("public currency is not an accepted uppercase ISO code")
    artist = clean_artist(target.get("artist_raw"))
    if (_display(artist) != _display(clean_artist(target.get("source_artist_raw")))
            or _display(artist) != _display(clean_artist(brand["name"]))):
        raise ValueError("exact original artist display mismatch")
    description, keywords = parsed["metadata"]["description"], parsed["metadata"]["keywords"]
    if len(description) != 1 or len(keywords) != 1:
        raise ValueError("expected unique description and keywords metadata")
    description, keywords = description[0], keywords[0]
    expected = "discover " + _display(artist) + "'s " + _display(target.get("title")) + " featured"
    if not re.match(re.escape(expected) + r"\b", _display(description)):
        raise ValueError("exact artist and artwork title absent from decoded meta-description")
    date_matches = list(re.finditer(r"\bAuction\s+([0-9]{1,2})\s+([A-Za-z]+)\s+([0-9]{4})\b", keywords, re.I))
    suffix = keywords[date_matches[0].end():].strip() if len(date_matches) == 1 else ""
    clock = re.fullmatch(r"(?:[1-9]|1[0-2])(?::[0-5][0-9])?\s*(?:AM|PM)", suffix, re.I)
    if len(date_matches) != 1 or (suffix and not clock):
        raise ValueError("missing or ambiguous Auction date in meta-keywords")
    day, month, year = date_matches[0].groups()
    if month.casefold() not in _MONTHS:
        raise ValueError("unrecognized public Auction month")
    sale_date = dt.date(int(year), _MONTHS[month.casefold()], int(day)).isoformat()
    if sale_date != target.get("sale_date"):
        raise ValueError("public sale date differs from original sale date")
    lot_headings = [(heading, _LOT_HEADING.fullmatch(heading)) for heading in parsed["headings"]]
    lot_headings = [(heading, match.group(1)) for heading, match in lot_headings if match]
    if len(lot_headings) != 1 or lot_headings[0][1] != target.get("lot_number"):
        raise ValueError("missing, ambiguous or mismatched visible numeric lot heading")
    offer_source, brand_source = _nested_source(source, offer), _nested_source(source, brand)
    excerpts = [_scalar_excerpt(source, "sku", sku), _scalar_excerpt(brand_source, "name", brand["name"])]
    excerpts.extend(_scalar_excerpt(offer_source, field, offer[field])
                    for field in ("price", "priceCurrency", "availability", "url"))
    # Metadata values are HTML-decoded by BeautifulSoup, never reconstructed prose.
    description_excerpt = description[:300]
    if not re.match(re.escape(expected) + r"\b", _display(description_excerpt)):
        raise ValueError("artist/title metadata cannot be evidenced in a bounded excerpt")
    excerpts.extend((description_excerpt, keywords[-300:]))
    record = {field: target[field] for field in E._FACTS}
    record.update(record_id="phillips-currency-" + str(target["source_lot_id"]), currency_before=None,
                  currency_after=currency, url=target["source_url"], verified_at=checked_at,
                  evidence=[_evidence(target["source_url"], checked_at, excerpt) for excerpt in excerpts],
                  notes="Public Product SKU, exact offer URL, SoldOut, native amount, artist display, "
                        "decoded artwork description, Auction date and visible lot heading checked. "
                        "Only missing currency is proposed; original facts and price basis are unchanged. "
                        "Original amount_usd is not FX evidence and is never used. "
                        "Evidence hashes cover exact UTF-8 excerpts, not pages.")
    E._validate_records([record])
    return record, dict(sku=sku, artist_display=brand["name"], title=target["title"], sale_date=sale_date,
                        lot_heading=lot_headings[0][0], price_native=offer["price"], currency=currency)


def verify_lot_html(target, html, *, final_url, checked_at):
    return validate_public_lot(target, parse_public_html(html), final_url=final_url, checked_at=checked_at)


def select_targets(con: sqlite3.Connection, existing_records=()) -> tuple[list, list]:
    """Read exact normalized/raw pairs, excluding manifested and registered IDs."""
    existing_records = E._validate_records(list(existing_records))
    tables = E._tables(con)
    manifested = {record["normalized_id"] for record in existing_records}
    registered = {row[0] for row in con.execute("SELECT normalized_id FROM auction_enrichment_registry")} \
        if "auction_enrichment_registry" in tables else set()
    columns = ",".join("n." + field for field in (*E._FACTS, "artist_raw", "currency", "status"))
    cursor = con.execute(
        "SELECT " + columns + ",r.lot_url AS source_url,r.artist_raw AS source_artist_raw "
        "FROM normalized_lots n LEFT JOIN raw_lots r ON n.source_lot_id=r.id "
        "AND typeof(n.source_lot_id)=typeof(r.id) "
        "WHERE n.house='Phillips' AND n.currency IS NULL AND n.status='sold' AND n.price_native>0 "
        "ORDER BY n.normalized_id")
    names = [column[0] for column in cursor.description]
    targets, excluded = [], []
    for values in cursor.fetchall():
        target = dict(zip(names, values))
        reasons = (["existing_manifest"] if target["normalized_id"] in manifested else [])
        reasons += ["registered_enrichment"] if target["normalized_id"] in registered else []
        if reasons:
            excluded.append(dict(source=_source_identity(target), reasons=reasons))
            continue
        try:
            target["source_conflicts"] = E._source_conflicts(con, target, tables)
        except (TypeError, ValueError, OverflowError) as exc:
            target["source_conflicts"] = [f"invalid original facts: {exc}"]
        targets.append(target)
    return targets, excluded


def _source_identity(target):
    return {field: target.get(field) for field in (*E._FACTS, "artist_raw", "source_url", "source_artist_raw")}


def _requests_used(fetcher, attempts):
    return max(attempts, getattr(fetcher, "request_count", 0), getattr(fetcher, "stats", {}).get("http_requests", 0))


def build_report(targets, fetcher, *, max_requests=100, existing_records=(), excluded=(), now=iso_now):
    """Inject a fetcher and clock for offline use; return a draft and full review."""
    if type(max_requests) is not int or max_requests < 0:
        raise ValueError("max_requests must be a nonnegative integer")
    existing_records = E._validate_records(list(existing_records))
    excluded = list(excluded)
    started_at = now()
    records, outcomes, attempts = [], [], 0
    stopped = None
    for target in targets:
        state = dict(source=_source_identity(target), outcome=None, reason=None,
                     provenance=dict(requested_url=target.get("source_url"), final_url=None, checked_at=None,
                                     http_status=None, fetched_at=None, evidence=[]))
        if stopped is not None:
            state.update(outcome="blocked", reason="not requested after source block", stopped_by=stopped)
        elif _requests_used(fetcher, attempts) >= max_requests:
            state.update(outcome="budget_not_processed", reason="request budget exhausted before lot request")
        else:
            try:
                if target.get("source_conflicts"):
                    raise ValueError("original source conflict: " + "; ".join(target["source_conflicts"]))
                canonical_lot_url(target.get("source_url"))
                attempts += 1
                response = fetcher.get(target["source_url"], accept="text/html", conditional=False, store=False)
                checked_at = now()
                state["provenance"].update(final_url=response.final_url, checked_at=checked_at,
                                            http_status=response.status, fetched_at=response.fetched_at)
                if response.status in BLOCK_STATUSES or response.status in (429, 503):
                    raise Blocked("rate_limited" if response.status in (429, 503) else "http_block",
                                  target["source_url"], response.status,
                                  f"Retry-After={response.headers.get('Retry-After')}; stopped without retry")
                if response.status != 200 or "html" not in response.content_type.lower():
                    raise ValueError("lot response is not successful public HTML")
                record, matched = verify_lot_html(target, response.text, final_url=response.final_url, checked_at=checked_at)
                E._validate_records([*existing_records, *records, record])
                records.append(record)
                state.update(outcome="validated", reason="all independent source checks matched", matched=matched,
                             record_id=record["record_id"])
                state["provenance"]["evidence"] = record["evidence"]
            except RequestBudgetExhausted as exc:
                state.update(outcome="budget_not_processed", reason=str(exc))
            except Blocked as exc:
                stopped = dict(normalized_id=target["normalized_id"], kind=exc.kind, url=exc.url,
                               status=exc.status, detail=exc.detail, checked_at=now())
                state.update(outcome="blocked", reason="source blocked; stopped without retry", stopped_by=stopped)
                state["provenance"].update(checked_at=stopped["checked_at"], http_status=exc.status, blocked_url=exc.url)
            except (FetchError, TypeError, ValueError, KeyError, OverflowError) as exc:
                state.update(outcome="unresolved", reason=str(exc))
        try:
            host = urlsplit(str(target.get("source_url") or "")).netloc
        except ValueError:
            host = ""
        state["provenance"]["robots_state"] = getattr(fetcher, "_robots_state", {}).get(host)
        outcomes.append(state)
    draft = dict(version=1, records=E._validate_records(records))
    report = dict(version=1, started_at=started_at, finished_at=now(), user_agent=USER_AGENT,
                  max_requests=max_requests, request_count=_requests_used(fetcher, attempts), lot_attempts=attempts,
                  target_count=len(outcomes), candidate_count=len(outcomes) + len(excluded),
                  excluded=excluded, excluded_count=len(excluded),
                  counts={outcome: sum(row["outcome"] == outcome for row in outcomes) for outcome in OUTCOMES},
                  rows=outcomes, stopped=stopped, store_raw=False, database_writes=False,
                  scope="Exact existing Phillips sold-positive missing-currency rows only; draft, not applied.")
    return draft, report


def _output_paths(out_dir, protected):
    root = Path(out_dir).resolve()
    paths = [root / "auction_enrichments.draft.json", root / "review_report.json"]
    protected = {Path(path).resolve() for path in protected}
    for path in paths:
        if path.is_symlink() or path.resolve() in protected or path.exists():
            raise ValueError(f"refusing to overwrite an existing or protected output: {path}")
    return root, paths


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=AUCTION_DB)
    parser.add_argument("--existing-registry", type=Path, default=E.REGISTRY_PATH)
    parser.add_argument("--max-requests", type=int, default=100,
                        help="total HTTP attempts, including robots.txt (default: 100)")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)
    con = fetcher = None
    try:
        if args.max_requests < 0:
            raise ValueError("max-requests must be nonnegative")
        root, paths = _output_paths(args.out_dir, (args.db, args.existing_registry, AUCTION_DB, E.REGISTRY_PATH))
        _, existing_records = E._load_registry(args.existing_registry)
        con = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
        targets, excluded = select_targets(con, existing_records)
        urls = []
        for target in targets:
            try:
                canonical_lot_url(target.get("source_url"))
            except ValueError:
                continue
            if not target.get("source_conflicts"):
                urls.append(target["source_url"])
        fetcher = PublicLotFetcher(urls, max_requests=args.max_requests)
        draft, report = build_report(targets, fetcher, max_requests=args.max_requests,
                                     existing_records=existing_records, excluded=excluded)
        report.update(database=str(args.db.resolve()), existing_registry=str(args.existing_registry.resolve()),
                      draft_manifest=str(paths[0]), review_report=str(paths[1]), sqlite_mode="ro")
        root.mkdir(parents=True, exist_ok=True)
        for path, value in zip(paths, (draft, report)):
            with path.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        # Reuse the authoritative on-disk manifest loader as well as its pure validator.
        E._load_registry(paths[0])
        print(json.dumps(dict(draft_manifest=str(paths[0]), review_report=str(paths[1]), counts=report["counts"],
                              request_count=report["request_count"]), ensure_ascii=False, sort_keys=True))
        return 0
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 2
    finally:
        if fetcher is not None:
            fetcher.close()
        if con is not None:
            con.close()


if __name__ == "__main__":
    raise SystemExit(main())
