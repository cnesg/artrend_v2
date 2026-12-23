"""Small, sourced artist facts and verified native-price results for server-local chat.

This projection deliberately knows nothing about entity tables, article bodies,
images, raw lots, exchange rates, or auction record claims. A shared name is a
search spelling, never evidence that two source-local people are identical.
"""
from __future__ import annotations

import collections
import datetime as dt
import hashlib
import ipaddress
import json
import re
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, urlsplit

from . import auction_records
from .config import WORK_ROOT

PROFILES_PATH = WORK_ROOT / "editorial" / "chat_artist_profiles.json"
MAX_AMOUNT = 9007199254740991
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_URL_TEXT = re.compile(r"https?://|www\.|javascript:|data:|\[S\d+\]", re.I)
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}")
_PRIVATE_HOST = re.compile(r"(?:^|\.)(?:localhost|local|localdomain|internal|intranet|lan|home|corp|test|invalid|onion|arpa)$")
_SECRET = re.compile(r"token|secret|password|credential|signature|api[-_]?key|authorization|^auth$", re.I)
_CHECKED = re.compile(r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,9})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)")
_FACT_LABELS = {"title": "이름", "identity": "신원 표기", "born": "출생", "died": "사망", "nationality": "국적"}


def _text(value, limit: int) -> bool:
    return (isinstance(value, str) and bool(value) and value == value.strip() and len(value) <= limit
            and not _CONTROL.search(value) and not _URL_TEXT.search(value))


def _date(value) -> Optional[dt.date]:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _checked(value, asof: str) -> bool:
    if _date(value) is not None:
        return value <= asof
    if not isinstance(value, str) or not _CHECKED.fullmatch(value) or _date(value[:10]) is None:
        return False
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.utcoffset() is not None and value[:10] <= asof
    except ValueError:
        return False


def _url(value) -> bool:
    if (not isinstance(value, str) or not value or len(value) > 2048
            or re.search(r"[\s\\\x00-\x1f\x7f]", value)):
        return False
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or not _HOST.fullmatch(host) or _PRIVATE_HOST.search(host)):
            return False
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            pass
        return not any(_SECRET.search(key) for key, _ in parse_qsl(parsed.query))
    except ValueError:
        return False


def _public_id(source: str, key: str) -> str:
    return source + ":" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _fact(value, asof: str) -> Optional[dict]:
    if (not isinstance(value, dict) or not _text(value.get("text"), 1000)
            or not _url(value.get("url")) or not _checked(value.get("checked_at"), asof)):
        return None
    return {key: value[key] for key in ("text", "url", "checked_at")}


def _catalog_artists(catalog: dict, asof: str) -> list:
    records = catalog.get("records", []) if isinstance(catalog, dict) else []
    if not isinstance(records, list):
        return []
    sources = collections.Counter(record.get("source_url") for record in records
                                  if isinstance(record, dict) and record.get("kind") == "artist"
                                  and isinstance(record.get("source_url"), str))
    artists = []
    for record in records:
        if (not isinstance(record, dict) or record.get("kind") != "artist"
                or not _text(record.get("title"), 160) or not _url(record.get("source_url"))
                or sources[record["source_url"]] != 1 or not _checked(record.get("checked_at"), asof)):
            continue
        facts = []
        rows = record.get("facts", [])
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not isinstance(row.get("label"), str) or not _text(row.get("value"), 160):
                continue
            label, value = row["label"].casefold(), row["value"]
            if label not in _FACT_LABELS:
                continue
            if label in ("born", "died"):
                if re.fullmatch(r"\d{4}", value):
                    valid = 1 <= int(value) <= int(asof[:4])
                else:
                    valid = _date(value) is not None and value <= asof
                if not valid:
                    continue
            fact = {"text": f"{_FACT_LABELS[label]}: {value}", "url": record["source_url"], "checked_at": record["checked_at"]}
            if fact not in facts:
                facts.append(fact)
        artists.append({"id": _public_id("catalog", record["source_url"]), "name": record["title"],
                        "aliases": [], "facts": facts, "sales": []})
    return artists


