"""Read-only, source-scoped auction coverage observations and regression receipts.

Neither an artist-key bucket, a date range nor a registered historical result
establishes a unique person, continuous collection, or exhaustive world record.
The CLI reads SQLite with mode=ro and writes reports only to --out-dir.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import math
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

from . import auction_enrichments, auction_records
from .auction_enrichments import _CURRENCIES
from .config import WORK_ROOT
from .market import AUCTION_DB, JEWEL, not_art_sale

STORES = ("normalized_lots", "harvested_lots", "kr_lots")
REVIEW_QUEUE_PATH = WORK_ROOT / "editorial" / "auction_review_queue.json"
COVERAGE_NOTE = (
    "Source-scoped keys and labels are not unique people. Date ranges and house/year observations do not imply "
    "continuous or exhaustive history. Legacy/recent describe import provenance, not the age of a sale. "
    "Registered results verify specific identities, not worldwide completeness."
)
# Small losses remain visible; substantial identity losses alert even if replacement
# rows leave the total count unchanged. Any registered evidence loss always alerts.
DISAPPEARANCE_MIN_ROWS = 10
DISAPPEARANCE_MIN_FRACTION = 0.10
_BASES = {"hammer": "hammer", "premium": "hammer_plus_premium",
          "buyers_premium": "hammer_plus_premium", "hammer_plus_premium": "hammer_plus_premium"}
_UNNAMED = {"unknown", "anonymous", "unidentified", "unnamed", "작가 미상", "작가미상", "작자미상", "미상", "佚名", "無名"}
_AMBIGUOUS = re.compile(r"^(?:an?|the|pair|two|set|after|attributed to|school of|circle of|manner of|studio of|"
                        r"follower of|workshop of|various)\s", re.I)
_UNDISCLOSED = re.compile(r"undisclosed|not[_ -]disclosed|withheld|non[_ -]public|price[_ -]on[_ -]request", re.I)
_REVIEW_FIELDS = {
    "record_id", "artist_key", "house", "sale_id", "lot_number", "sale_date", "title", "currency", "price_native",
    "price_basis", "status", "url", "checked_at", "evidence", "notes",
}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _asof(value: Any) -> dt.date:
    if value is None:
        return dt.date.today()
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("as_of must be an ISO YYYY-MM-DD date")
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("as_of must be an ISO YYYY-MM-DD date") from exc


def _date(value: Any) -> tuple:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "missing"
    try:
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        return dt.date.fromisoformat(value), None
    except ValueError:
        return None, "invalid"


def _missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _positive(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _locator(store: str, values: list) -> str:
    return store + ":" + _json(values)


def _issue(locator: str, code: str, detail: str, actionable: bool = True, **fields) -> dict:
    return dict(id=locator + "#" + code, locator=locator, code=code, actionable=actionable, detail=detail, **fields)


def _rows(con: sqlite3.Connection, sql: str):
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    while True:
        batch = cursor.fetchmany(1000)
        if not batch:
            return
        for row in batch:
            yield dict(zip(names, row))


def _classification(label: Any, row: dict) -> str:
    if label is None:
        return "unnamed_null"
    if not str(label).strip():
        return "unnamed_blank"
    if str(label).strip().lower() in _UNNAMED:
        return "unnamed_label"
    if not_art_sale(row.get("sale_name")) or JEWEL.search(str(label) + " " + str(row.get("title") or "")):
        return "likely_non_art"
    if len(str(label)) > 120 or _AMBIGUOUS.match(str(label)):
        return "ambiguous"
    return "named_candidate"


def _range() -> dict:
    return dict(rows=0, dated_rows=0, missing_dates=0, invalid_dates=0, future_dates=0,
                first=None, last=None, observed_years=Counter())


def _observe_range(target: dict, day: Optional[dt.date], error: Optional[str], as_of: dt.date) -> None:
    target["rows"] += 1
    if error:
        target[error + "_dates"] += 1
    else:
        iso = day.isoformat()
        target["dated_rows"] += 1
        target["future_dates"] += day > as_of
        target["first"] = min(target["first"] or iso, iso)
        target["last"] = max(target["last"] or iso, iso)
        target["observed_years"][str(day.year)] += 1


def _stats(target: dict, key: tuple, amount: float, raw_basis: Any) -> None:
    if key not in target:
        target[key] = dict(rows=0, minimum=amount, maximum=amount, source_bases=Counter())
    stats = target[key]
    stats["rows"] += 1
    stats["minimum"] = min(stats["minimum"], amount)
    stats["maximum"] = max(stats["maximum"], amount)
    stats["source_bases"][str(raw_basis)] += 1


def _statistics(target: dict, usd: bool = False) -> list:
    return [dict(currency="USD" if usd else key[0], basis=key[0] if usd else key[1], **target[key])
            for key in sorted(target)]


def _registry_audits(con: sqlite3.Connection, tables: set) -> tuple:
    """Use the actual registry auditors; never substitute an artist's maximum price."""
    reports, issues, verified, benchmark_rows, supplement_targets = {}, [], {}, defaultdict(list), set()
    auditors = [("auction_records", auction_records, "auction_record_registry")]
    if "auction_enrichment_registry" in tables or auction_enrichments.REGISTRY_PATH.is_file():
        auditors.append(("auction_enrichments", auction_enrichments, "auction_enrichment_registry"))
    for name, module, table in auditors:
        try:
            report = module.audit(con)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            issues.append(_issue(_locator(name, []), "registry_audit_failed", str(exc), store=name))
            reports[name] = dict(error=str(exc), records=[], conflicts=[])
            continue
        reports[name] = report
        ledger = {row["record_id"]: row for row in _rows(con, "SELECT * FROM " + table)} if table in tables else {}
        good, locations = {}, {}
        for state in report["records"]:
            record_id = state["record_id"]
            locator = _locator(name, [record_id])
            if not state["registered"]:
                issues.append(_issue(locator, "registry_record_missing", "Manifest identity is not registered.", store=name))
            elif not state["provenance_valid"]:
                issues.append(_issue(locator, "registry_evidence_invalid", "Registered provenance is missing or conflicting.", store=name))
            if state["registered"] and not state["visible"]:
                issues.append(_issue(locator, "registry_record_not_visible", "Registered identity is not visible in lots_all.", store=name))
            if state["conflicts"]:
                issues.append(_issue(locator, "registry_record_conflict", "; ".join(sorted(state["conflicts"])), store=name))
            valid = state["registered"] and state["visible"] and state["provenance_valid"] and not state["conflicts"]
            if name == "auction_records" and state["registered"] and state["provenance_valid"]:
                supplement_targets.add((state["house"], state["sale_id"], state["lot_number"]))
            if not valid:
                continue
            good[record_id] = state
            verified[name + ":" + record_id] = ledger[record_id]["record_sha256"]
            if name == "auction_records":
                locations[record_id] = []
                if state["duplicate_normalized_id"]:
                    locations[record_id].append(_locator("normalized_lots", [state["duplicate_normalized_id"]]))
                if state["harvested"]:
                    locations[record_id].append(_locator("harvested_lots", [state["house"], state["sale_id"], state["lot_number"]]))
        known_ids = {state["record_id"] for state in report["records"]}
        for conflict in report["conflicts"]:
            if conflict["record_id"] not in known_ids:
                issues.append(_issue(_locator(name, [conflict["record_id"]]), "registry_record_conflict",
                                     conflict["kind"] + ": " + conflict["detail"], store=name))
        if name == "auction_records":
            # Duplicate registry aliases can point at another registered identity.
            for record_id in good:
                target, seen = record_id, set()
                while target in good and target not in seen:
                    seen.add(target)
                    if locations.get(target):
                        for locator in locations[target]:
                            benchmark_rows[locator].append(record_id)
                        break
                    target = good[target]["duplicate_of_record_id"]
    return reports, issues, verified, benchmark_rows, supplement_targets


