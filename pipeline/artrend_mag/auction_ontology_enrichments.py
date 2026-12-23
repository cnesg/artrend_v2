"""Preview verified missing-currency repairs in the existing ontology; writes require --apply.

Only exact registered, source-hash-validated lots are eligible. Original source rows
and native PostgreSQL facts are never changed. Every apply requires an immutable
project before receipt and a single, full-preimage-guarded PostgreSQL transaction.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from . import auction_enrichments
from .auction_ontology_import import _native_decimal, _one, load_importer, persist_report
from .config import WORK_ROOT, iso_now
from .market import AUCTION_DB

ROOT = WORK_ROOT
REPORT = ROOT / "work/audit/verified_auction_ontology_enrichments.json"
LEGACY_DATASET = "data/art_market.db"
NORMALIZED_DATASET = "auction_normalized.sqlite#normalized_lots"
MONEY_FIELDS = frozenset(("est_low", "est_high", "price", "amount_usd", "amount_usd_real2024"))
DERIVED_FIELDS = frozenset(("currency", "amount_usd", "amount_usd_real2024"))
RAW_FIELDS = frozenset((
    "id", "house", "price_basis", "sale_date", "sale_year", "sale_name", "location", "currency",
    "artist_raw", "artist_key", "title", "lot_number", "status", "est_low", "est_high", "price",
    "amount_usd", "amount_usd_real2024", "lot_url",
))


def _money_equal(left, right):
    if left is None or right is None:
        return left is None and right is None
    a, b = _native_decimal(left), _native_decimal(right)
    return a is not None and b is not None and a == b


def _amount(value):
    if value is None:
        return None
    if _native_decimal(value) is None:
        raise ValueError(f"Invalid positive numeric amount: {value!r}")
    return str(value)


def _original_amount(value):
    # The installed original build_tables.py imported pos(float(raw)), not normalized USD.
    if value is None or value == "":
        return None
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError, OverflowError):
        return None
    return str(number) if math.isfinite(number) and number > 0 else None


def _pg_lot(lot):
    result = {}
    for field, value in lot.items():
        if field in MONEY_FIELDS:
            result[field] = _amount(value)
        elif field == "sale_year":
            result[field] = int(value) if value is not None and value != "" else None
        else:
            # Both installed CSV loaders send empty fields as PostgreSQL NULL.
            result[field] = str(value) if value is not None and value != "" else None
    return result


def _legacy_lot(raw, importer):
    lot = {field: raw[field] for field in (
        "house", "sale_name", "sale_date", "sale_year", "location", "lot_number", "artist_raw",
        "artist_key", "title", "status", "currency", "price_basis", "est_low", "est_high", "price",
        "amount_usd", "amount_usd_real2024",
    )}
    lot.update(lot_uid=f"mkt_{raw['id']}", sale_id=None, medium=None, year_made=None,
               status_raw=raw["status"] or None, status=importer.normalize_status(raw["status"]),
               lot_url=raw["lot_url"] or None, source_dataset=LEGACY_DATASET)
    for field in MONEY_FIELDS:
        lot[field] = _original_amount(raw[field])
    return _pg_lot(lot)


def build_candidates(con, importer, registry_path=None):
    """SELECT-only resolution using the existing audited overlay's exact guarded join."""
    path, records = auction_enrichments._load_registry(registry_path)
    audit = auction_enrichments.audit(con, path)
    if (audit["conflicts"] or audit["registered_count"] != len(records)
            or audit["visible_count"] != len(records)):
        raise ValueError("Resolve registered currency-overlay conflicts before ontology repair: "
                         + json.dumps(audit, ensure_ascii=False))
    if not records:
        return []
    metadata = importer.read_import_metadata(con)
    if metadata.get("source_table") != "lots" or metadata.get("source_primary_key") != "id":
        raise ValueError("Original source metadata must identify lots.id")
    candidates, seen = [], set()
    for record in records:
        record_id = record["record_id"]
        if metadata.get("source_db_sha256") != record["source_db_sha256"]:
            raise ValueError(f"{record_id}: original source metadata hash conflict")
        normalized = _one(con, "SELECT * FROM normalized_lots WHERE normalized_id=? AND source_lot_id=? "
                          "AND typeof(source_lot_id)=typeof(?) AND source_db_sha256=?",
                          (record["normalized_id"], record["source_lot_id"], record["source_lot_id"],
                           record["source_db_sha256"]), "Exact normalized currency target")
        references = con.execute("SELECT count(*) FROM normalized_lots WHERE source_lot_id=?",
                                 (record["source_lot_id"],)).fetchone()[0]
        if references != 1:
            raise ValueError(f"{record_id}: ambiguous normalized/raw reference")
        raw = _one(con, "SELECT * FROM raw_lots WHERE id=?", (record["source_lot_id"],), "Original raw target")
        if not RAW_FIELDS.issubset(raw):
            raise ValueError(f"{record_id}: original raw import facts missing")
        projected = _one(con, "SELECT e.record_id,e.record_json,e.record_sha256,"
                         "CASE WHEN e.record_id IS NOT NULL THEN e.currency_after ELSE n.currency END AS currency,"
                         "CASE WHEN e.record_id IS NOT NULL THEN f.price_usd ELSE n.price_usd END AS price_usd,"
                         "CASE WHEN e.record_id IS NULL THEN n.price_comparability "
                         "WHEN n.sale_date > date('now') THEN 'non_comparable_future_date' "
                         "WHEN f.price_usd IS NOT NULL THEN 'comparable_within_basis' "
                         "ELSE 'non_comparable_missing_fx' END AS price_comparability,"
                         "f.fx_rate_date,f.fx_rate_source,f.fx_rate_native_per_eur,f.fx_rate_usd_per_eur "
                         "FROM normalized_lots n " + auction_enrichments.PROJECTION_JOIN_SQL
                         + " WHERE n.normalized_id=? AND n.source_lot_id=? AND n.source_db_sha256=? AND e.record_id=?",
                         (record["normalized_id"], record["source_lot_id"], record["source_db_sha256"], record_id),
                         "Guarded registered currency projection")
        canonical = auction_enrichments._canonical(record)
        if (projected["record_json"] != canonical
                or projected["record_sha256"] != auction_enrichments._sha256(canonical)):
            raise ValueError(f"{record_id}: manifest changed during source audit")
        usd = _amount(projected["price_usd"])
        comparability = "comparable_within_basis" if usd is not None else "non_comparable_missing_fx"
        if projected["currency"] != record["currency_after"] or projected["price_comparability"] != comparability:
            raise ValueError(f"{record_id}: guarded currency/FX projection conflict")
        row = dict(normalized, raw_sale_year=raw["sale_year"], raw_status=raw["status"], raw_price=raw["price"],
                   raw_amount_usd=raw["amount_usd"], raw_amount_usd_real2024=raw["amount_usd_real2024"],
                   raw_est_low=raw["est_low"], raw_est_high=raw["est_high"], lot_url=raw["lot_url"])
        imported = importer.normalized_candidate(row, metadata.get("imported_at"))
        if imported.get("date_error"):
            raise ValueError(f"{record_id}: {imported['date_error']}")
        origins = {LEGACY_DATASET: _legacy_lot(raw, importer),
                   NORMALIZED_DATASET: _pg_lot(imported["lot"])}
        uid = f"mkt_{record['source_lot_id']}"
        if uid in seen:
            raise ValueError(f"Ambiguous ontology lot_uid: {uid}")
        seen.add(uid)
        for dataset, original in origins.items():
            if (set(original) != set(importer.LOT_COLUMNS) or original["lot_uid"] != uid
                    or original["source_dataset"] != dataset or original["currency"] is not None
                    or original["status"] != "sold" or not _money_equal(original["price"], record["price_native"])):
                raise ValueError(f"{record_id}: original import contract conflict")
        candidates.append(dict(
            lot_uid=uid, record_id=record_id, currency=projected["currency"], amount_usd=usd,
            price_comparability=comparability, original_imports=origins, official_record=record,
            source_preimage=dict(raw=raw, normalized=normalized, import_metadata=metadata),
            source_conversion={field: projected[field] for field in (
                "price_usd", "fx_rate_date", "fx_rate_source", "fx_rate_native_per_eur", "fx_rate_usd_per_eur")},
        ))
    return candidates


