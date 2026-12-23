"""Preview/apply only the verified project registry to the existing ontology auction table.

Uses the user's installed insert-only importer without editing it or its frozen
incoming snapshot. Immutable receipts and temporary planning files stay in this project.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import importlib.util
import json
import re
import sqlite3
import sys
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from artrend_mag import auction_records
from artrend_mag.config import WORK_ROOT, iso_now
from artrend_mag.market import AUCTION_DB

ROOT = WORK_ROOT
IMPORTER = Path.home() / 'Library/Application Support/Ontological Studio/sandbox/artrend/pg/import_magazine_auctions.py'
REPORT = ROOT / 'work/audit/verified_auction_ontology_import.json'


def _native_decimal(value):
    text = str(value)
    if not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', text):
        return None
    try:
        number = Decimal(text)
        return number if number.is_finite() and number > 0 else None
    except InvalidOperation:
        return None


def fact_conflicts(incoming, existing):
    conflicts = []
    for field in ('house', 'lot_number', 'currency', 'price_basis', 'status', 'sale_date', 'artist_key', 'title'):
        left, right = incoming.get(field), existing.get(field)
        if field in ('artist_key', 'title'):
            left, right = auction_records._ascii_key(left), auction_records._ascii_key(right)
        if left != right:
            conflicts.append(field)
    left, right = _native_decimal(incoming.get('price')), _native_decimal(existing.get('price'))
    if left is None or right is None or left != right:
        conflicts.append('price')
    return conflicts


def load_importer():
    spec = importlib.util.spec_from_file_location('installed_auction_importer', IMPORTER)
    if spec is None or spec.loader is None:
        raise RuntimeError('Installed ontology importer is unavailable')
    importer = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = importer
    spec.loader.exec_module(importer)
    return importer


def _rows(con, sql, params=()):
    cursor = con.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _one(con, sql, params, description):
    rows = _rows(con, sql, params)
    if len(rows) != 1:
        raise ValueError(f'{description}: expected one row, found {len(rows)} (missing or ambiguous target)')
    return rows[0]


def _registry_facts(record):
    return dict(record, status='sold', price=record['price_native'])


def _check_source(record, lot, description):
    fields = fact_conflicts(_registry_facts(record), lot)
    if fields:
        raise ValueError(f'{record["record_id"]}: {description} fact conflict: ' + ', '.join(fields))


def _resolution(record_id, ledger):
    path = []
    seen = set()
    while True:
        if record_id in seen:
            raise ValueError('Cyclic registered duplicate target: ' + ' -> '.join([*path, record_id]))
        if record_id not in ledger:
            raise ValueError(f'Missing or out-of-registry duplicate target: {record_id}')
        seen.add(record_id)
        path.append(record_id)
        row = ledger[record_id]
        for field in ('duplicate_normalized_id', 'duplicate_of_record_id'):
            value = row[field]
            if value is not None and (not isinstance(value, str) or not value or value != value.strip()):
                raise ValueError(f'{record_id}: invalid {field}')
        if row['duplicate_normalized_id'] and row['duplicate_of_record_id']:
            raise ValueError(f'{record_id}: ambiguous registered duplicate targets')
        if not row['duplicate_of_record_id']:
            return record_id, path
        record_id = row['duplicate_of_record_id']


def _physical_candidate(con, importer, record, ledger, imported_at):
    target = tuple(record[field] for field in ('house', 'sale_id', 'lot_number'))
    if ledger['duplicate_normalized_id']:
        source = _one(con, 'SELECT * FROM normalized_lots WHERE normalized_id=?',
                      (ledger['duplicate_normalized_id'],), 'Registered normalized target')
        references = con.execute('SELECT count(*) FROM normalized_lots WHERE source_lot_id=?',
                                 (source['source_lot_id'],)).fetchone()[0]
        if references != 1:
            raise ValueError(f'{record["record_id"]}: ambiguous normalized/raw source reference')
        raw = _one(con, 'SELECT * FROM raw_lots WHERE id=?', (source['source_lot_id'],), 'Registered raw target')
        _check_source(record, dict(source, price=source['price_native']), 'normalized')
        # These aliases are the installed normalized_candidate API's exact input.
        row = dict(source, raw_sale_year=raw['sale_year'], raw_status=raw['status'], raw_price=raw['price'],
                   raw_amount_usd=raw['amount_usd'], raw_amount_usd_real2024=raw['amount_usd_real2024'],
                   raw_est_low=raw['est_low'], raw_est_high=raw['est_high'], lot_url=raw['lot_url'])
        item = importer.normalized_candidate(row, imported_at)
    else:
        source = _one(con, 'SELECT * FROM harvested_lots WHERE house=? AND sale_id=? AND lot_number=?',
                      target, 'Registered harvested target')
        _check_source(record, dict(source, price=source['price_native']), 'harvested')
        item = importer.harvested_candidate(source)
    _check_source(record, item['lot'], 'ontology candidate')
    item['provenance']['source_conversion'] = {
        'price_usd': source.get('price_usd'),
        'fx_rate_date': source.get('fx_rate_date'),
        'fx_rate_source': source.get('fx_rate_source'),
        'price_comparability': source.get('price_comparability'),
        'ontology_amount_usd': item['lot'].get('amount_usd'),
        'ontology_amount_usd_source': 'raw_lots.amount_usd' if item['kind'] == 'normalized_lots'
                                      else 'harvested_lots.price_usd',
    }
    return item


def build_candidates(con, importer, registry_path=None, source_db=AUCTION_DB):
    """SELECT-only, registry-scoped planning input; no PostgreSQL access or source writes."""
    path, records = auction_records._load_registry(registry_path)
    ledger = {}
    for record in records:
        row = _one(con, 'SELECT * FROM auction_record_registry WHERE record_id=?',
                   (record['record_id'],), 'Registered record ' + record['record_id'])
        if any(row[field] != record[field] for field in ('house', 'sale_id', 'lot_number')):
            raise ValueError(f'{record["record_id"]}: registered auction target changed')
        ledger[record['record_id']] = row
    resolutions = {record['record_id']: _resolution(record['record_id'], ledger) for record in records}
    audit = auction_records.audit(con, path)
    if (audit['conflicts'] or audit['registered_count'] != audit['record_count']
            or audit['visible_count'] != audit['record_count']):
        raise ValueError('Resolve local verified-record conflicts or missing records before ontology import: '
                         + json.dumps(audit['conflicts'], ensure_ascii=False))
    by_id = {record['record_id']: record for record in records}
    imported_at = None
    if any(row['duplicate_normalized_id'] for row in ledger.values()):
        imported_at = importer.read_import_metadata(con).get('imported_at')
    physical = {}
    by_uid = {}
    url_counts = {}
    for record in records:
        record_id = record['record_id']
        root_id, resolution_path = resolutions[record_id]
        if ledger[record_id]['duplicate_normalized_id'] or ledger[record_id]['duplicate_of_record_id']:
            extra = con.execute('SELECT count(*) FROM harvested_lots WHERE house=? AND sale_id=? AND lot_number=?',
                                tuple(record[field] for field in ('house', 'sale_id', 'lot_number'))).fetchone()[0]
            if extra:
                raise ValueError(f'{record_id}: ambiguous harvested and registered duplicate targets')
        if root_id not in physical:
            item = _physical_candidate(con, importer, by_id[root_id], ledger[root_id], imported_at)
            uid = item['lot']['lot_uid']
            if uid in by_uid:
                prior = by_uid[uid]
                if (prior['kind'] != item['kind'] or prior['lot'] != item['lot']
                        or prior['provenance']['source_primary_key'] != item['provenance']['source_primary_key']):
                    raise ValueError(f'Ambiguous candidate lot_uid: {uid}')
                item = prior
            else:
                item['provenance']['source_snapshot'] = str(source_db) + '#' + item['kind']
                item['provenance']['official_records'] = []
                item['provenance']['evidence_hash_basis'] = 'sha256(excerpt UTF-8), not full fetched page'
                lot = item['lot']
                count = 0
                if lot.get('lot_url'):
                    if item['kind'] == 'normalized_lots':
                        query = 'SELECT count(*) FROM raw_lots WHERE house=? AND lot_url=?'
                    else:
                        query = 'SELECT count(*) FROM harvested_lots WHERE house=? AND url=?'
                    count = con.execute(query, (lot['house'], lot['lot_url'])).fetchone()[0]
                    url_counts[(item['kind'], lot['house'], lot['lot_url'])] = count
                item['source_url_count'] = count
                by_uid[uid] = item
            physical[root_id] = item
        item = physical[root_id]
        _check_source(record, item['lot'], 'resolved physical event')
        item['provenance']['official_records'].append(dict(copy.deepcopy(record), resolution_path=resolution_path))
    return list(by_uid.values()), url_counts


def validate_plan_facts(candidates, plan, existing_rows):
    """Quarantine aliases whose native facts differ; never rewrite either side."""
    result = copy.deepcopy(plan)
    incoming = {item['lot']['lot_uid']: item['lot'] for item in candidates}
    planned = {item['lot']['lot_uid']: item['lot'] for item in plan['inserts']}
    known = {}
    for row in existing_rows:
        known.setdefault(row['lot_uid'], []).append(row)
    aliases = []
    for alias in result['aliases']:
        uid, target_uid = alias['lot_uid'], alias['matched_lot_uid']
        if alias['matched_by'] == 'source_key_or_unique_url' and target_uid in planned:
            targets = [planned[target_uid]]
        else:
            targets = known.get(target_uid, [])
        reason = None
        if len(targets) != 1:
            reason = 'Existing fact target missing or ambiguous'
        else:
            fields = fact_conflicts(incoming[uid], targets[0])
            if fields:
                reason = 'Existing fact conflict: ' + ', '.join(fields)
        if reason:
            result['quarantine'].append(dict(lot_uid=uid, existing_lot_uid=target_uid, reason=reason))
            for entry in result['provenance']:
                if entry['lot_uid'] == uid:
                    entry.update(resolution='quarantine', reason=reason)
        else:
            aliases.append(alias)
    result['aliases'] = aliases
    return result


def persist_report(report, report_path=REPORT):
    """Keep an exclusive per-write receipt as well as the replaceable latest report."""
    audit_root = ROOT / 'work/audit'
    audit_root.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    receipt = audit_root / f'verified_auction_ontology_import_{stamp}_{uuid4().hex}.json'
    report_path = Path(report_path)
    previous_receipt = None
    if report_path.is_file():
        previous = report_path.read_bytes()
        try:
            previous_report = json.loads(previous)
        except (ValueError, UnicodeDecodeError):
            previous_report = None
        reference = previous_report.get('receipt') if isinstance(previous_report, dict) else None
        if isinstance(reference, str):
            existing_receipt = Path(reference)
            if (existing_receipt.parent == audit_root and existing_receipt.is_file()
                    and existing_receipt.read_bytes() == previous):
                previous_receipt = existing_receipt
        if previous_receipt is None:
            # Preserve an unarchived latest report byte-for-byte before its first replacement.
            previous_receipt = audit_root / f'verified_auction_ontology_import_{stamp}_{uuid4().hex}.json'
            with previous_receipt.open('xb') as output:
                output.write(previous)
    payload = dict(report, receipt=str(receipt), latest_report=str(report_path),
                   superseded_report_receipt=str(previous_receipt) if previous_receipt is not None else None)
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    with receipt.open('x', encoding='utf-8') as output:
        output.write(text)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix=report_path.name + '.',
                                     suffix='.tmp', dir=report_path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(text)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(report_path)
    finally:
        temporary.unlink(missing_ok=True)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--source-db', type=Path, default=AUCTION_DB)
    parser.add_argument('--registry', type=Path, default=auction_records.REGISTRY_PATH)
    parser.add_argument('--report', type=Path, default=REPORT)
    args = parser.parse_args(argv)
    importer = load_importer()
    source_db = args.source_db.resolve()
    con = sqlite3.connect(source_db.as_uri() + '?mode=ro', uri=True)
    try:
        con.execute('BEGIN')  # Pin the source audit and exact-row resolution to one read snapshot.
        candidates, url_counts = build_candidates(con, importer, args.registry, source_db)
    finally:
        con.close()
    scratch = ROOT / 'work/tmp'
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='verified-auction-', dir=scratch) as folder:
        existing = importer.load_existing_index(candidates, Path(folder))
        plan = importer.plan_candidates(candidates, existing, url_counts)
        # The installed planner checks identity only. An alias is not success
        # when the existing monetary facts differ; never overwrite originals.
        known = []
        if plan['aliases']:
            ids = ','.join(importer.quote_sql(uid) for uid in sorted({a['matched_lot_uid'] for a in plan['aliases']}))
            query = ('SELECT lot_uid,house,lot_number,currency,price_basis,status,sale_date::text AS sale_date,'
                     f'artist_key,title,price::text AS price FROM market.auction_lot WHERE lot_uid IN ({ids})')
            known = list(importer.psql_csv_rows(query, Path(folder)))
        plan = validate_plan_facts(candidates, plan, known)
        report = dict(mode='apply' if args.apply else 'preview', applied=False, checked_at=iso_now(),
                      source_db=str(source_db), registry=str(args.registry), scope='project verified registry only',
                      registry_records=sum(len(item['provenance']['official_records']) for item in candidates),
                      candidates=len(candidates), inserts=plan['inserts'], aliases=plan['aliases'],
                      quarantine=plan['quarantine'], provenance=plan['provenance'],
                      coverage_note=auction_records.COVERAGE_NOTE)
        receipt = persist_report(report, args.report)
        if plan['quarantine']:
            raise ValueError('Ontology identity or native-fact conflicts: see project audit report; no rows written')
        if args.apply:
            report['insert_result'] = importer.apply_inserts(plan['inserts'])
            report['applied'] = True
            report['applied_at'] = iso_now()
            receipt = persist_report(report, args.report)
        print(json.dumps(dict(mode=report['mode'], applied=report['applied'],
                              candidates=len(candidates), inserts=len(plan['inserts']),
                              aliases=len(plan['aliases']), quarantine=len(plan['quarantine']),
                              report=str(args.report), receipt=str(receipt)), ensure_ascii=False))


if __name__ == '__main__':
    main()