def _validate_review_records(data: Any) -> list:
    if not isinstance(data, dict) or set(data) != {"version", "records"} or type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("review queue requires version 1 and records")
    if not isinstance(data["records"], list):
        raise ValueError("review queue records must be a list")
    ids = set()
    for record in data["records"]:
        if not isinstance(record, dict) or set(record) != _REVIEW_FIELDS:
            raise ValueError("review queue record fields must match the version-1 contract")
        for field in _REVIEW_FIELDS - {"price_native", "price_basis", "evidence", "notes"}:
            auction_records._text(record[field], field)
        if record["record_id"] in ids:
            raise ValueError("duplicate review queue record_id")
        ids.add(record["record_id"])
        if record["price_basis"] is not None or record["status"] != "awaiting_price_basis":
            raise ValueError("review queue records must retain null price_basis and awaiting_price_basis status")
        if record["currency"] not in _CURRENCIES:
            raise ValueError("review queue currency must be an ISO 4217 code")
        auction_records._positive(record["price_native"], "price_native")
        day, error = _date(record["sale_date"])
        checked = auction_records._timestamp(record["checked_at"], "checked_at")
        if error or day > checked.date():
            raise ValueError("review queue sale_date must be valid and on or before checked_at")
        auction_records._official_url(record["url"], record["house"])
        if not isinstance(record["notes"], str):
            raise ValueError("review queue notes must be a string")
        if not isinstance(record["evidence"], list) or not record["evidence"]:
            raise ValueError("review queue requires official evidence excerpts")
        for evidence in record["evidence"]:
            if not isinstance(evidence, dict) or set(evidence) != {"url", "checked_at", "excerpt", "sha256"}:
                raise ValueError("invalid review queue evidence fields")
            auction_records._official_url(evidence["url"], record["house"])
            evidence_checked = auction_records._timestamp(evidence["checked_at"], "evidence checked_at")
            if evidence_checked > checked or evidence_checked.date() < day:
                raise ValueError("review evidence checked_at must be between sale_date and checked_at")
            excerpt = auction_records._text(evidence["excerpt"], "excerpt")
            if len(excerpt) > 300 or evidence["sha256"] != auction_records._sha256(excerpt):
                raise ValueError("review evidence requires at most 300 characters and their UTF-8 sha256")
    return sorted(data["records"], key=lambda record: record["record_id"])