def _quote(value):
    """An explicit escape literal, independent of standard_conforming_strings."""
    if "\x00" in value:
        raise ValueError("PostgreSQL text cannot contain NUL")
    return "E'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def load_existing(candidates, importer, temp_dir):
    if not candidates:
        return []
    ids = ",".join(_quote(uid) for uid in sorted({item["lot_uid"] for item in candidates}))
    query = ("SELECT row_to_json(l)::text AS before_json FROM market.auction_lot AS l "
             f"WHERE l.lot_uid IN ({ids}) ORDER BY l.lot_uid")
    result = []
    for row in importer.psql_csv_rows(query, temp_dir):
        before_json = row["before_json"]
        # Retain the server's exact numeric spelling as well as the complete JSON preimage.
        before = json.loads(before_json, parse_float=str)
        if not isinstance(before, dict) or not isinstance(before.get("lot_uid"), str):
            raise ValueError("Invalid PostgreSQL full-row preimage")
        result.append(dict(before_json=before_json, before=before))
    return result


def plan_candidates(candidates, existing):
    plan = dict(updates=[], already_applied=[], conflicts=[])
    by_uid = {}
    for entry in existing:
        by_uid.setdefault(entry["before"]["lot_uid"], []).append(entry)
    expected_ids = {item["lot_uid"] for item in candidates}
    for uid in by_uid.keys() - expected_ids:
        plan["conflicts"].append(dict(lot_uid=uid, reason="Unrequested PostgreSQL target"))
    for candidate in candidates:
        uid = candidate["lot_uid"]
        rows = by_uid.get(uid, [])
        entry = dict(candidate)
        if len(rows) != 1:
            plan["conflicts"].append(dict(entry, reason=f"Expected one existing target, found {len(rows)}"))
            continue
        entry.update(rows[0])
        before = entry["before"]
        original = candidate["original_imports"].get(before.get("source_dataset"))
        if original is None:
            plan["conflicts"].append(dict(entry, reason="Native fact conflict: source_dataset"))
            continue
        bad = []
        for field, value in original.items():
            if field in DERIVED_FIELDS:
                continue
            if (field not in before or (not _money_equal(value, before[field]) if field in MONEY_FIELDS
                                        else value != before[field])):
                bad.append(field)
        if bad:
            plan["conflicts"].append(dict(entry, reason="Native fact conflict: " + ", ".join(bad)))
            continue
        changed_usd = not _money_equal(original["amount_usd"], candidate["amount_usd"])
        final_real = None if changed_usd else original["amount_usd_real2024"]
        if not {"currency", "amount_usd", "amount_usd_real2024"}.issubset(before):
            reason = "Original derived fields missing"
        elif before["currency"] not in (None, candidate["currency"]):
            reason = "Non-null currency conflict"
        elif before["currency"] is None:
            reason = None if (_money_equal(before["amount_usd"], original["amount_usd"])
                              and _money_equal(before["amount_usd_real2024"], original["amount_usd_real2024"])) \
                else "Unexpected original/intermediate derived amounts"
        else:
            reason = None if (_money_equal(before["amount_usd"], candidate["amount_usd"])
                              and _money_equal(before["amount_usd_real2024"], final_real)) \
                else "Unexpected already-enriched derived amounts"
        if reason:
            plan["conflicts"].append(dict(entry, reason=reason))
            continue
        changes = dict(currency=candidate["currency"])
        if changed_usd:
            changes.update(amount_usd=candidate["amount_usd"], amount_usd_real2024=None)
        entry.update(changes=changes, usd_changed=changed_usd, expected_after=dict(before, **changes))
        plan["already_applied" if before["currency"] is not None else "updates"].append(entry)
    return plan


