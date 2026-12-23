"""Verified missing-currency overlays for existing legacy auction lots, never new lots.

The version-1 editorial/auction_enrichments.json manifest is immutable provenance.
Evidence hashes cover at most 300 characters of UTF-8 excerpt, not entire pages.
Only derived FX may subsequently be filled; raw and normalized rows stay intact.
The default CLI audits read-only. Database writes require --apply.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Optional, TYPE_CHECKING

from .auction_records import (
    COVERAGE_NOTE, RecordConflictError, _canonical, _official_url, _positive,
    _row, _sha256, _tables, _text, _timestamp,
)
from .config import DB_PATH, WORK_ROOT, iso_now

if TYPE_CHECKING:
    from .auction_harvest import Fx

REGISTRY_PATH = WORK_ROOT / "editorial" / "auction_enrichments.json"
_FIELDS = {
    "record_id", "normalized_id", "source_lot_id", "source_db_sha256", "house", "sale_date",
    "lot_number", "artist_key", "title", "price_native", "price_basis", "currency_before",
    "currency_after", "url", "verified_at", "evidence", "notes",
}
_FACTS = ("normalized_id", "source_lot_id", "source_db_sha256", "house", "sale_date", "lot_number",
          "artist_key", "title", "price_native", "price_basis")
# ISO 4217 currency codes, including historical currencies that may occur in auction evidence.
_CURRENCIES = frozenset("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BOV BRL BSD
BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUC CUP CVE CZK DJF DKK DOP
DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR
IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD
MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB
PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD
SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS
VED VES VND VUV WST XAF XAG XAU XBA XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT XSU XUA YER
ZAR ZMW ZWG ZWL ATS BEF CYP DEM EEK ESP FIM FRF GRD IEP ITL LTL LUF LVL MTL NLG PTE SIT
SKK RUR BYR HRK MRO STD TRL VEF VEB ZMK ZWD ZWN ZWR
""".split())

ENRICHMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS auction_enrichment_registry (
  record_id TEXT PRIMARY KEY, normalized_id TEXT NOT NULL UNIQUE, source_lot_id NOT NULL UNIQUE,
  source_db_sha256 TEXT NOT NULL, house TEXT NOT NULL, sale_date TEXT NOT NULL, lot_number TEXT NOT NULL,
  artist_key TEXT NOT NULL, title TEXT NOT NULL, price_native REAL NOT NULL CHECK(price_native > 0),
  price_basis TEXT NOT NULL CHECK(price_basis IN ('hammer','hammer_plus_premium')),
  currency_before TEXT CHECK(currency_before IS NULL), currency_after TEXT NOT NULL,
  url TEXT NOT NULL, verified_at TEXT NOT NULL, notes TEXT NOT NULL,
  record_json TEXT NOT NULL, record_sha256 TEXT NOT NULL, registry_path TEXT NOT NULL, registered_at TEXT NOT NULL,
  publishable INTEGER NOT NULL DEFAULT 0 CHECK(publishable=0),
  store_raw INTEGER NOT NULL DEFAULT 0 CHECK(store_raw=0), images INTEGER NOT NULL DEFAULT 0 CHECK(images=0));
CREATE TABLE IF NOT EXISTS auction_enrichment_evidence (
  record_id TEXT NOT NULL, evidence_index INTEGER NOT NULL, url TEXT NOT NULL, checked_at TEXT NOT NULL,
  excerpt TEXT NOT NULL CHECK(length(excerpt) BETWEEN 1 AND 300), sha256 TEXT NOT NULL CHECK(length(sha256)=64),
  PRIMARY KEY(record_id,evidence_index), FOREIGN KEY(record_id) REFERENCES auction_enrichment_registry(record_id));
CREATE TABLE IF NOT EXISTS auction_enrichment_fx (
  record_id TEXT PRIMARY KEY, price_usd REAL, fx_rate_date TEXT, fx_rate_source TEXT,
  fx_rate_native_per_eur REAL, fx_rate_usd_per_eur REAL,
  FOREIGN KEY(record_id) REFERENCES auction_enrichment_registry(record_id));