def _review_queue(registry: dict, baseline: Optional[dict]) -> tuple:
    """Observe pending evidence only; never turn review candidates into auction rows."""
    path = Path(REVIEW_QUEUE_PATH)
    report = dict(path=str(path), present=False, valid=True, warnings=[], records=[])
    issues, records = [], []
    text = None
    try:
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            pass
        else:
            report["present"] = True
            records = _validate_review_records(json.loads(text))
    except (OSError, ValueError, TypeError) as exc:
        report.update(present=True, valid=False, invalid_input_text=text)
        report["warnings"].append("Invalid review queue: " + str(exc))
        issues.append(_issue("review_queue:input", "review_queue_invalid", report["warnings"][0], store="review_queue"))
    current_ids = {record["record_id"] for record in records}
    # Removing an optional input cannot silently resolve previously known gaps.
    observed_before = baseline.get("review_queue", {}).get("records", []) if baseline is not None else []
    merged = {record["record_id"]: dict(record) for record in observed_before}
    merged.update((record["record_id"], dict(record)) for record in records)
    valid_ids = {state["record_id"] for state in registry.get("auction_records", {}).get("records", [])
                 if state["registered"] and state["visible"] and state["provenance_valid"] and not state["conflicts"]}
    for record_id, record in sorted(merged.items()):
        resolved = record_id in valid_ids
        record.update(review_status="resolved" if resolved else "pending", carried_from_baseline=record_id not in current_ids)
        report["records"].append(record)
        if not resolved:
            issues.append(_issue("review_queue:" + record_id, "evidence_pending",
                                 "Known identity and native amount await verified price-basis evidence; not ingested.",
                                 actionable=False, store="review_queue", record_id=record_id,
                                 artist_key=record["artist_key"], house=record["house"]))
    report.update(input_record_count=len(records), record_count=len(merged),
                  pending_review_count=sum(record["review_status"] == "pending" for record in report["records"]),
                  resolved_count=sum(record["review_status"] == "resolved" for record in report["records"]))
    return report, issues


