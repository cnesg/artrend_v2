"""Verified, internal historical auction supplements; no collection or publication.

The version-1 project manifest is editorial/auction_records.json. Evidence sha256
is the SHA-256 of the UTF-8 excerpt, NOT a hash of the full official page. Human
verification of that page remains the registry editor's responsibility.

Auditing a documented top price does not establish an exhaustive world record.
The default CLI is read-only; --apply is the only database-writing operation.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, TYPE_CHECKING, TypedDict
from urllib.parse import urlsplit

from .config import DB_PATH, WORK_ROOT, iso_now

if TYPE_CHECKING:
    from .auction_harvest import Fx

REGISTRY_PATH = WORK_ROOT / "editorial" / "auction_records.json"
COVERAGE_NOTE = "Documented historical results only; a top-price audit does not establish an exhaustive world record."
OFFICIAL_DOMAINS = {
    "Christie's": ("christies.com", "christies.com.cn"),
    "Sotheby's London": ("sothebys.com",),
    "Sotheby's New York": ("sothebys.com",),
    "Sotheby's Hong Kong": ("sothebys.com",),
    "Phillips": ("phillips.com",),
    "Bonhams": ("bonhams.com",),
    "Artcurial": ("artcurial.com",),
    "Poly Auction": ("polypm.com.cn",),
    "SBI Art Auction": ("sbiartauction.co.jp",),
    "Shinwa Auction": ("shinwa-auction.com",),
    "Ravenel": ("ravenel.com",),
    "Deutscher and Hackett": ("deutscherandhackett.com",),
    "Heffel": ("heffel.com",),
    "Wright": ("wright20.com",),
    "Bukowskis": ("bukowskis.com",),
    "Bruun Rasmussen": ("bruun-rasmussen.dk",),
    "Piasa": ("piasa.fr",),
    "Ketterer Kunst": ("kettererkunst.de", "kettererkunst.com"),
    "Lempertz": ("lempertz.com",),
    "Grisebach": ("grisebach.com",),
    "서울옥션": ("seoulauction.com",),
    "케이옥션": ("k-auction.com",),
    "아이옥션": ("insaauction.com",),
}
RECORD_SCHEMA = """
CREATE TABLE IF NOT EXISTS auction_record_registry (
  house TEXT NOT NULL, sale_id TEXT NOT NULL, lot_number TEXT NOT NULL,
  record_id TEXT NOT NULL UNIQUE, sale_date TEXT NOT NULL, artist_key TEXT NOT NULL, title TEXT NOT NULL,
  price_native REAL NOT NULL CHECK(price_native > 0), currency TEXT NOT NULL,
  price_basis TEXT NOT NULL CHECK(price_basis IN ('hammer', 'hammer_plus_premium')),
  url TEXT NOT NULL, verified_at TEXT NOT NULL, reported_usd REAL,
  record_scope TEXT NOT NULL CHECK(record_scope = 'documented_historical_result'),
  record_json TEXT NOT NULL, record_sha256 TEXT NOT NULL, registry_path TEXT NOT NULL, registered_at TEXT NOT NULL,
  duplicate_normalized_id TEXT, duplicate_of_record_id TEXT,
  publishable INTEGER NOT NULL DEFAULT 0 CHECK(publishable = 0),
  store_raw INTEGER NOT NULL DEFAULT 0 CHECK(store_raw = 0), images INTEGER NOT NULL DEFAULT 0 CHECK(images = 0),
  PRIMARY KEY (house, sale_id, lot_number));
CREATE TABLE IF NOT EXISTS auction_record_evidence (
  house TEXT NOT NULL, sale_id TEXT NOT NULL, lot_number TEXT NOT NULL, evidence_index INTEGER NOT NULL,
  url TEXT NOT NULL, checked_at TEXT NOT NULL, excerpt TEXT NOT NULL CHECK(length(excerpt) BETWEEN 1 AND 300),
  sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
  PRIMARY KEY (house, sale_id, lot_number, evidence_index),
  FOREIGN KEY (house, sale_id, lot_number) REFERENCES auction_record_registry(house, sale_id, lot_number));