def _numeric_sql(value):
    return "NULL::numeric" if value is None else _amount(value) + "::numeric"


def transaction_sql(plan):
    """One batch, no inserts/deletes/DDL, and one checked full-row CAS per UPDATE."""
    if plan["conflicts"]:
        raise ValueError("Conflicted currency repair batch cannot be applied")
    statements = ["DECLARE changed integer; checked jsonb;", "BEGIN"]
    for item in [*plan["updates"], *plan["already_applied"]]:
        uid, preimage = _quote(item["lot_uid"]), _quote(item["before_json"]) + "::jsonb"
        predicate = f"target.lot_uid = {uid} AND to_jsonb(target) = {preimage}"
        if item["before"]["currency"] is None:
            changes = item["changes"]
            assignments = ["currency = " + _quote(changes["currency"])]
            expected = ["'currency'", _quote(changes["currency"])]
            for field in ("amount_usd", "amount_usd_real2024"):
                if field in changes:
                    assignments.append(field + " = " + _numeric_sql(changes[field]))
                    expected.extend(("'" + field + "'", _numeric_sql(changes[field])))
            statements.append("UPDATE market.auction_lot AS target SET " + ", ".join(assignments)
                              + " WHERE " + predicate + " AND target.currency IS NULL "
                              "RETURNING to_jsonb(target) INTO checked;")
            final = preimage + " || jsonb_build_object(" + ", ".join(expected) + ")"
        else:
            statements.append("SELECT to_jsonb(target) INTO checked FROM market.auction_lot AS target WHERE "
                              + predicate + " FOR UPDATE;")
            final = preimage
        statements.extend((
            "GET DIAGNOSTICS changed = ROW_COUNT;",
            f"IF changed <> 1 THEN RAISE EXCEPTION 'Currency repair preimage/count conflict: %', {uid}; END IF;",
            f"IF checked IS DISTINCT FROM ({final}) THEN "
            f"RAISE EXCEPTION 'Currency repair final-state conflict: %', {uid}; END IF;",
        ))
    statements.append("END;")
    body = "\n".join(statements)
    delimiter = "$auction_currency_repair$"
    while delimiter in body:
        delimiter = delimiter[:-1] + "_$"
    return "BEGIN;\nSET LOCAL standard_conforming_strings = on;\nDO " + delimiter + "\n" + body + "\n" + delimiter + ";\nCOMMIT;\n"