def _load_baseline(baseline: Any) -> Optional[dict]:
    if baseline is None:
        return None
    if isinstance(baseline, (str, Path)):
        path = Path(baseline)
        baseline = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(baseline, dict):
            raise ValueError("baseline must be a version-1 audit or receipt")
        if baseline.get("kind") == "auction_coverage_receipt":
            artifacts = baseline["artifacts"]
            inventory = {store: [] for store in STORES}
            expected = {store: [] for store in STORES}
            with (path.parent / artifacts["inventory"]).open(encoding="utf-8") as source:
                for line in source:
                    row = json.loads(line)
                    expected[row["store"]].append(row["locator"])
                    if row["present"]:
                        inventory[row["store"]].append(row["locator"])
            with (path.parent / artifacts["issues"]).open(encoding="utf-8") as source:
                issues = [json.loads(line) for line in source]
            review_queue = json.loads((path.parent / artifacts["review_queue"]).read_text(encoding="utf-8")) \
                if "review_queue" in artifacts else dict(records=[])
            baseline = dict(version=baseline["version"], inventory=inventory, expected_inventory=expected, issues=issues,
                            verified_records=baseline["verified_records"],
                            expected_verified_records=baseline["expected_verified_records"], review_queue=review_queue)
    if not isinstance(baseline, dict) or baseline.get("version") != 1:
        raise ValueError("baseline must be a version-1 audit or receipt")
    for field in ("inventory", "expected_inventory"):
        if field not in baseline and field == "expected_inventory":
            continue
        if not isinstance(baseline.get(field), dict) or any(
            not isinstance(baseline[field].get(store), list)
            or any(not isinstance(value, str) for value in baseline[field][store]) for store in STORES
        ):
            raise ValueError("baseline has invalid source-row inventory")
    if not isinstance(baseline.get("issues"), list) or any(
        not isinstance(issue, dict) or not all(isinstance(issue.get(field), str) for field in ("id", "locator", "code"))
        for issue in baseline["issues"]
    ):
        raise ValueError("baseline has invalid issue identities")
    for field in ("verified_records", "expected_verified_records"):
        value = baseline.get(field, {})
        if not isinstance(value, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()):
            raise ValueError("baseline has invalid registered evidence fingerprints")
    review_queue = baseline.get("review_queue", dict(records=[]))
    if not isinstance(review_queue, dict) or not isinstance(review_queue.get("records"), list):
        raise ValueError("baseline has invalid review queue records")
    for record in review_queue["records"]:
        if not isinstance(record, dict) or not _REVIEW_FIELDS.issubset(record) or record.get("review_status") not in ("pending", "resolved"):
            raise ValueError("baseline has invalid review queue records")
    _validate_review_records(dict(version=1, records=[{field: record[field] for field in _REVIEW_FIELDS}
                                                     for record in review_queue["records"]]))
    return baseline


def _delta(issues: list, inventory: dict, verified: dict, baseline: Optional[dict]) -> tuple:
    expected = {store: set(inventory[store]) for store in STORES}
    expected_verified = dict(verified)
    if baseline is not None:
        old_inventory = baseline.get("expected_inventory", baseline["inventory"])
        for store in STORES:
            previous = set(old_inventory[store])
            missing = previous - set(inventory[store])
            expected[store].update(previous)
            significant = len(missing) >= DISAPPEARANCE_MIN_ROWS or (
                bool(previous) and len(missing) / len(previous) >= DISAPPEARANCE_MIN_FRACTION)
            for locator in sorted(missing):
                issues.append(_issue(locator, "source_row_missing", "Previously observed source row is absent.",
                                     actionable=significant, store=store))
        expected_verified = dict(baseline.get("expected_verified_records", baseline.get("verified_records", {})))
        for key, fingerprint in verified.items():
            expected_verified.setdefault(key, fingerprint)
        for key, fingerprint in sorted(expected_verified.items()):
            if key not in verified or verified[key] != fingerprint:
                name, record_id = key.split(":", 1)
                issues.append(_issue(_locator(name, [record_id]), "registered_evidence_lost",
                                     "Previously verified identity/evidence is missing, invalid or changed.", store=name))
    # More than one registry conflict can have the same row/code; details do not
    # become new daily alerts when wording or counts change.
    unique = {}
    for issue in issues:
        if issue["id"] in unique:
            unique[issue["id"]]["detail"] += "; " + issue["detail"]
        else:
            unique[issue["id"]] = issue
    current = dict(sorted(unique.items()))
    previous = {issue["id"]: issue for issue in baseline["issues"]} if baseline is not None else {}
    new = [issue for key, issue in current.items() if key not in previous] if baseline is not None else []
    delta = dict(initial=baseline is None, existing=list(current.values()) if baseline is None else [], new=new,
                 resolved=[previous[key] for key in sorted(previous.keys() - current.keys())],
                 persistent=[issue for key, issue in current.items() if key in previous],
                 new_actionable_count=sum(bool(issue["actionable"]) for issue in new))
    delta["counts"] = {key: len(delta[key]) for key in ("existing", "new", "resolved", "persistent")}
    return list(current.values()), delta, {store: sorted(expected[store]) for store in STORES}, expected_verified