"""
# Deliberately conservative: all five identity fields must be present and agree.
# NOCASE folds ASCII case only; punctuation, lot-number padding, spelling and
# non-ASCII differences are not guessed or transliterated.
SEMANTIC_MATCH_SQL = """n.house = h.house AND n.sale_date = h.sale_date
  AND trim(n.lot_number) = trim(h.lot_number)
  AND trim(n.artist_key) = trim(h.artist_key) COLLATE NOCASE
  AND trim(n.title) = trim(h.title) COLLATE NOCASE
  AND trim(h.lot_number) <> '' AND trim(h.artist_key) <> '' AND trim(h.title) <> ''"""
_RECORD_FIELDS = {
    "record_id", "house", "sale_id", "lot_number", "sale_name", "location", "sale_date", "artist_raw",
    "artist_key", "title", "medium", "currency", "price_native", "price_basis", "url", "verified_at",
    "evidence", "record_scope", "reported_usd", "notes",
}
_FACT_COLUMNS = ("sale_date", "artist_key", "title", "currency", "status", "price_basis", "price_native")


class Conflict(TypedDict):
    record_id: str
    kind: str
    detail: str


class RecordState(TypedDict):
    record_id: str
    house: str
    sale_id: str
    lot_number: str
    status: str
    registered: bool
    harvested: bool
    visible: bool
    duplicate_normalized_id: Optional[str]
    duplicate_of_record_id: Optional[str]
    provenance_valid: bool
    conflicts: List[str]


class AuditResult(TypedDict):
    version: int
    registry_path: str
    record_count: int
    registered_count: int
    harvested_count: int
    visible_count: int
    conflicts: List[Conflict]
    records: List[RecordState]
    coverage_note: str


class ApplyResult(TypedDict):
    version: int
    registry_path: str
    record_count: int
    inserted: int
    registered: int
    unchanged: int
    duplicates_normalized: int
    conflicts: List[Conflict]
    records: List[RecordState]


class RecordConflictError(ValueError):
    def __init__(self, conflicts: List[Conflict]):
        self.conflicts = conflicts
        super().__init__("; ".join(f"{c['record_id']}: {c['kind']}: {c['detail']}" for c in conflicts))


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be a nonempty, trimmed string")
    return value


def _timestamp(value: Any, field: str) -> dt.datetime:
    text = _text(value, field)
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed


def _positive(value: Any, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a positive finite number")
    try:
        valid = math.isfinite(value) and value > 0
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{field} must be a positive finite number")


def _official_url(value: Any, house: str) -> None:
    text = _text(value, "url")
    parsed = urlsplit(text)
    domains = OFFICIAL_DOMAINS.get(house, ())
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None, 443) or not any(host == d or host.endswith("." + d) for d in domains)):
        raise ValueError(f"unverified official URL for {house}: {text}")


def _load_registry(registry_path: Optional[Path]) -> tuple:
    path = Path(registry_path) if registry_path is not None else REGISTRY_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("auction record registry version must be 1")
    records = data.get("records")
    if not isinstance(records, list):
        raise ValueError("auction record registry records must be a list")
    ids, targets = set(), set()
    for record in records:
        if not isinstance(record, dict) or set(record) != _RECORD_FIELDS:
            raise ValueError("auction record fields must match the version-1 contract")
        for field in _RECORD_FIELDS - {"medium", "price_native", "evidence", "reported_usd", "notes"}:
            _text(record[field], field)
        if not isinstance(record["notes"], str):
            raise ValueError("notes must be a string")
        if record["medium"] is not None:
            _text(record["medium"], "medium")
        if not re.fullmatch(r"[A-Z]{3}", record["currency"]):
            raise ValueError("currency must be an uppercase three-letter code")
        if record["price_basis"] not in ("hammer", "hammer_plus_premium"):
            raise ValueError("price_basis must be hammer or hammer_plus_premium")
        if record["record_scope"] != "documented_historical_result":
            raise ValueError("record_scope must be documented_historical_result")
        _positive(record["price_native"], "price_native")
        if record["reported_usd"] is not None:
            _positive(record["reported_usd"], "reported_usd")
        sale_day = dt.date.fromisoformat(record["sale_date"])
        verified = _timestamp(record["verified_at"], "verified_at")
        if sale_day.isoformat() != record["sale_date"] or sale_day > verified.date():
            raise ValueError("sale_date must be a documented date on or before verification")
        _official_url(record["url"], record["house"])
        evidence = record["evidence"]
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("at least one verified official evidence excerpt is required")
        for item in evidence:
            if not isinstance(item, dict) or set(item) != {"url", "checked_at", "excerpt", "sha256"}:
                raise ValueError("invalid evidence fields")
            _official_url(item["url"], record["house"])
            checked = _timestamp(item["checked_at"], "checked_at")
            if checked > verified or checked.date() < sale_day:
                raise ValueError("evidence checked_at must be between the sale and verified_at")
            excerpt = _text(item["excerpt"], "excerpt")
            if len(excerpt) > 300 or item["sha256"] != _sha256(excerpt):
                raise ValueError("evidence requires <=300 characters and their UTF-8 excerpt sha256")
        target = _target(record)
        if record["record_id"] in ids or target in targets:
            raise ValueError("duplicate record_id or auction target in registry")
        ids.add(record["record_id"])
        targets.add(target)
    return path, sorted(records, key=lambda r: r["record_id"])


def _target(record: dict) -> tuple:
    return record["house"], record["sale_id"], record["lot_number"]


def _tables(con: sqlite3.Connection) -> set:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _row(con: sqlite3.Connection, sql: str, params: tuple) -> Optional[dict]:
    cursor = con.execute(sql, params)
    row = cursor.fetchone()
    return dict(zip((d[0] for d in cursor.description), row)) if row is not None else None


def _ascii_key(text: Any) -> Any:
    # Match SQLite NOCASE, not Python's broader casefold (which could merge identities).
    return text.strip(" ").translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")) \
        if isinstance(text, str) else text


def _fact_conflicts(record: dict, existing: dict) -> List[str]:
    expected = dict(record, status="sold")
    return [field for field in _FACT_COLUMNS if
            (_ascii_key(expected[field]) if field in ("artist_key", "title") else expected[field]) !=
            (_ascii_key(existing.get(field)) if field in ("artist_key", "title") else existing.get(field))]


def _normalized_matches(con: sqlite3.Connection, record: dict) -> List[dict]:
    cursor = con.execute(
        "SELECT n.* FROM normalized_lots n JOIN (SELECT ? AS house, ? AS sale_date, ? AS lot_number, "
        "? AS artist_key, ? AS title) h ON " + SEMANTIC_MATCH_SQL + " ORDER BY n.normalized_id",
        (record["house"], record["sale_date"], record["lot_number"], record["artist_key"], record["title"]),
    )
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _ledger(con: sqlite3.Connection, record: dict) -> Optional[dict]:
    return _row(con, "SELECT * FROM auction_record_registry WHERE house=? AND sale_id=? AND lot_number=?", _target(record))


def _harvested(con: sqlite3.Connection, record: dict) -> Optional[dict]:
    return _row(con, "SELECT * FROM harvested_lots WHERE house=? AND sale_id=? AND lot_number=?", _target(record))


def _evidence_rows(record: dict) -> list:
    return [(*_target(record), i, e["url"], e["checked_at"], e["excerpt"], e["sha256"])
            for i, e in enumerate(record["evidence"])]


def _historical_usd(record: dict, fx: Optional[Fx]) -> tuple:
    if record["currency"] == "USD":
        return record["price_native"], None
    usd, day = fx.usd(record["price_native"], record["currency"], record["sale_date"]) if fx else (None, None)
    if usd is None:
        return None, None
    _positive(usd, "converted USD price")
    if day is None or not 0 <= (dt.date.fromisoformat(record["sale_date"]) - dt.date.fromisoformat(day)).days <= 7:
        raise ValueError("historical FX must use a sale-day/prior rate within seven days")
    return usd, day


def _conversion_conflicts(record: dict, harvested: dict) -> List[str]:
    usd, day, comp = (harvested[k] for k in ("price_usd", "fx_rate_date", "price_comparability"))
    if record["currency"] == "USD":
        valid = usd == record["price_native"] and day is None and comp == "comparable_within_basis"
    elif usd is None:
        valid = day is None and comp == "non_comparable_missing_fx"
    else:
        try:
            _positive(usd, "converted USD price")
            valid = day is not None and 0 <= (dt.date.fromisoformat(record["sale_date"]) - dt.date.fromisoformat(day)).days <= 7
        except (TypeError, ValueError):
            valid = False
        valid = valid and comp == "comparable_within_basis"
    return [] if valid else ["registered USD conversion or comparability is invalid"]


def audit(con: sqlite3.Connection, registry_path: Optional[Path] = None) -> AuditResult:
    """Read-only manifest, provenance, conflict and visibility audit; never repairs data."""
    path, records = _load_registry(registry_path)
    tables = _tables(con)
    conflicts: List[Conflict] = []
    states: List[RecordState] = []
    has_view = con.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='lots_all'").fetchone() is not None
    ids = {r["record_id"] for r in records}
    if "auction_record_registry" in tables:
        for (record_id,) in con.execute("SELECT record_id FROM auction_record_registry ORDER BY record_id"):
            if record_id not in ids:
                conflicts.append(dict(record_id=record_id, kind="unlisted_registered_record", detail="absent from manifest"))
    for record in records:
        problems: List[str] = []
        ledger = _ledger(con, record) if "auction_record_registry" in tables else None
        harvested = _harvested(con, record) if "harvested_lots" in tables else None
        normalized = _normalized_matches(con, record) if "normalized_lots" in tables else []
        for match in normalized:
            bad = _fact_conflicts(record, match)
            if bad:
                problems.append("normalized conflict: " + ", ".join(bad))
        if harvested is not None:
            bad = _fact_conflicts(record, harvested)
            if bad:
                problems.append("harvested conflict: " + ", ".join(bad))
        provenance_valid = False
        if ledger is not None:
            canonical = _canonical(record)
            expected = {k: record[k] for k in ("record_id", "sale_date", "artist_key", "title", "price_native", "currency",
                                               "price_basis", "url", "verified_at", "reported_usd", "record_scope")}
            expected.update(record_json=canonical, record_sha256=_sha256(canonical), publishable=0, store_raw=0, images=0)
            bad = [k for k, v in expected.items() if ledger[k] != v]
            evidence = con.execute(
                "SELECT house,sale_id,lot_number,evidence_index,url,checked_at,excerpt,sha256 "
                "FROM auction_record_evidence WHERE house=? AND sale_id=? AND lot_number=? ORDER BY evidence_index",
                _target(record),
            ).fetchall() if "auction_record_evidence" in tables else []
            if [tuple(row) for row in evidence] != _evidence_rows(record):
                bad.append("evidence")
            provenance_valid = not bad
            if bad:
                problems.append("registry conflict: " + ", ".join(bad))
            if harvested is not None:
                problems.extend(_conversion_conflicts(record, harvested))
            if ledger["duplicate_normalized_id"] and ledger["duplicate_of_record_id"]:
                problems.append("multiple registered duplicate targets")
            if not ledger["duplicate_normalized_id"] and not ledger["duplicate_of_record_id"] and harvested is None:
                problems.append("registered harvested row missing")
            if ledger["duplicate_normalized_id"] and ledger["duplicate_normalized_id"] not in [n["normalized_id"] for n in normalized]:
                problems.append("registered normalized duplicate missing")
            if ledger["duplicate_of_record_id"]:
                duplicate = _row(con, "SELECT record_json FROM auction_record_registry WHERE record_id=?",
                                 (ledger["duplicate_of_record_id"],))
                other = json.loads(duplicate["record_json"]) if duplicate else None
                if other is None or other["record_id"] == record["record_id"] or not _same_identity(record, other) \
                        or _fact_conflicts(record, dict(other, status="sold")):
                    problems.append("registered duplicate target missing or changed")
        elif "auction_record_registry" in tables:
            used = con.execute("SELECT 1 FROM auction_record_registry WHERE record_id=?", (record["record_id"],)).fetchone()
            if used:
                problems.append("record_id already assigned to another target")
        visible = False
        if has_view:
            visible = con.execute(
                "SELECT 1 FROM lots_all n JOIN (SELECT ? AS house, ? AS sale_date, ? AS lot_number, ? AS artist_key, "
                "? AS title) h ON " + SEMANTIC_MATCH_SQL + " LIMIT 1",
                (record["house"], record["sale_date"], record["lot_number"], record["artist_key"], record["title"]),
            ).fetchone() is not None
        if ledger is not None and not visible:
            problems.append("registered record not visible in lots_all")
        for problem in problems:
            conflicts.append(dict(record_id=record["record_id"], kind="record_conflict", detail=problem))
        states.append(dict(
            record_id=record["record_id"], house=record["house"], sale_id=record["sale_id"], lot_number=record["lot_number"],
            status="conflict" if problems else ("registered" if ledger else "unregistered"),
            registered=ledger is not None, harvested=harvested is not None, visible=visible,
            duplicate_normalized_id=normalized[0]["normalized_id"] if normalized else None,
            duplicate_of_record_id=ledger["duplicate_of_record_id"] if ledger else None,
            provenance_valid=provenance_valid, conflicts=problems,
        ))
    return dict(version=1, registry_path=str(path), record_count=len(records),
                registered_count=sum(s["registered"] for s in states), harvested_count=sum(s["harvested"] for s in states),
                visible_count=sum(s["visible"] for s in states), conflicts=conflicts, records=states, coverage_note=COVERAGE_NOTE)


def _same_identity(left: dict, right: dict) -> bool:
    return all((_ascii_key(left[k]) if k in ("artist_key", "title") else left[k]) ==
               (_ascii_key(right[k]) if k in ("artist_key", "title") else right[k])
               for k in ("house", "sale_date", "lot_number", "artist_key", "title"))


def guard_harvested_update(con: sqlite3.Connection, row: dict) -> bool:
    """Do not let routine collectors overwrite (or reintroduce duplicates of) registered records."""
    ledger = _ledger(con, row)
    if ledger is None:
        return False
    from .auction_harvest import artist_key
    incoming = dict(row, artist_key=artist_key(row["artist"]), price_native=row["price"])
    if incoming["price_basis"] == "premium":
        incoming["price_basis"] = "hammer_plus_premium"
    bad = _fact_conflicts(json.loads(ledger["record_json"]), incoming)
    if bad:
        raise RecordConflictError([dict(record_id=ledger["record_id"], kind="collector_conflict", detail=", ".join(bad))])
    return True


def apply_records(con: sqlite3.Connection, fx: Optional[Fx], registry_path: Optional[Path] = None) -> ApplyResult:
    """Atomically apply only explicit verified records, respecting a caller's outer transaction.

    Legacy raw_lots/normalized_lots are never modified. Exact normalized matches
    are ledger-only, because downstream importers also consume harvested_lots.
    reported_usd is evidence, never a substitute for a real historical FX rate.
    """
    path, records = _load_registry(registry_path)
    from .auction_harvest import prepare_schema
    con.execute("SAVEPOINT apply_auction_records")
    try:
        prepare_schema(con)
        before = audit(con, path)
        if before["conflicts"]:
            raise RecordConflictError(before["conflicts"])
        inserted = registered = unchanged = 0
        for record in records:
            if _ledger(con, record) is not None:
                unchanged += 1
                continue
            normalized = _normalized_matches(con, record)
            duplicate_id = normalized[0]["normalized_id"] if normalized else None
            duplicate_of = None
            for (record_json,) in con.execute("SELECT record_json FROM auction_record_registry ORDER BY record_id"):
                other = json.loads(record_json)
                if _same_identity(record, other):
                    bad = _fact_conflicts(record, dict(other, status="sold"))
                    if bad:
                        raise RecordConflictError([dict(record_id=record["record_id"], kind="registry_duplicate_conflict",
                                                        detail=", ".join(bad))])
                    duplicate_of = other["record_id"]
                    break
            existing = _harvested(con, record)
            if existing is not None and (duplicate_id or duplicate_of):
                raise RecordConflictError([dict(record_id=record["record_id"], kind="existing_duplicate_harvested",
                                                detail="existing harvested row also duplicates another record; no rows removed")])
            if not duplicate_id and not duplicate_of:
                usd, fx_day = _historical_usd(record, fx)
                comp = "comparable_within_basis" if usd is not None else "non_comparable_missing_fx"
                if existing is None:
                    con.execute(
                        "INSERT INTO harvested_lots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (*_target(record), record["sale_name"], record["location"], record["sale_date"], record["artist_raw"],
                         record["artist_key"], record["title"], record["medium"], None, None, record["currency"], "sold",
                         record["price_basis"], record["price_native"], usd, fx_day, comp, record["url"], None, None, iso_now()),
                    )
                    inserted += 1
                else:
                    if existing["price_usd"] is not None and existing["price_usd"] != usd:
                        raise RecordConflictError([dict(record_id=record["record_id"], kind="existing_fx_conflict",
                                                        detail="existing USD amount disagrees with verifiable historical FX")])
                    # Only derived FX fields may be filled when adopting an exact
                    # existing target; all original collector facts remain intact.
                    if (existing["price_usd"], existing["fx_rate_date"], existing["price_comparability"]) != (usd, fx_day, comp):
                        con.execute("UPDATE harvested_lots SET price_usd=?,fx_rate_date=?,price_comparability=? "
                                    "WHERE house=? AND sale_id=? AND lot_number=?", (usd, fx_day, comp, *_target(record)))
            canonical = _canonical(record)
            con.execute(
                "INSERT INTO auction_record_registry (house,sale_id,lot_number,record_id,sale_date,artist_key,title,"
                "price_native,currency,price_basis,url,verified_at,reported_usd,record_scope,record_json,record_sha256,"
                "registry_path,registered_at,duplicate_normalized_id,duplicate_of_record_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (*_target(record), record["record_id"], record["sale_date"], record["artist_key"], record["title"],
                 record["price_native"], record["currency"], record["price_basis"], record["url"], record["verified_at"],
                 record["reported_usd"], record["record_scope"], canonical, _sha256(canonical), str(path), iso_now(),
                 duplicate_id, duplicate_of),
            )
            con.executemany("INSERT INTO auction_record_evidence VALUES (?,?,?,?,?,?,?,?)", _evidence_rows(record))
            registered += 1
        after = audit(con, path)
        if after["conflicts"]:
            raise RecordConflictError(after["conflicts"])
        con.execute("RELEASE SAVEPOINT apply_auction_records")
    except Exception:
        con.execute("ROLLBACK TO SAVEPOINT apply_auction_records")
        con.execute("RELEASE SAVEPOINT apply_auction_records")
        raise
    return dict(version=1, registry_path=str(path), record_count=len(records), inserted=inserted, registered=registered,
                unchanged=unchanged, duplicates_normalized=sum(s["duplicate_normalized_id"] is not None for s in after["records"]),
                conflicts=after["conflicts"], records=after["records"])


def main(argv=None) -> int:
    from .auction_harvest import Fx, connect_writer
    from .market import AUCTION_DB
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    parser.add_argument("--db", type=Path, default=AUCTION_DB)
    parser.add_argument("--fx-db", type=Path, default=DB_PATH)
    parser.add_argument("--apply", action="store_true", help="explicitly write registered historical supplements")
    args = parser.parse_args(argv)
    con = None
    try:
        # Validate before opening a writer, so invalid manifests cannot even create a DB.
        _load_registry(args.registry)
        if args.apply:
            if not args.db.is_file():
                raise FileNotFoundError(f"auction staging database not found: {args.db}")
            fx = None
            if args.fx_db.is_file():
                rates = sqlite3.connect(args.fx_db.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    fx = Fx(rates)
                finally:
                    rates.close()
            con = connect_writer(args.db)
            result = apply_records(con, fx, args.registry)
            con.commit()
        else:
            con = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
            result = audit(con, args.registry)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 1 if result["conflicts"] else 0
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        error: Dict[str, Any] = {"error": str(exc)}
        if isinstance(exc, RecordConflictError):
            error["conflicts"] = exc.conflicts
        print(json.dumps(error, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 2
    finally:
        if con is not None:
            con.close()


if __name__ == "__main__":
    raise SystemExit(main())