def apply_plan(importer, plan, before_receipt):
    """Require the persisted exact plan before invoking the installed PG_SH bridge."""
    script = transaction_sql(plan)
    before_receipt = Path(before_receipt)
    saved = json.loads(before_receipt.read_text(encoding="utf-8"))
    if (before_receipt.parent.resolve() != (ROOT / "work/audit").resolve()
            or saved.get("receipt") != str(before_receipt) or saved.get("plan") != plan
            or saved.get("mode") != "apply" or saved.get("phase") != "before_apply"
            or saved.get("applied") is not False):
        raise ValueError("An immutable project before-apply receipt of this exact plan is required")
    if not plan["updates"] and not plan["already_applied"]:
        return dict(updated=0, already_applied=0, transaction_output="No registered targets.")
    command = ["bash", str(importer.PG_SH), "-d", "artrend", "-X", "-v", "ON_ERROR_STOP=1"]
    completed = subprocess.run(command, cwd=importer.ROOT, input=script, text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if completed.returncode:
        raise RuntimeError(f"Guarded currency repair transaction failed ({completed.returncode}): "
                           + completed.stderr.strip())
    return dict(updated=len(plan["updates"]), already_applied=len(plan["already_applied"]),
                transaction_output=completed.stdout.strip(), transaction_stderr=completed.stderr.strip())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--source-db", type=Path, default=AUCTION_DB)
    parser.add_argument("--registry", type=Path, default=auction_enrichments.REGISTRY_PATH)
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args(argv)
    source_db = args.source_db.resolve()
    report = dict(mode="apply" if args.apply else "preview", applied=False,
                  phase="before_apply" if args.apply else "preview", checked_at=iso_now(),
                  source_db=str(source_db), registry=str(args.registry),
                  scope="project verified missing-currency registry only",
                  hash_validation="registry, exact normalized source hash, and original auction_import hash must agree",
                  coverage_note=auction_enrichments.COVERAGE_NOTE)
    receipt = None
    try:
        importer = load_importer()
        con = sqlite3.connect(source_db.as_uri() + "?mode=ro", uri=True)
        try:
            con.execute("BEGIN")
            candidates = build_candidates(con, importer, args.registry)
        finally:
            con.close()
        scratch = ROOT / "work/tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="verified-auction-currency-", dir=scratch) as folder:
            existing = load_existing(candidates, importer, Path(folder))
        plan = plan_candidates(candidates, existing)
        report.update(candidate_count=len(candidates), plan=plan)
        receipt = persist_report(report, args.report)
        if not plan["conflicts"] and args.apply:
            result = apply_plan(importer, plan, receipt)
            report.update(applied=True, phase="applied", applied_at=iso_now(), apply_result=result,
                          before_apply_receipt=str(receipt))
            receipt = persist_report(report, args.report)
        print(json.dumps(dict(mode=report["mode"], applied=report["applied"], candidates=len(candidates),
                              updates=len(plan["updates"]), already_applied=len(plan["already_applied"]),
                              conflicts=len(plan["conflicts"]), report=str(args.report), receipt=str(receipt)),
                         ensure_ascii=False))
        return 1 if plan["conflicts"] else 0
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(json.dumps(dict(error=str(exc), applied=report["applied"],
                              before_apply_receipt=report.get("before_apply_receipt", str(receipt) if receipt else None)),
                         ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