def audit(con: sqlite3.Connection, as_of=None, baseline=None) -> dict:
    """Observe every source row without writes, repairs, collection or alias merging.

    ``baseline`` accepts a previous result or a persisted receipt path. Raw means
    the unoverlaid fields in each lot store, not a second count of raw_lots.
    Only one fetchmany batch of source rows is materialized at a time; aggregates,
    issue identities and row locators are retained for complete output/deltas.
    """
    as_of = _asof(as_of)
    baseline = _load_baseline(baseline)
    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not any(store in tables for store in STORES):
        raise ValueError("database contains no auction lot stores")
    registry, issues, verified, benchmarks, supplements = _registry_audits(con, tables)
    review_queue, review_issues = _review_queue(registry, baseline)
    issues.extend(review_issues)
    enrichment = registry.get("auction_enrichments", {})
    valid_enrichments = {state["record_id"] for state in enrichment.get("records", [])
                         if state["registered"] and state["visible"] and state["provenance_valid"] and not state["conflicts"]}
    overlay = {"auction_enrichment_registry", "auction_enrichment_fx"}.issubset(tables)
    groups, ranges, observations = {}, {}, {}
    counts, raw_missing, effective_missing, classes, issue_counts = Counter(), Counter(), Counter(), Counter(), Counter()
    store_summaries = {}
    native_stats, usd_stats = {}, {}
    inventory = {store: [] for store in STORES}
    for store in STORES:
        store_counts, store_raw, store_effective = Counter(), Counter(), Counter()
        store_summaries[store] = dict(present=store in tables, counts=store_counts,
                                      raw_missing_fields=store_raw, effective_missing_fields=store_effective)
        if store not in tables:
            continue
        sql = "SELECT rowid AS _rowid, * FROM " + store + " ORDER BY " + {
            "normalized_lots": "normalized_id", "harvested_lots": "house,sale_id,lot_number",
            "kr_lots": "house,sale_name,sale_date,lot_number"}[store]
        if store == "normalized_lots" and overlay:
            from .auction_enrichments import PROJECTION_JOIN_SQL
            sql = ("SELECT n.rowid AS _rowid,n.*,e.record_id AS _enrichment_id,e.currency_after AS _currency_after,"
                   "f.price_usd AS _price_usd,f.fx_rate_date AS _fx_rate_date FROM normalized_lots n "
                   + PROJECTION_JOIN_SQL + " ORDER BY n.normalized_id")
        for row in _rows(con, sql):
            house = row.get("house")
            label = row.get("artist") if store == "kr_lots" else row.get("artist_key")
            artist_label = row.get("artist") if store == "kr_lots" else row.get("artist_raw")
            key = _locator(store, [house, label])
            identity = ([row.get("normalized_id")] if store == "normalized_lots" else
                        [house, row.get("sale_id"), row.get("lot_number")] if store == "harvested_lots" else
                        [house, row.get("sale_name"), row.get("sale_date"), row.get("lot_number")])
            if any(value is None for value in identity):
                identity.append({"rowid": row["_rowid"]})
            locator = _locator(store, identity)
            inventory[store].append(locator)
            if store == "normalized_lots" or (store == "kr_lots" and not str(row.get("source_file") or "").startswith("api:")):
                stratum = "legacy"
            elif store == "harvested_lots" and tuple(identity[:3]) in supplements:
                stratum = "verified_supplement"
            else:
                stratum = "recent"
            if key not in groups:
                groups[key] = dict(key=key, source=store, house=house, artist_key=label if store != "kr_lots" else None,
                                   artist_label=label if store == "kr_lots" else None, labels=Counter(), counts=Counter(),
                                   classifications=Counter(), raw_missing_fields=Counter(), effective_missing_fields=Counter(),
                                   source_ranges={}, native_statistics={}, usd_statistics={}, registered_records=set(),
                                   enrichment_record_ids=set(), issue_counts=Counter())
            group = groups[key]
            group["labels"][artist_label] += 1
            classification = _classification(label, row)
            classes[classification] += 1
            group["classifications"][classification] += 1
            group["registered_records"].update(benchmarks.get(locator, []))
            if store == "kr_lots":
                row.update(currency="KRW", price_basis="hammer", price_native=row.get("price_krw"),
                           status="sold" if row.get("sold") == 1 else "unsold", price_usd=None)
            raw = {field: row.get(field) for field in ("sale_date", "currency", "price_basis", "price_native", "artist_key",
                                                      "title", "lot_number")}
            raw["artist_key"] = label
            enriched = row.get("_enrichment_id") in valid_enrichments
            if enriched:
                row.update(currency=row["_currency_after"], price_usd=row["_price_usd"], fx_rate_date=row["_fx_rate_date"])
                group["enrichment_record_ids"].add(row["_enrichment_id"])
            effective = dict(raw, currency=row.get("currency"))
            for field in raw:
                if _missing(raw[field]):
                    for target in (raw_missing, store_raw, group["raw_missing_fields"]):
                        target[field] += 1
                if _missing(effective[field]):
                    for target in (effective_missing, store_effective, group["effective_missing_fields"]):
                        target[field] += 1
            day, date_error = _date(row.get("sale_date"))
            valid_day = day is not None and day <= as_of
            range_key = (store, house, stratum)
            if range_key not in ranges:
                ranges[range_key] = _range()
            _observe_range(ranges[range_key], day, date_error, as_of)
            group["source_ranges"].setdefault(stratum, _range())
            _observe_range(group["source_ranges"][stratum], day, date_error, as_of)
            year_key = (store, house, stratum, day.year if day else None)
            observations.setdefault(year_key, Counter())
            local_counts = Counter(rows=1, enriched_rows=int(enriched))
            status = str(row.get("status") or "unknown").lower()
            sold = status in ("sold", "sold_undisclosed")
            upcoming = status in ("open", "upcoming")
            undisclosed = bool(_UNDISCLOSED.search(" ".join(str(row.get(field) or "") for field in
                                                          ("status", "price_reason", "price_comparability"))))
            local_counts["sold"] += sold
            local_counts["upcoming"] += upcoming
            local_counts["known_not_sold"] += status in ("unsold", "bought_in", "withdrawn", "cancelled", "passed")
            local_counts["known_undisclosed"] += undisclosed
            basis = _BASES.get(row.get("price_basis"))
            currency, amount, usd = row.get("currency"), row.get("price_native"), row.get("price_usd")
            valid_currency = isinstance(currency, str) and currency in _CURRENCIES
            native_ok = sold and _positive(amount) and valid_day and basis is not None and valid_currency
            local_counts["native_comparable"] += native_ok
            if native_ok:
                for target in (native_stats, group["native_statistics"]):
                    _stats(target, (currency, basis), amount, row.get("price_basis"))
            row_issues = []
            if date_error:
                row_issues.append(("sale_date_" + date_error, "Sale date is " + date_error + ".", True))
            elif not valid_day and not upcoming:
                row_issues.append(("sale_date_future", "Sale date is after the audit as-of date.", True))
            if sold and not undisclosed:
                if amount is None:
                    row_issues.append(("sold_price_unverified", "Sold price/disclosure status requires verification.", True))
                elif not _positive(amount):
                    row_issues.append(("sold_price_nonpositive", "Sold price is not a positive finite amount.", True))
                if _missing(currency):
                    row_issues.append(("currency_missing", "Effective native currency is missing.", True))
                elif not valid_currency:
                    row_issues.append(("currency_invalid", "Effective currency is not a recognized ISO 4217 code.", True))
                if _positive(amount) and basis is None:
                    row_issues.append(("price_basis_unverified", "Native price basis is not a documented hammer/premium basis.", True))
            if status in ("unknown", "", "none"):
                row_issues.append(("sale_status_unverified", "Sale outcome requires verification.", False))
            projection_valid = False
            if sold and _positive(amount) and valid_currency and store != "kr_lots":
                if currency == "USD":
                    projection_valid = _positive(usd) and math.isclose(usd, amount, rel_tol=1e-9, abs_tol=0.005)
                    if not projection_valid:
                        row_issues.append(("usd_identity_mismatch", "USD-native result has a missing or inconsistent USD projection.", True))
                elif currency == "KRW" and usd is None:
                    local_counts["native_only_krw"] += native_ok
                elif usd is None:
                    row_issues.append(("fx_unresolved", "Historical USD conversion unavailable; native amount is retained.", False))
                else:
                    fx_day, fx_error = _date(row.get("fx_rate_date"))
                    projection_valid = _positive(usd) and fx_error is None and day is not None and 0 <= (day - fx_day).days <= 7
                    if not _positive(usd) or fx_error or (day is not None and not projection_valid):
                        row_issues.append(("fx_invalid", "USD conversion lacks a valid sale-day/prior-seven-day rate.", True))
                    elif day is None:
                        row_issues.append(("fx_unresolved", "USD conversion cannot be verified without a valid sale date.", False))
            if store == "kr_lots" and native_ok:
                local_counts["native_only_krw"] += 1
            usd_ok = native_ok and projection_valid
            local_counts["usd_eligible"] += usd_ok
            if usd_ok:
                for target in (usd_stats, group["usd_statistics"]):
                    _stats(target, (basis,), usd, row.get("price_basis"))
            for code, detail, actionable in row_issues:
                group["issue_counts"][code] += 1
                issues.append(_issue(locator, code, detail, actionable, store=store, key=key,
                                     raw_currency=raw["currency"], effective_currency=currency, enrichment_applied=enriched))
            for target in (counts, store_counts, group["counts"], observations[year_key]):
                target.update(local_counts)
    issues, delta, expected_inventory, expected_verified = _delta(issues, inventory, verified, baseline)
    for issue in issues:
        issue_counts[issue["code"]] += 1
    for group in groups.values():
        group["labels"] = [dict(label=label, rows=count) for label, count in sorted(group["labels"].items(), key=lambda x: _json(x[0]))]
        group["native_statistics"] = _statistics(group["native_statistics"])
        group["usd_statistics"] = _statistics(group["usd_statistics"], usd=True)
        group["registered_records"] = sorted(group["registered_records"])
        group["enrichment_record_ids"] = sorted(group["enrichment_record_ids"])
        group["benchmark_status"] = "registered_identity_verified" if group["registered_records"] else "unverified"
    registry_failures = sum(issue["code"].startswith(("registry_", "registered_evidence_")) for issue in issues)
    summary = dict(counts=counts, store_counts=store_summaries, scoped_key_count=len(groups), classifications=classes,
                   raw_missing_fields=raw_missing, effective_missing_fields=effective_missing, issue_counts=issue_counts,
                   issue_count=len(issues), registry_failure_count=registry_failures,
                   pending_review_count=review_queue["pending_review_count"], audit_warning_count=len(review_queue["warnings"]),
                   native_statistics=_statistics(native_stats), usd_statistics=_statistics(usd_stats, usd=True),
                   source_rows_missing=sum(issue["code"] == "source_row_missing" for issue in issues),
                   delta=delta["counts"], new_actionable_count=delta["new_actionable_count"])
    return dict(version=1, as_of=as_of.isoformat(), generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                coverage_note=COVERAGE_NOTE, summary=summary, registry_audits=registry, review_queue=review_queue,
                artist_keys=[groups[key] for key in sorted(groups)], issues=issues, delta=delta,
                source_ranges=[dict(source=key[0], house=key[1], stratum=key[2], **ranges[key]) for key in sorted(ranges, key=_json)],
                house_year_observations=[dict(source=key[0], house=key[1], stratum=key[2], year=key[3], counts=observations[key])
                                         for key in sorted(observations, key=_json)],
                inventory={store: sorted(inventory[store]) for store in STORES}, expected_inventory=expected_inventory,
                verified_records=verified, expected_verified_records=expected_verified,
                exit_code=int(bool(registry_failures or review_queue["warnings"] or delta["new_actionable_count"])))