def _editorial_artists(path: Path, asof: str) -> tuple:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or set(data) != {"version", "artists"}
            or type(data.get("version")) is not int or data["version"] != 1 or not isinstance(data["artists"], list)):
        raise ValueError("chat artist profiles must follow the version-1 editorial contract")
    artists, bindings, ids = [], {}, set()
    for row in data["artists"]:
        if (not isinstance(row, dict) or set(row) - {"id", "name", "aliases", "facts", "auction_artist_key"}
                or not _text(row.get("id"), 100) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", row["id"])
                or not _text(row.get("name"), 160) or not isinstance(row.get("aliases"), list)
                or not all(_text(alias, 160) for alias in row["aliases"]) or not isinstance(row.get("facts"), list)):
            raise ValueError("invalid editorial artist profile")
        artist = {"id": "editorial:" + row["id"], "name": row["name"], "aliases": sorted(set(row["aliases"])),
                  "facts": [fact for value in row["facts"] if (fact := _fact(value, asof)) is not None], "sales": []}
        if artist["id"] in ids:
            raise ValueError("duplicate editorial artist id")
        ids.add(artist["id"])
        artists.append(artist)
        if "auction_artist_key" in row:
            key = row["auction_artist_key"]
            if not _text(key, 160) or key in bindings:
                raise ValueError("ambiguous editorial auction artist binding")
            bindings[key] = artist
    return artists, bindings


def _sale(record: dict, asof: str) -> Optional[dict]:
    if (not _text(record["title"], 300) or not _text(record["house"], 160)
            or record["price_native"] > MAX_AMOUNT or record["sale_date"] > asof
            or not _checked(record["verified_at"], asof)):
        return None
    evidence = [item for item in record["evidence"]
                if _url(item["url"]) and _checked(item["checked_at"], asof)]
    if not evidence:
        return None
    # Official press/article evidence is useful without exposing raw lot routes.
    preferred = next((item for item in evidence
                      if not re.search(r"/(?:lot|lots|lotfinder)(?:/|-|$)", urlsplit(item["url"]).path, re.I)), evidence[0])
    return {"title": record["title"], "date": record["sale_date"], "house": record["house"],
            "currency": record["currency"], "amount": record["price_native"], "basis": record["price_basis"],
            "url": preferred["url"], "checked_at": preferred["checked_at"]}


def _add_aliases(artists: list, aliases: dict) -> None:
    if not isinstance(aliases, dict):
        return
    for alias, names in aliases.items():
        if not _text(alias, 160) or not isinstance(names, list) or not names or not all(_text(name, 160) for name in names):
            continue
        # Exact case-insensitive canonical spelling only: no punctuation stripping,
        # transliteration, fuzzy matching, or common-name identity consolidation.
        targets = {name.lower() for name in names}
        if len(targets) != 1:
            continue
        for artist in artists:
            if artist["name"].lower() in targets and alias != artist["name"] and alias not in artist["aliases"]:
                artist["aliases"].append(alias)


def build(catalog: dict, asof: str, *, aliases: Optional[dict] = None,
          profiles_path: Path = PROFILES_PATH, registry_path: Optional[Path] = None) -> dict:
    """Project approved source surfaces only; no database reads or identity joins."""
    if _date(asof) is None:
        raise ValueError("chat knowledge asof must be an ISO date")
    artists, bindings = _editorial_artists(profiles_path, asof)
    artists.extend(_catalog_artists(catalog, asof))
    _, records = auction_records._load_registry(registry_path)
    groups = {}
    for record in records:
        sale = _sale(record, asof)
        if sale is not None:
            groups.setdefault(record["artist_key"], []).append((record, sale))
    for key, rows in sorted(groups.items()):
        artist = bindings.get(key)
        if artist is None:
            name = rows[0][0]["artist_raw"]
            if not _text(name, 160):
                continue
            artist = {"id": _public_id("auction", key), "name": name, "aliases": [], "facts": [], "sales": []}
            artists.append(artist)
        for _, sale in rows:
            if sale not in artist["sales"]:
                artist["sales"].append(sale)
        artist["sales"].sort(key=lambda sale: (sale["date"], sale["house"], sale["title"]), reverse=True)
    _add_aliases(artists, aliases or {})
    if len(artists) > 20000 or len({artist["id"] for artist in artists}) != len(artists):
        raise ValueError("chat knowledge artist count or identities exceed the contract")
    for artist in artists:
        artist["aliases"].sort()
        if len(artist["aliases"]) > 40 or len(artist["facts"]) > 40 or len(artist["sales"]) > 200:
            raise ValueError("chat knowledge profile exceeds the bounded contract")
    return {"version": 1, "asof": asof, "artists": sorted(artists, key=lambda artist: artist["id"])}


def write(catalog: dict, asof: str, out: Path, **kwargs) -> int:
    payload = build(catalog, asof, **kwargs)
    Path(out).write_text(json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
    return len(payload["artists"])
