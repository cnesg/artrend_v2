"""Bounded public-page Google Arts & Culture catalog; never an API or image crawler.

Only visible factual metadata is collected by default. Public, robots-checked
sitemaps extend discovery beyond the directory's initial alphabetical segment.
An observed page is not a publication, and this partial catalog is never complete.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit, urlunsplit

from lxml import etree

from .. import db
from ..config import iso_now
from ..http import Blocked, FetchError
from ._common import clean_text, soup

PARSER_VERSION = "google-arts-public-1"
SOURCE_ID = "google_arts_culture"
NAMESPACE = "src:google_arts_culture"
BASE = "https://artsandculture.google.com"
DIRECTORY_URL = BASE + "/partner"
SITEMAP_URL = BASE + "/sitemaps/artsandculture_google_com/sitemap-index.xml"
JAPAN_PARTNER_URL = BASE + "/partner/adachi-museum-of-art"
MAX_DETAIL_PAGES = 150
MAX_DETAILS_PER_DAY = 900
MAX_DISCOVERY_PAGES = 3
MAX_DISCOVERY_PER_DAY = 9
MAX_FRONTIER_PENDING = 5000
MAX_SITEMAP_FRONTIER = 1000
MAX_ATTEMPTS = 3
MAX_PAGE_BYTES = 4_000_000
# Public sitemap files may contain 50,000 URLs and be up to 50 MiB.
MAX_SITEMAP_BYTES = 50 * 1024 * 1024
DETAIL_KINDS = ("institution", "artist", "work")

SOURCES = [dict(
    source_id=SOURCE_ID, name="Google Arts & Culture (public factual catalog)",
    owner_group="Google Arts & Culture / contributing institutions", source_kind="museum",
    region_scope="GLOBAL", access_method="html", base_url=BASE, entry_url=DIRECTORY_URL,
    terms_url="https://www.google.com/policies/terms/", text_storage_policy="metadata_only",
    priority="P1", max_requests=170, min_interval=3,
    st_official_doc="public partner, artwork and artist HTML; public linked XML sitemaps for discovery only",
    st_collection_terms="metadata_only; factual labeled details and text hash only; no raw HTML or unlicensed prose",
    st_image_terms="unknown by default; no image downloads; record-specific CC0/public-domain URL or configured permission required",
    st_history="partial bounded discovery, not an exhaustive Google collection",
    st_incremental="durable initial frontier; 30-day detail refresh; capped retries and per-run/day budgets",
    notes="Directory initially exposes featured collections and an alphabetical segment only. First-seen/check dates are not publication dates.",
)]

# These labels are visible factual fields, not description/biography prose.
FACT_LABELS = {
    "title", "object title", "date created", "date", "year of production", "medium", "material",
    "physical dimensions", "dimensions", "type", "category", "external link", "creator", "painter",
    "artist", "artist name", "creator lifespan", "creator nationality", "creator gender",
    "creator birth place", "creator death place", "location created", "rights", "license",
    "copyright", "credit", "credit line", "collection", "holding institution",
}
CREATOR_LABELS = {"creator", "painter", "artist"}
RIGHTS_LABELS = {"rights", "license", "copyright"}
WORK_FIELDS = {
    "title": ("title",), "date_text": ("date created", "date"),
    "medium": ("medium", "material"), "classification": ("type", "category"),
}


def _detail_url(value, artist=False):
    """Return an observed public URL, kind and URL-derived identity, never a name key."""
    try:
        parsed = urlsplit(urljoin(BASE, value))
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme not in ("https", "http") or parsed.hostname != "artsandculture.google.com"
            or port or parsed.username or parsed.password):
        return None
    parts = parsed.path.strip("/").split("/")
    if len(parts) == 2 and parts[0] == "partner" and re.fullmatch(r"[\w%.-]+", parts[1]):
        slug = unquote(parts[1])
        if not re.fullmatch(r"[\w.-]+", slug):
            return None
        kind, key = "institution", "partner/" + slug
    elif len(parts) in (2, 3) and parts[0] in ("asset", "entity"):
        ident = parts[-1]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
            return None
        if parts[0] == "entity":
            if not artist and parse_qs(parsed.query).get("categoryId") != ["artist"]:
                return None
            kind = "artist"
        else:
            kind = "work"
        key = parts[0] + "/" + ident
    else:
        return None
    query = "categoryId=artist" if kind == "artist" else ""
    path = quote(unquote(parsed.path.rstrip("/")), safe="/-._~")
    return urlunsplit(("https", "artsandculture.google.com", path, query, "")), kind, key


def _sitemap_url(value):
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    prefixes = {
        "artsandculture.google.com": "/sitemaps/artsandculture_google_com/",
        "www.gstatic.com": "/culturalinstitute/sitemaps/artsandculture_google_com/",
    }
    prefix = prefixes.get(parsed.hostname)
    if (parsed.scheme == "https" and prefix and parsed.path.startswith(prefix)
            and parsed.path.endswith(".xml") and not parsed.query and not parsed.fragment
            and not port and not parsed.username and "/../" not in parsed.path):
        return value
    return None


def _external_url(value):
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme in ("https", "http") and parsed.hostname and not parsed.username and not parsed.password:
        return value
    return None


def _enqueue(ctx, url, kind=None, priority=50):
    if kind == "directory":
        key = "directory"
    elif kind == "sitemap":
        if not _sitemap_url(url):
            return False
        key = "sitemap:" + url
    else:
        parsed = _detail_url(url, artist=kind == "artist")
        if not parsed:
            return False
        url, kind, key = parsed
    old = ctx.con.execute(
        "SELECT 1 FROM source_records WHERE source_id=? AND record_key=?", (SOURCE_ID, key),
    ).fetchone()
    if not old and kind == "sitemap":
        count = ctx.con.execute("SELECT COUNT(*) FROM source_records WHERE source_id=? AND kind='sitemap'",
                                (SOURCE_ID,)).fetchone()[0]
        if count >= MAX_SITEMAP_FRONTIER:
            return False
    if not old and kind in DETAIL_KINDS:
        pending = ctx.con.execute(
            "SELECT COUNT(*) FROM source_records WHERE source_id=? AND kind IN ('institution','artist','work') "
            "AND checked_at IS NULL AND next_check_at IS NOT NULL", (SOURCE_ID,),
        ).fetchone()[0]
        if pending >= MAX_FRONTIER_PENDING:
            return False
    now = iso_now()
    ctx.con.execute(
        "INSERT INTO source_records(source_id,record_key,kind,source_url,priority,first_seen_at,last_seen_at,next_check_at) "
        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(source_id,record_key) DO UPDATE SET "
        "last_seen_at=excluded.last_seen_at, priority=MIN(source_records.priority,excluded.priority)",
        (SOURCE_ID, key, kind, url, priority, now, now, now),
    )
    return True


def _budget(ctx, kind):
    day = iso_now()[:10]
    key = f"{SOURCE_ID}:requests:{day}:{kind}"
    limit = MAX_DETAILS_PER_DAY if kind == "detail" else MAX_DISCOVERY_PER_DAY
    row = ctx.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    count = int(row[0]) if row else 0
    if count >= limit:
        return False
    ctx.con.execute(
        "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(count + 1)),
    )
    ctx.con.commit()
    return True


def _due(ctx, kinds):
    marks = ",".join("?" for _ in kinds)
    return ctx.con.execute(
        f"SELECT * FROM source_records WHERE source_id=? AND kind IN ({marks}) "
        "AND next_check_at IS NOT NULL AND next_check_at<=? AND attempts<? "
        "ORDER BY priority, checked_at IS NOT NULL, first_seen_at, record_key LIMIT 1",
        (SOURCE_ID, *kinds, iso_now(), MAX_ATTEMPTS),
    ).fetchone()


def collect(ctx):
    # No inherited source-wide raw-storage or documented-API exceptions apply.
    ctx.fetcher.api_policy_url = None
    ctx.fetcher.store_raw = False
    _enqueue(ctx, DIRECTORY_URL, "directory", 0)
    _enqueue(ctx, SITEMAP_URL, "sitemap", 1)  # published by this host's robots.txt
    _enqueue(ctx, JAPAN_PARTNER_URL, priority=0)
    ctx.con.commit()
    failures = 0
    for _ in range(MAX_DISCOVERY_PAGES):
        row = _due(ctx, ("directory", "sitemap"))
        if row is None or not _budget(ctx, "discovery"):
            break
        failures += not _visit(ctx, row)

    for index in range(MAX_DETAIL_PAGES):
        row = _due(ctx, DETAIL_KINDS)
        if row is None:
            break
        if row["priority"] > 2:
            # Do not spend the whole run on institutions: fetch their works and
            # explicit creators early, while continuing breadth across partners.
            # Expand the already discovered collections before adding more
            # institution introductions: nine detail slots per breadth slot.
            kind = ("institution" if index % 10 == 9 else
                    "artist" if index % 2 else "work")
            row = _due(ctx, (kind,)) or row
        if not _budget(ctx, "detail"):
            break
        failures += not _visit(ctx, row)
    ctx.con.commit()
    ctx.note("Partial Google Arts & Culture catalog: public HTML detail facts only; discovery/refresh frontier persists. "
             "Directory is not exhaustive; no images downloaded; observations are not publication dates.")
    if failures:
        raise FetchError(f"{failures} Google catalog pages failed; previous good records preserved; retry frontier stored")


def _visit(ctx, row):
    attempted = iso_now()
    ctx.con.execute(
        "UPDATE source_records SET last_attempt_at=? WHERE source_id=? AND record_key=?",
        (attempted, SOURCE_ID, row["record_key"]),
    )
    ctx.con.commit()
    response = None
    savepoint = False
    try:
        response = ctx.fetch(row["source_url"], store=False, conditional=False,
                             accept="application/xml,text/xml" if row["kind"] == "sitemap" else "text/html")
        limit = MAX_SITEMAP_BYTES if row["kind"] == "sitemap" else MAX_PAGE_BYTES
        if len(response.content) > limit:
            raise FetchError(f"response exceeds {limit}-byte processing limit")
        if response.status != 200:
            raise FetchError(f"HTTP {response.status}")
        final = response.final_url
        if row["kind"] == "sitemap":
            if not _sitemap_url(final):
                raise FetchError("sitemap redirected outside the public sitemap allowlist")
        elif row["kind"] == "directory":
            if final.split("?")[0].rstrip("/") != DIRECTORY_URL:
                raise FetchError("directory redirected to a different page")
        else:
            target = _detail_url(final, artist=row["kind"] == "artist")
            if not target or target[2] != row["record_key"]:
                raise FetchError("detail redirected to a different record")
        text = response.text
        text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        # Evidence stores a fetched-text hash, URL and check time, never HTML or prose.
        receipt = SimpleNamespace(url=row["source_url"], fetched_at=response.fetched_at,
                                  status=response.status, raw_path=None, sha256=text_hash)
        evidence_id = ctx.evidence(receipt, locator=f"public {row['kind']} facts checked={response.fetched_at}")
        ctx.con.execute("SAVEPOINT google_detail")
        savepoint = True
        if row["kind"] == "sitemap":
            details, complete = _parse_sitemap(ctx, row, response.content)
        else:
            doc = soup(text)
            # Offscreen carousel cards carry aria-hidden but still contain
            # public navigational links. They may seed discovery, never facts.
            discovered = _discover_links(ctx, doc, None if row["kind"] == "directory" else row)
            for hidden in doc.select("script,style,noscript,template,[hidden],[aria-hidden='true']"):
                hidden.decompose()
            if row["kind"] == "directory":
                if not discovered:
                    raise FetchError("directory contained no public partner links")
                details, complete = {"discovery_complete": False}, True
            else:
                details = _store_detail(ctx, row, doc, evidence_id, response.fetched_at)
                complete = True
        refresh_days = 7 if row["kind"] == "directory" else 90 if row["kind"] == "sitemap" else 30
        next_check = (_later(response.fetched_at, days=refresh_days) if complete else _later(attempted, hours=1))
        ctx.con.execute(
            "UPDATE source_records SET details_json=?,checked_at=?,next_check_at=?,status=?,attempts=0, "
            "http_status=?,text_sha256=?,evidence_id=?,last_error=NULL WHERE source_id=? AND record_key=?",
            (json.dumps(details, ensure_ascii=False), response.fetched_at, next_check,
             "collected" if complete else "pending", response.status, text_hash, evidence_id, SOURCE_ID, row["record_key"]),
        )
        ctx.con.execute("RELEASE google_detail")
        savepoint = False
        ctx.con.commit()
        ctx.count("fetched")
        if row["kind"] in DETAIL_KINDS:
            ctx.count("parsed")
        return True
    except (FetchError, Blocked, etree.XMLSyntaxError, ValueError) as exc:
        # Failed parser refreshes must not replace the last good metadata either.
        if savepoint:
            ctx.con.execute("ROLLBACK TO google_detail")
            ctx.con.execute("RELEASE google_detail")
        attempts = row["attempts"] + 1
        blocked = isinstance(exc, Blocked)
        if blocked:
            attempts = MAX_ATTEMPTS
        retry = _later(attempted, hours=6 * 2 ** (attempts - 1)) if attempts < MAX_ATTEMPTS else None
        ctx.con.execute(
            "UPDATE source_records SET status=?,attempts=?,next_check_at=?,http_status=?,last_error=? "
            "WHERE source_id=? AND record_key=?",
            ("blocked" if blocked else "failed", attempts, retry,
             getattr(exc, "status", None) or getattr(response, "status", None),
             clean_text(str(exc))[:500], SOURCE_ID, row["record_key"]),
        )
        ctx.con.commit()
        ctx.note(f"{row['record_key']}: {type(exc).__name__}; attempts={attempts}/{MAX_ATTEMPTS}")
        if blocked:
            raise
        return False


def _later(value, **delta):
    return (dt.datetime.fromisoformat(value) + dt.timedelta(**delta)).isoformat()


def _parse_sitemap(ctx, row, content):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = etree.fromstring(content, parser)
    name = etree.QName(root).localname
    if name not in ("sitemapindex", "urlset"):
        raise FetchError("not a public sitemap index/urlset")
    namespace = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locations = root.xpath("s:sitemap/s:loc/text()" if name == "sitemapindex" else "s:url/s:loc/text()",
                           namespaces=namespace)
    if not locations:
        raise FetchError("sitemap has no loc entries")
    previous = json.loads(row["details_json"])
    digest = hashlib.sha256(content).hexdigest()
    cursor = int(previous.get("cursor", 0)) if previous.get("cursor_sha256") == digest else 0
    # A leaf remains pending at its cursor when the bounded detail frontier fills.
    for index in range(cursor, len(locations)):
        url = locations[index].strip()
        if name == "sitemapindex":
            if _sitemap_url(url) and not _enqueue(ctx, url, "sitemap", 2):
                return {"cursor": index, "cursor_sha256": digest, "discovery_complete": False}, False
        elif _detail_url(url) and not _enqueue(ctx, url, priority=60):
            return {"cursor": index, "cursor_sha256": digest, "discovery_complete": False}, False
    return {"cursor": 0, "cursor_sha256": digest, "discovery_complete": False}, True


def _discover_links(ctx, doc, parent=None):
    found = 0
    first_work = True
    for link in doc.select("a[href]"):
        parsed = _detail_url(link["href"])
        if not parsed:
            continue
        url, kind, _ = parsed
        priority = 40 if kind == "institution" else 30
        if parent and parent["source_url"] == JAPAN_PARTNER_URL and kind == "work" and first_work:
            priority, first_work = 1, False
        if _enqueue(ctx, url, priority=priority):
            found += 1
    return found


def _rows(doc):
    rows = []
    for node in doc.select("li.XD0Pkb"):
        label_node = node.select_one("span.PUhAff")
        if label_node is None:
            continue
        label = clean_text(label_node.get_text()).rstrip(":")
        key = label.casefold()
        if key not in FACT_LABELS:
            continue
        text = clean_text(node.get_text(" ", strip=True))
        value = text[len(clean_text(label_node.get_text())):].strip()
        if key == "external link":
            link = node.select_one("a[href]")
            value = _external_url(link["href"] if link else value)
        if value:
            rows.append({"label": label, "value": value[:1000], "key": key, "node": node})
    return rows


def _field(rows, *keys):
    return next((row for key in keys for row in rows if row["key"] == key), None)


def _fact(label, value):
    return {"label": label, "value": value}


def _lifespan(value):
    parts = re.split(r"\s+[-–—]\s+", value)
    single = re.fullmatch(r"(Born|Died)\s+(.+)", value, re.I)
    if single:
        parts = [single[2], None] if single[1].casefold() == "born" else [None, single[2]]
    if len(parts) != 2:
        return None, None
    values = []
    for part in parts:
        if part is None:
            values.append(None)
            continue
        if re.fullmatch(r"\d{1,4}", part):
            values.append(part)
            continue
        parsed = None
        for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
            try:
                parsed = dt.datetime.strptime(part, fmt).date().isoformat()
                break
            except ValueError:
                continue
        values.append(parsed)
    return tuple(values)


def _year(value):
    return int(value.split("-")[0]) if value else None


def _entity(ctx, key, name, kind, evidence_id, refresh_name=True, **fields):
    entity_id = db.ensure_entity(
        ctx.con, entity_type="person" if kind == "artist" else "institution", name=name,
        namespace=NAMESPACE, id_value=key, source_id=SOURCE_ID, evidence_id=evidence_id, **fields,
    )
    if refresh_name:
        ctx.con.execute("UPDATE entities SET canonical_name=? WHERE entity_id=?", (name, entity_id))
    return entity_id


def _relations(ctx, doc, rows, evidence_id):
    relations = []
    # These are the page's explicit creator and contributing collection header,
    # not related-content cards or a guessed relationship from a partner listing.
    candidates = [(link, "artist", "Creator") for link in doc.select("header h2.SThaNc a[href]")]
    candidates.extend((link, "institution", "Contributing institution") for link in doc.select("header a.Kpczfc[href]"))
    for row in rows:
        if row["key"] in CREATOR_LABELS:
            candidates.extend((link, "artist", "Creator") for link in row["node"].select("a[href]"))
        elif row["key"] in ("holding institution", "collection"):
            candidates.extend((link, "institution", "Holding institution") for link in row["node"].select("a[href]"))
    candidates.sort(key=lambda item: item[2] != "Holding institution")
    seen = set()
    for link, kind, role in candidates:
        parsed = _detail_url(link["href"], artist=kind == "artist")
        if not parsed or parsed[1] != kind or parsed[2] in seen:
            continue
        name_node = link.select_one("h3") if kind == "institution" else link
        if name_node is None:
            name_node = link
        # Collection headers place the address after <br>; it is not part of the name.
        name = clean_text(name_node.get_text("\n", strip=True).split("\n")[0])
        if not name:
            continue
        _enqueue(ctx, parsed[0], kind, priority=2)
        seen.add(parsed[2])
        entity_id = _entity(ctx, parsed[2], name, kind, evidence_id, refresh_name=False)
        ctx.con.execute("UPDATE source_records SET entity_id=? WHERE source_id=? AND record_key=?",
                        (entity_id, SOURCE_ID, parsed[2]))
        relations.append({"id": entity_id, "label": f"{role}: {name}", "kind": kind})
    return relations


def _rights(ctx, row, doc, rows):
    statements = [item["value"] for item in rows if item["key"] in RIGHTS_LABELS | {"credit", "credit line"}]
    license_url = None
    rights_urls = []
    for item in rows:
        if item["key"] not in RIGHTS_LABELS:
            continue
        for link in item["node"].select("a[href]"):
            if not _external_url(link["href"]):
                continue
            if link["href"] not in rights_urls:
                rights_urls.append(link["href"])
            parsed = urlsplit(link["href"])
            if (parsed.scheme in ("https", "http") and parsed.hostname in ("creativecommons.org", "www.creativecommons.org")
                    and re.fullmatch(r"/publicdomain/(?:zero|mark)/1\.0(?:/deed\.[a-zA-Z_-]+)?/?", parsed.path)):
                license_url = link["href"]
    configured = getattr(ctx, "meta", {}).get("record_permissions", {}).get(row["record_key"], {})
    permission_url = _external_url(configured.get("evidence_url", ""))
    restricted = bool(re.search(r"all rights reserved|permission required|reuse (?:is )?(?:not permitted|prohibited)",
                                " ".join(statements), re.I))
    open_license = license_url if not restricted else None
    image_allowed = bool(open_license or (permission_url and configured.get("image") is True))
    # Public-domain artwork does not make the institution's explanatory prose
    # public domain. Description reuse needs its own explicit permission.
    text_allowed = bool(permission_url and configured.get("description") is True)
    basis = (f"Explicit per-record public-domain/CC0 URL: {open_license}" if open_license else
             f"Configured per-record permission: {permission_url}" if permission_url else
             "Conflicting/restrictive rights statement; image and description withheld." if restricted else
             "Unknown reuse permission; public access and Google image URLs do not grant image or description rights.")
    image_node = doc.select_one("header [data-image], [data-galabel='entity-page-header'][data-image]")
    image_url = _external_url(urljoin(BASE, image_node["data-image"])) if image_node else None
    credit_row = _field(rows, "credit line", "credit")
    credit = credit_row["value"] if credit_row else clean_text(configured.get("credit", ""))
    image = ({"url": image_url, "license": open_license or clean_text(configured.get("license", "permission")),
              "credit": credit} if image_allowed and image_url else None)
    description = None
    if text_allowed:
        selector = {"work": ".R5VDUc", "institution": ".CPvWfb .zzySAd", "artist": ".zzySAd"}[row["kind"]]
        node = doc.select_one(selector)
        description = clean_text(node.get_text(" ", strip=True)) if node else None
    return {
        "image": image, "description": description or None,
        "license": license_url or configured.get("license") or (rights_urls[0] if rights_urls else None),
        "credit": credit or None, "basis": basis,
        "usage_status": "public_domain_cc0" if open_license else "permission_granted" if permission_url else
                        "restricted" if restricted else "unknown",
        "note": "; ".join([*statements, *rights_urls, basis]), "proof_url": open_license or permission_url,
        "rights_urls": rights_urls,
    }


def _store_detail(ctx, row, doc, evidence_id, checked_at):
    heading = doc.select_one({"work": "h1.EReoAc", "institution": "h1.iI0BW", "artist": "h1.P9TrZe"}[row["kind"]])
    title = clean_text(heading.get_text(" ", strip=True)) if heading else ""
    if not title:
        raise FetchError("detail missing visible title; last good record retained")
    rows = _rows(doc)
    if row["kind"] == "work" and not rows:
        raise FetchError("artwork missing visible factual details; last good record retained")
    rights = _rights(ctx, row, doc, rows)
    extras, labels, relations, missing = [], {}, [], []
    entity_id = work_id = None
    used = set()
    if row["kind"] == "work":
        values = {}
        for field, keys in WORK_FIELDS.items():
            value = _field(rows, *keys)
            values[field] = value["value"] if value else title if field == "title" else None
            if value:
                used.add(value["key"])
                labels[field] = value["label"]
        relations = _relations(ctx, doc, rows, evidence_id)
        creators = [relation["id"] for relation in relations if relation["kind"] == "artist"]
        holders = [relation["id"] for relation in relations if relation["kind"] == "institution"
                   and relation["label"].startswith("Holding institution:")]
        lifespan = _field(rows, "creator lifespan")
        nationality = _field(rows, "creator nationality")
        if len(creators) == 1:
            born, died = _lifespan(lifespan["value"]) if lifespan else (None, None)
            ctx.con.execute(
                "UPDATE entities SET birth_year=COALESCE(?,birth_year),death_year=COALESCE(?,death_year), "
                "nationality_text=COALESCE(?,nationality_text) WHERE entity_id=? AND NOT EXISTS "
                "(SELECT 1 FROM source_records r WHERE r.entity_id=entities.entity_id AND r.checked_at IS NOT NULL)",
                (_year(born), _year(died), nationality["value"] if nationality else None, creators[0]),
            )
        work_id = db.upsert_work(
            ctx.con, ctx.stats, id_namespace=NAMESPACE, id_value=row["record_key"], source_id=SOURCE_ID,
            artist_entity_id=creators[0] if len(creators) == 1 else None,
            holding_entity_id=holders[0] if len(holders) == 1 else None,
            url=row["source_url"], is_public_domain=1 if rights["usage_status"] == "public_domain_cc0" else None, **values,
        )
        checks = {
            "date": values["date_text"], "material": values["medium"], "type": values["classification"],
            "dimensions": _field(rows, "physical dimensions", "dimensions"),
            "external_url": _field(rows, "external link"), "creator": creators, "holder": holders,
        }
    else:
        fields = {}
        if row["kind"] == "institution":
            link = doc.select_one("a[data-gaaction='partner-website_clicked'][href]")
            official = _external_url(link["href"]) if link else None
            location = doc.select_one("h2.LqsNQc")
            address = doc.select("a[data-gaaction='open-map_clicked'] span.fvmeFf")
            location = clean_text(address[-1].get_text()) if len(address) > 1 else clean_text(location.get_text()) if location else None
            fields["official_url"] = official
            if location:
                extras.append(_fact("Location", location))
            checks = {"official_url": official, "location": location,
                      "current_exhibitions": None, "upcoming_exhibitions": None,
                      "collection_focus": None, "featured_artists": None}
        else:
            lifespan = doc.select_one("h2.CazOhd")
            lifespan_text = clean_text(lifespan.get_text()) if lifespan else ""
            born, died = _lifespan(lifespan_text)
            fields.update(birth_year=_year(born), death_year=_year(died))
            if lifespan_text:
                extras.append(_fact("Lifespan", lifespan_text))
            if born:
                extras.append(_fact("Born", born))
            if died:
                extras.append(_fact("Died", died))
            checks = {"birth_date": born, "death_date": died, "working_themes": None,
                      "techniques": None, "representative_works": None,
                      "exhibition_history": None, "award_history": None}
        entity_id = _entity(ctx, row["record_key"], title, row["kind"], evidence_id, **fields)
        # A successful parse is authoritative for currently visible factual fields.
        if row["kind"] == "institution":
            ctx.con.execute("UPDATE entities SET official_url=? WHERE entity_id=?", (fields["official_url"], entity_id))
        else:
            ctx.con.execute("UPDATE entities SET birth_year=?,death_year=? WHERE entity_id=?",
                            (fields["birth_year"], fields["death_year"], entity_id))
        ctx.count("updated" if row["checked_at"] else "inserted")
    extras.extend(_fact(item["label"], item["value"]) for item in rows if item["key"] not in used)
    extras.extend(_fact("Rights URL", url) for url in rights["rights_urls"])
    missing.extend(key for key, value in checks.items() if not value)
    if not rights["proof_url"]:
        missing.append("rights_permission")
    if not rights["image"]:
        missing.append("image")
    if not rights["description"]:
        missing.append("description")
    missing.append("updates")
    # Keep unknown image references out of the payload; rights metadata still has
    # its page, license, credits and checked evidence. No image request is made.
    asset_id = db.add_image_rights(
        ctx.con, source_id=SOURCE_ID, usage_status=rights["usage_status"], basis=rights["basis"],
        page_url=row["source_url"], entity_id=entity_id, work_id=work_id,
        rights_holder=(_field(rows, "rights") or {}).get("value"), license=rights["license"], credit=rights["credit"],
    )
    ctx.con.execute(
        "UPDATE image_rights SET image_url=?,rights_holder=?,license=?,checked_at=? WHERE asset_id=?",
        (rights["image"]["url"] if rights["image"] else None, (_field(rows, "rights") or {}).get("value"),
         rights["license"], checked_at, asset_id),
    )
    ctx.con.execute("UPDATE source_records SET entity_id=?,work_id=? WHERE source_id=? AND record_key=?",
                    (entity_id, work_id, SOURCE_ID, row["record_key"]))
    return {"facts": extras, "field_labels": labels, "relations": relations, "missing": missing,
            "image": rights["image"], "description": rights["description"], "rights_note": rights["note"]}


def _institution_updates(con, official_url):
    host = urlsplit(official_url or "").hostname
    if not host or host in {"artsandculture.google.com", "www.google.com", "google.com", "www.facebook.com",
                            "facebook.com", "www.instagram.com", "instagram.com", "twitter.com", "x.com", "www.youtube.com"}:
        return []
    source_ids = [row[0] for row in con.execute("SELECT source_id,base_url FROM sources")
                  if row[0] != SOURCE_ID and urlsplit(row[1] or "").hostname == host]
    if not source_ids:
        return []
    marks = ",".join("?" for _ in source_ids)
    rows = con.execute(
        f"SELECT title,canonical_url,published_at FROM articles WHERE source_id IN ({marks}) "
        "AND published_at IS NOT NULL ORDER BY published_at DESC LIMIT 20", source_ids,
    ).fetchall()
    updates = []
    for title, url, date in rows:
        try:
            dt.date.fromisoformat(date[:10])
        except (ValueError, TypeError):
            continue
        if _external_url(url) and title:
            updates.append({"title": title, "url": url, "date": date})
        if len(updates) == 10:
            break
    return updates


def catalog_payload(con):
    """Export only fetched stored details, not discovered stubs or name-merged identities."""
    payload = {"asof": iso_now(), "source_url": DIRECTORY_URL,
               "coverage": {"discovered": 0, "collected": 0, "pending": 0, "failed": 0, "complete": False},
               "records": []}
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_records'").fetchone():
        return payload
    cursor = con.cursor()
    cursor.row_factory = sqlite3.Row
    rows = cursor.execute(
        "SELECT r.*,e.canonical_name,e.official_url,w.title,w.date_text,w.medium,w.classification "
        "FROM source_records r LEFT JOIN entities e ON e.entity_id=r.entity_id "
        "LEFT JOIN works w ON w.work_id=r.work_id WHERE r.source_id=? "
        "AND r.kind IN ('institution','artist','work') ORDER BY r.first_seen_at,r.record_key", (SOURCE_ID,),
    ).fetchall()
    coverage = payload["coverage"]
    coverage["discovered"] = len(rows)
    for row in rows:
        failed = row["status"] in ("failed", "blocked")
        coverage["failed"] += int(failed)
        if not row["checked_at"]:
            coverage["pending"] += int(not failed)
            continue
        details = json.loads(row["details_json"])
        record_id = row["work_id"] or row["entity_id"]
        title = row["title"] if row["kind"] == "work" else row["canonical_name"]
        if not record_id or not title:
            continue
        coverage["collected"] += 1
        facts = [_fact("Title", title)]
        if row["kind"] == "work":
            labels = details.get("field_labels", {})
            for field, default in (("date_text", "Date Created"), ("medium", "Medium"), ("classification", "Type")):
                if row[field]:
                    facts.append(_fact(labels.get(field, default), row[field]))
        elif row["official_url"]:
            facts.append(_fact("Official website", row["official_url"]))
        facts.extend(details.get("facts", []))
        updates = _institution_updates(con, row["official_url"]) if row["kind"] == "institution" else []
        missing = [key for key in details.get("missing", []) if key != "updates" or not updates]
        if failed:
            missing.append("refresh_failed")
        payload["records"].append({
            "id": record_id, "kind": row["kind"], "title": title, "source_url": row["source_url"],
            "checked_at": row["checked_at"], "facts": facts, "relations": details.get("relations", []),
            "missing": missing, "image": details.get("image"), "description": details.get("description"),
            "rights_note": details.get("rights_note", "Unknown reuse permission"), "updates": updates,
        })
    by_id = {record["id"]: record for record in payload["records"]}
    for record in payload["records"]:
        if record["kind"] != "work":
            continue
        for relation in record["relations"]:
            target = by_id.get(relation["id"])
            if target is not None and not any(item["id"] == record["id"] for item in target["relations"]):
                target["relations"].append({"id": record["id"], "label": record["title"], "kind": "work"})
    for record in payload["records"]:
        if record["kind"] == "institution":
            count = sum(relation["kind"] == "work" for relation in record["relations"])
            record["facts"].append(_fact("연결된 작품 상세", f"{count}점 (기관 전체 소장품 수 아님)"))
            record["missing"].append("collection_inventory")
    return payload