def write_report(report: dict, out_dir: Path) -> Path:
    """Write full JSONL artifacts plus immutable timestamp/latest baseline receipts."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.fromisoformat(report["generated_at"]).strftime("%Y%m%dT%H%M%S%fZ")
    prefix = "coverage-" + stamp
    artifacts = {kind: prefix + "-" + kind + ".jsonl" for kind in ("artist_keys", "issues", "inventory", "delta")}
    artifacts["review_queue"] = prefix + "-review_queue.json"
    with (out_dir / artifacts["review_queue"]).open("x", encoding="utf-8") as output:
        output.write(_json(report["review_queue"]) + "\n")
    for kind in ("artist_keys", "issues"):
        with (out_dir / artifacts[kind]).open("x", encoding="utf-8") as output:
            for row in report[kind]:
                output.write(_json(row) + "\n")
    with (out_dir / artifacts["inventory"]).open("x", encoding="utf-8") as output:
        for store in STORES:
            current = set(report["inventory"][store])
            for locator in report["expected_inventory"][store]:
                output.write(_json(dict(store=store, locator=locator, present=locator in current)) + "\n")
    with (out_dir / artifacts["delta"]).open("x", encoding="utf-8") as output:
        for state in ("existing", "new", "resolved", "persistent"):
            for issue in report["delta"][state]:
                output.write(_json(dict(state=state, issue=issue)) + "\n")
    receipt = {key: report[key] for key in ("version", "as_of", "generated_at", "coverage_note", "summary", "registry_audits",
                                           "source_ranges", "house_year_observations", "verified_records",
                                           "expected_verified_records", "exit_code")}
    receipt.update(kind="auction_coverage_receipt", artifacts=artifacts, baseline_initial=report["delta"]["initial"],
                   review_queue={key: value for key, value in report["review_queue"].items() if key not in ("records", "invalid_input_text")},
                   disappearance_policy=dict(min_rows=DISAPPEARANCE_MIN_ROWS, min_fraction=DISAPPEARANCE_MIN_FRACTION))
    text = _json(receipt) + "\n"
    path = out_dir / (prefix + ".json")
    with path.open("x", encoding="utf-8") as output:
        output.write(text)
    latest = out_dir / "latest.json"
    temporary = out_dir / (prefix + "-latest.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(latest)
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=AUCTION_DB)
    parser.add_argument("--asof", type=_asof)
    parser.add_argument("--out-dir", type=Path, default=WORK_ROOT / "work" / "audit" / "auction_coverage")
    args = parser.parse_args(argv)
    try:
        latest = args.out_dir / "latest.json"
        with contextlib.closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            # All reads share one snapshot; no schema setup or write-capable connection.
            con.execute("BEGIN")
            report = audit(con, args.asof, latest if latest.exists() else None)
        receipt = write_report(report, args.out_dir)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        print("Auction coverage audit failed: " + str(exc), file=sys.stderr)
        return 2
    summary = report["summary"]
    print(_json(dict(as_of=report["as_of"], rows=summary["counts"].get("rows", 0),
                     scoped_keys=summary["scoped_key_count"], issues=summary["issue_count"],
                     delta=summary["delta"], new_actionable=summary["new_actionable_count"],
                     pending_review_count=summary["pending_review_count"], audit_warnings=summary["audit_warning_count"],
                     registry_failures=summary["registry_failure_count"], receipt=str(receipt), exit_code=report["exit_code"])))
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