"""
# Exact original facts and a genuinely missing original normalized currency guard every projection.
# No fuzzy identities and no coalesce with an unrelated original USD amount.
PROJECTION_JOIN_SQL = """LEFT JOIN auction_enrichment_registry e ON n.normalized_id=e.normalized_id
  AND n.source_lot_id=e.source_lot_id AND n.source_db_sha256=e.source_db_sha256
  AND typeof(n.source_lot_id)=typeof(e.source_lot_id)
  AND n.house=e.house AND n.sale_date=e.sale_date AND n.lot_number=e.lot_number
  AND n.artist_key=e.artist_key AND n.title=e.title AND n.price_native=e.price_native
  AND n.price_basis=e.price_basis AND n.currency IS NULL AND e.currency_before IS NULL AND n.status='sold'
  LEFT JOIN auction_enrichment_fx f ON f.record_id=e.record_id"""


def _validate_records(records: Any) -> list:
    if not isinstance(records, list):
        raise ValueError("auction enrichment registry records must be a list")
    ids, normalized_ids, source_ids = set(), set(), set()
    for record in records:
        if not isinstance(record, dict) or set(record) != _FIELDS:
            raise ValueError("auction enrichment fields must match the version-1 contract")
        for field in _FIELDS - {"source_lot_id", "price_native", "currency_before", "evidence", "notes"}:
            _text(record[field], field)
        source_id = record["source_lot_id"]
        if type(source_id) not in (int, str):
            raise ValueError("source_lot_id must preserve an integer or string original primary key")
        if isinstance(source_id, str):
            _text(source_id, "source_lot_id")
        if not re.fullmatch(r"[0-9a-f]{64}", record["source_db_sha256"]):
            raise ValueError("source_db_sha256 must be the lowercase SHA-256 of the original source database")
        if record["currency_before"] is not None:
            raise ValueError("currency_before must be null; only missing currencies can be enriched")
        if record["currency_after"] not in _CURRENCIES:
            raise ValueError("currency_after must be an uppercase ISO 4217 currency code")
        if record["price_basis"] not in ("hammer", "hammer_plus_premium"):
            raise ValueError("price_basis must be hammer or hammer_plus_premium")
        _positive(record["price_native"], "price_native")
        if not isinstance(record["notes"], str):
            raise ValueError("notes must be a string")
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
        if record["record_id"] in ids or record["normalized_id"] in normalized_ids or source_id in source_ids:
            raise ValueError("duplicate record_id or original normalized/source target in registry")
        ids.add(record["record_id"])
        normalized_ids.add(record["normalized_id"])
        source_ids.add(source_id)
    return sorted(records, key=lambda r: r["record_id"])


def _load_registry(registry_path: Optional[Path]) -> tuple:
    path = Path(registry_path) if registry_path is not None else REGISTRY_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("auction enrichment registry version must be 1")
    return path, _validate_records(data.get("records"))


def _evidence_rows(record: dict) -> list:
    return [(record["record_id"], i, e["url"], e["checked_at"], e["excerpt"], e["sha256"])
            for i, e in enumerate(record["evidence"])]


def _source_conflicts(con: sqlite3.Connection, record: dict, tables: set) -> list:
    from .market_normalize import _normalize_basis, _normalize_date, _normalize_price, _normalize_status
    normalized = _row(con, "SELECT * FROM normalized_lots WHERE normalized_id=?", (record["normalized_id"],)) \
        if "normalized_lots" in tables else None
    if normalized is None:
        return ["original normalized row missing"]
    bad = [field for field in _FACTS if normalized.get(field) != record[field]]
    if type(normalized["source_lot_id"]) is not type(record["source_lot_id"]):
        bad.append("source_lot_id type")
    if normalized.get("currency") is not None:
        bad.append("original currency is not missing")
    if normalized.get("status") != "sold":
        bad.append("original status is not sold")
    if dt.date.fromisoformat(record["sale_date"]) > dt.date.today():
        bad.append("original sale date is in the future")
    raw = _row(con, "SELECT * FROM raw_lots WHERE id=?", (record["source_lot_id"],)) if "raw_lots" in tables else None
    if raw is None:
        bad.append("original raw row missing")
    else:
        required = {"id", "currency", "house", "sale_date", "lot_number", "artist_key", "title", "price", "price_basis", "status"}
        if not required.issubset(raw):
            bad.append("original raw facts missing")
        else:
            if raw["id"] != record["source_lot_id"] or type(raw["id"]) is not type(record["source_lot_id"]):
                bad.append("raw source_lot_id")
            if raw["currency"] is not None and not (isinstance(raw["currency"], str) and not raw["currency"].strip()):
                bad.append("raw currency is not missing")
            facts = {k: raw[k] for k in ("house", "artist_key", "title")}
            facts.update(sale_date=_normalize_date(raw["sale_date"])[0],
                         lot_number=str(raw["lot_number"]) if raw["lot_number"] is not None else None,
                         price_native=_normalize_price(raw["price"])[0], price_basis=_normalize_basis(raw["price_basis"])[0])
            bad.extend("raw " + field for field, value in facts.items() if value != record[field])
            if _normalize_status(raw["status"])[0] != "sold":
                bad.append("raw status is not sold")
    return bad


def _conversion(record: dict, fx: Optional[Fx]) -> tuple:
    if record["currency_after"] == "USD":
        return record["price_native"], None, "identity:USD", None, None
    usd, day = fx.usd(record["price_native"], record["currency_after"], record["sale_date"]) if fx else (None, None)
    if usd is None:
        if day is not None:
            raise ValueError("missing USD conversion cannot have an FX rate date")
        return None, None, None, None, None
    _positive(usd, "converted USD price")
    if day is None or not 0 <= (dt.date.fromisoformat(record["sale_date"]) - dt.date.fromisoformat(day)).days <= 7:
        raise ValueError("historical FX must use a sale-day/prior rate within seven days")
    native = 1.0 if record["currency_after"] == "EUR" else fx.rate.get((record["currency_after"], day))
    dollar = fx.rate.get(("USD", day))
    _positive(native, "native FX rate")
    _positive(dollar, "USD FX rate")
    if usd != record["price_native"] / native * dollar:
        raise ValueError("USD conversion must agree with the actual same-day Fx rates")
    return usd, day, "ecb_fx", native, dollar


def _conversion_conflicts(record: dict, derived: Optional[dict]) -> list:
    if derived is None:
        return ["registered derived FX row missing"]
    values = tuple(derived[k] for k in ("price_usd", "fx_rate_date", "fx_rate_source",
                                       "fx_rate_native_per_eur", "fx_rate_usd_per_eur"))
    if record["currency_after"] == "USD":
        valid = values == (record["price_native"], None, "identity:USD", None, None)
    elif values[0] is None:
        valid = values == (None, None, None, None, None)
    else:
        usd, day, source, native, dollar = values
        try:
            _positive(usd, "converted USD price")
            _positive(native, "native FX rate")
            _positive(dollar, "USD FX rate")
            valid = (source == "ecb_fx" and day is not None
                     and 0 <= (dt.date.fromisoformat(record["sale_date"]) - dt.date.fromisoformat(day)).days <= 7
                     and (record["currency_after"] != "EUR" or native == 1)
                     and math.isclose(usd, record["price_native"] / native * dollar, rel_tol=1e-12))
        except (TypeError, ValueError, OverflowError, ZeroDivisionError):
            valid = False
    return [] if valid else ["registered derived FX is invalid"]


def _audit_records(con: sqlite3.Connection, path: str, records: list) -> dict:
    tables = _tables(con)
    conflicts, states = [], []
    ids = {r["record_id"] for r in records}
    if "auction_enrichment_registry" in tables:
        for (record_id,) in con.execute("SELECT record_id FROM auction_enrichment_registry ORDER BY record_id"):
            if record_id not in ids:
                conflicts.append(dict(record_id=record_id, kind="unlisted_registered_record", detail="absent from manifest"))
    has_view = con.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='lots_all'").fetchone() is not None
    for record in records:
        problems = ["source conflict: " + detail for detail in _source_conflicts(con, record, tables)]
        ledger = _row(con, "SELECT * FROM auction_enrichment_registry WHERE record_id=?", (record["record_id"],)) \
            if "auction_enrichment_registry" in tables else None
        derived = _row(con, "SELECT * FROM auction_enrichment_fx WHERE record_id=?", (record["record_id"],)) \
            if "auction_enrichment_fx" in tables else None
        provenance_valid = False
        if ledger is not None:
            canonical = _canonical(record)
            expected = {k: v for k, v in record.items() if k != "evidence"}
            expected.update(record_json=canonical, record_sha256=_sha256(canonical), publishable=0, store_raw=0, images=0)
            bad = [field for field, value in expected.items() if ledger.get(field) != value]
            evidence = con.execute(
                "SELECT record_id,evidence_index,url,checked_at,excerpt,sha256 FROM auction_enrichment_evidence "
                "WHERE record_id=? ORDER BY evidence_index", (record["record_id"],)
            ).fetchall() if "auction_enrichment_evidence" in tables else []
            if [tuple(row) for row in evidence] != _evidence_rows(record):
                bad.append("evidence")
            provenance_valid = not bad
            if bad:
                problems.append("registry conflict: " + ", ".join(bad))
            problems.extend(_conversion_conflicts(record, derived))
        elif "auction_enrichment_registry" in tables:
            used = con.execute("SELECT 1 FROM auction_enrichment_registry WHERE normalized_id=? OR source_lot_id=?",
                               (record["normalized_id"], record["source_lot_id"])).fetchone()
            if used:
                problems.append("original target already assigned to another record_id")
        visible = False
        if ledger is not None and has_view and not problems:
            expected_usd = derived["price_usd"]
            comp = "comparable_within_basis" if expected_usd is not None else "non_comparable_missing_fx"
            visible = con.execute(
                "SELECT 1 FROM lots_all WHERE house=? AND sale_date=? AND lot_number=? AND artist_key=? AND title=? "
                "AND price_native=? AND price_basis=? AND currency=? AND price_usd IS ? AND price_comparability=? LIMIT 1",
                (record["house"], record["sale_date"], record["lot_number"], record["artist_key"], record["title"],
                 record["price_native"], record["price_basis"], record["currency_after"], expected_usd, comp),
            ).fetchone() is not None
        if ledger is not None and not visible and not problems:
            problems.append("registered enrichment not projected in lots_all")
        conflicts.extend(dict(record_id=record["record_id"], kind="record_conflict", detail=p) for p in problems)
        states.append(dict(record_id=record["record_id"], normalized_id=record["normalized_id"],
                           source_lot_id=record["source_lot_id"], house=record["house"], sale_date=record["sale_date"],
                           lot_number=record["lot_number"], currency_before=None, currency_after=record["currency_after"],
                           status="conflict" if problems else ("registered" if ledger else "unregistered"),
                           registered=ledger is not None, visible=visible, provenance_valid=provenance_valid,
                           price_usd=derived["price_usd"] if derived else None, conflicts=problems))
    return dict(version=1, registry_path=path, record_count=len(records),
                registered_count=sum(s["registered"] for s in states), visible_count=sum(s["visible"] for s in states),
                conflicts=conflicts, records=states, coverage_note=COVERAGE_NOTE)


def audit(con: sqlite3.Connection, registry_path: Optional[Path] = None) -> dict:
    """Read-only original-fact, provenance, derived-FX and projection audit."""
    path, records = _load_registry(registry_path)
    return _audit_records(con, str(path), records)


def _fill_fx(con: sqlite3.Connection, records: list, fx: Optional[Fx]) -> int:
    filled = 0
    for record in records:
        derived = _row(con, "SELECT * FROM auction_enrichment_fx WHERE record_id=?", (record["record_id"],))
        if derived is None:
            values = _conversion(record, fx)
            con.execute("INSERT INTO auction_enrichment_fx VALUES (?,?,?,?,?,?)", (record["record_id"], *values))
        elif derived["price_usd"] is None:
            values = _conversion(record, fx)
            if values[0] is not None:
                con.execute("UPDATE auction_enrichment_fx SET price_usd=?,fx_rate_date=?,fx_rate_source=?,"
                            "fx_rate_native_per_eur=?,fx_rate_usd_per_eur=? WHERE record_id=?", (*values, record["record_id"]))
                filled += 1
    return filled


def apply_records(con: sqlite3.Connection, fx: Optional[Fx], registry_path: Optional[Path] = None) -> dict:
    """Atomically register exact missing-currency overlays, respecting an outer transaction."""
    path, records = _load_registry(registry_path)
    from .auction_harvest import prepare_schema
    con.execute("SAVEPOINT apply_auction_enrichments")
    try:
        prepare_schema(con)
        before = _audit_records(con, str(path), records)
        if before["conflicts"]:
            raise RecordConflictError(before["conflicts"])
        registered = unchanged = 0
        for record, state in zip(records, before["records"]):
            if state["registered"]:
                unchanged += 1
                continue
            canonical = _canonical(record)
            values = {k: v for k, v in record.items() if k != "evidence"}
            values.update(record_json=canonical, record_sha256=_sha256(canonical), registry_path=str(path), registered_at=iso_now())
            con.execute("INSERT INTO auction_enrichment_registry ({}) VALUES ({})".format(
                ",".join(values), ",".join("?" for _ in values)), tuple(values.values()))
            con.executemany("INSERT INTO auction_enrichment_evidence VALUES (?,?,?,?,?,?)", _evidence_rows(record))
            registered += 1
        filled = _fill_fx(con, records, fx)
        after = _audit_records(con, str(path), records)
        if after["conflicts"]:
            raise RecordConflictError(after["conflicts"])
        con.execute("RELEASE SAVEPOINT apply_auction_enrichments")
    except Exception:
        con.execute("ROLLBACK TO SAVEPOINT apply_auction_enrichments")
        con.execute("RELEASE SAVEPOINT apply_auction_enrichments")
        raise
    return dict(version=1, registry_path=str(path), record_count=len(records), inserted=0, registered=registered,
                enriched=registered, unchanged=unchanged-filled, fx_backfilled=filled, conflicts=after["conflicts"], records=after["records"])


def revalidate_registered(con: sqlite3.Connection, fx: Optional[Fx] = None) -> dict:
    """Revalidate preserved provenance and fill missing FX without reading any manifest file."""
    con.execute("SAVEPOINT revalidate_auction_enrichments")
    try:
        rows = con.execute("SELECT record_json FROM auction_enrichment_registry ORDER BY record_id").fetchall() \
            if "auction_enrichment_registry" in _tables(con) else []
        records = _validate_records([json.loads(row[0]) for row in rows])
        before = _audit_records(con, "persisted enrichment ledger", records)
        if before["conflicts"]:
            raise RecordConflictError(before["conflicts"])
        filled = _fill_fx(con, records, fx)
        after = _audit_records(con, "persisted enrichment ledger", records)
        if after["conflicts"]:
            raise RecordConflictError(after["conflicts"])
        con.execute("RELEASE SAVEPOINT revalidate_auction_enrichments")
    except Exception:
        con.execute("ROLLBACK TO SAVEPOINT revalidate_auction_enrichments")
        con.execute("RELEASE SAVEPOINT revalidate_auction_enrichments")
        raise
    return dict(after, fx_backfilled=filled)


def apply_default_registry(con: sqlite3.Connection, fx: Optional[Fx]) -> Optional[dict]:
    """Daily hook: only the configured auction DB may implicitly read the production manifest."""
    from .market import AUCTION_DB
    main_path = next((row[2] for row in con.execute("PRAGMA database_list") if row[1] == "main"), "")
    if not main_path or Path(main_path).resolve() != AUCTION_DB.resolve() or not REGISTRY_PATH.is_file():
        return None
    return apply_records(con, fx, REGISTRY_PATH)


def main(argv=None) -> int:
    from .auction_harvest import Fx, connect_writer
    from .market import AUCTION_DB
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    parser.add_argument("--db", type=Path, default=AUCTION_DB)
    parser.add_argument("--fx-db", type=Path, default=DB_PATH)
    parser.add_argument("--apply", action="store_true", help="explicitly register verified missing-currency overlays")
    args = parser.parse_args(argv)
    con = None
    try:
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
        error = {"error": str(exc)}
        if isinstance(exc, RecordConflictError):
            error["conflicts"] = exc.conflicts
        print(json.dumps(error, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 2
    finally:
        if con is not None:
            con.close()


if __name__ == "__main__":
    raise SystemExit(main())
