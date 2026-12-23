import contextlib
import copy
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from artrend_mag import auction_harvest, auction_records, market_normalize
from artrend_mag import auction_ontology_import as bridge


class OntologyAliasFactsTest(unittest.TestCase):
    def setUp(self):
        self.lot = dict(price='90312500', currency='USD', price_basis='hammer_plus_premium',
                        status='sold', sale_date='2018-11-15', artist_key='david hockney',
                        title='Portrait of an Artist (Pool with Two Figures)')

    def test_equivalent_decimal_representation_is_not_a_conflict(self):
        self.assertEqual(bridge.fact_conflicts(self.lot, dict(self.lot, price='90312500.000')), [])

    def test_existing_financial_conflicts_are_reported_not_rewritten(self):
        for field, value in (('price', '80000000'), ('currency', 'GBP'), ('price_basis', 'hammer'),
                             ('status', 'unsold'), ('price', None)):
            with self.subTest(field=field, value=value):
                original = dict(self.lot, **{field: value})
                before = original.copy()
                self.assertIn(field, bridge.fact_conflicts(self.lot, original))
                self.assertEqual(original, before)

    def test_identity_key_does_not_hide_other_fact_conflicts(self):
        for field in ('title', 'artist_key', 'sale_date'):
            with self.subTest(field=field):
                self.assertIn(field, bridge.fact_conflicts(self.lot, dict(self.lot, **{field: 'different'})))

    def test_nonfinite_malformed_and_nonpositive_native_prices_are_conflicts(self):
        for value in ('NaN', 'sNaN', 'Infinity', '-Infinity', float('inf'), float('nan'),
                      '90,312,500', '90_312_500', 'not money', '', ' 90312500', None, True, 0, -1):
            with self.subTest(value=value):
                self.assertIn('price', bridge.fact_conflicts(self.lot, dict(self.lot, price=value)))
                self.assertIn('price', bridge.fact_conflicts(dict(self.lot, price=value), self.lot))
        self.assertIn('price', bridge.fact_conflicts(dict(self.lot, price='Infinity'),
                                                   dict(self.lot, price='Infinity')))

    def test_registry_ascii_identity_rules_do_not_require_rewriting_originals(self):
        existing = dict(self.lot, title='  PORTRAIT OF AN ARTIST (POOL WITH TWO FIGURES) ',
                        artist_key='DAVID HOCKNEY')
        before = existing.copy()
        self.assertEqual(bridge.fact_conflicts(self.lot, existing), [])
        self.assertEqual(existing, before)


class VerifiedCandidateTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.db = self.root / 'source.sqlite'
        self.registry = self.root / 'registry.json'
        self.con = sqlite3.connect(self.db)
        self.addCleanup(self.con.close)
        self.con.execute('CREATE TABLE raw_lots (id INTEGER PRIMARY KEY, house TEXT, sale_year INTEGER, status TEXT, '
                         'price NUMERIC, amount_usd REAL, amount_usd_real2024 REAL, est_low REAL, est_high REAL, '
                         'lot_url TEXT)')
        market_normalize._create_normalized_table(self.con, 'INTEGER')
        auction_harvest.prepare_schema(self.con)
        # Only these installed API boundaries are replaced; no installed path or PostgreSQL is needed.
        self.importer = SimpleNamespace(
            normalized_candidate=Mock(side_effect=self.normalized_candidate),
            harvested_candidate=Mock(side_effect=self.harvested_candidate),
            read_import_metadata=Mock(return_value={'imported_at': '2026-11-26T00:00:00+00:00'}),
        )

    def record(self, **updates):
        excerpt = 'Official result: Verified work sold for USD 100 including premium.'
        record = dict(
            record_id='record-a', house="Christie's", sale_id='sale-1', lot_number='9C',
            sale_name='Evening Sale', location='New York', sale_date='2018-11-15',
            artist_raw='Verified Artist', artist_key='verified artist', title='Verified work', medium=None,
            currency='USD', price_native=100, price_basis='hammer_plus_premium',
            url='https://www.christies.com/en/lot/lot-6170869', verified_at='2026-11-27T09:00:00+09:00',
            evidence=[dict(url='https://press.christies.com/auction-results',
                           checked_at='2026-11-27T08:00:00+09:00', excerpt=excerpt,
                           sha256=hashlib.sha256(excerpt.encode('utf-8')).hexdigest())],
            record_scope='documented_historical_result', reported_usd=100,
            notes='Offline fixture; not a collection or publication.',
        )
        record.update(updates)
        return record

    def manifest(self, *records):
        self.registry.write_text(json.dumps(dict(version=1, records=list(records)), ensure_ascii=False),
                                 encoding='utf-8')

    def register(self, *records):
        self.manifest(*records)
        auction_records.apply_records(self.con, None, self.registry)
        self.con.commit()

    def normalized(self, record, source_id=1, normalized_id='normalized-1', raw_updates=None, **updates):
        usd = record['price_native'] if record['currency'] == 'USD' else None
        raw = dict(id=source_id, house=record['house'], sale_year=2018, status='sold', price=record['price_native'],
                   amount_usd=usd, amount_usd_real2024=None, est_low=None, est_high=None, lot_url=record['url'])
        raw.update(raw_updates or {})
        self.con.execute('INSERT INTO raw_lots ({}) VALUES ({})'.format(
            ','.join(raw), ','.join('?' for _ in raw)), tuple(raw.values()))
        values = {field: record[field] for field in ('house', 'artist_raw', 'artist_key', 'sale_name', 'location',
                                                     'title', 'lot_number', 'sale_date', 'currency', 'price_basis',
                                                     'price_native')}
        values.update(normalized_id=normalized_id, source_lot_id=source_id, source_db_sha256='source-sha256',
                      status='sold', price_usd=usd,
                      price_comparability='comparable_within_basis' if usd is not None else 'non_comparable_missing_fx')
        values.update(updates)
        self.con.execute('INSERT INTO normalized_lots ({}) VALUES ({})'.format(
            ','.join(values), ','.join('?' for _ in values)), tuple(values.values()))
        self.con.commit()

    @staticmethod
    def normalized_candidate(row, imported_at):
        lot = {field: row[field] for field in ('house', 'sale_name', 'sale_date', 'location', 'lot_number',
                                             'artist_raw', 'artist_key', 'title', 'currency', 'price_basis')}
        lot.update(lot_uid=f'mkt_{row["source_lot_id"]}', sale_id=None, status=row['raw_status'] or row['status'],
                   price=str(row['raw_price']) if row['raw_price'] is not None else None,
                   amount_usd=str(row['raw_amount_usd']) if row['raw_amount_usd'] is not None else None,
                   lot_url=row['lot_url'])
        return dict(lot=lot, kind='normalized_lots', date_error=None, source_url_count=0,
                    provenance=dict(source_primary_key={field: row[field] for field in ('normalized_id', 'source_lot_id')},
                                    source_db_sha256=row['source_db_sha256'], source_imported_at=imported_at))

    @staticmethod
    def harvested_candidate(row):
        lot = {field: row[field] for field in ('house', 'sale_id', 'sale_name', 'sale_date', 'location', 'lot_number',
                                             'artist_raw', 'artist_key', 'title', 'currency', 'price_basis', 'status')}
        lot.update(lot_uid=f'harvest_{row["house"]}_{row["sale_id"]}_{row["lot_number"]}',
                   price=str(row['price_native']) if row['price_native'] is not None else None,
                   amount_usd=str(row['price_usd']) if row['price_usd'] is not None else None, lot_url=row['url'])
        return dict(lot=lot, kind='harvested_lots', date_error=None, source_url_count=0,
                    provenance=dict(source_primary_key={field: row[field] for field in ('house', 'sale_id', 'lot_number')}))

    def build(self):
        return bridge.build_candidates(self.con, self.importer, self.registry, self.db)

    def snapshot(self):
        return {table: self.con.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                for table in ('raw_lots', 'normalized_lots', 'harvested_lots', 'auction_record_registry',
                              'auction_record_evidence')}

    def test_normalized_ledger_only_uses_exact_raw_row_and_installed_api(self):
        record = self.record()
        self.normalized(record, source_id=42, normalized_id='exact-normalized', title='VERIFIED WORK')
        self.register(record)
        before = self.snapshot()
        manifest_before = self.registry.read_bytes()
        changes = self.con.total_changes
        self.con.execute('PRAGMA query_only=ON')
        candidates, urls = self.build()
        self.assertEqual(len(candidates), 1)
        item = candidates[0]
        self.assertEqual((item['kind'], item['lot']['lot_uid'], item['lot']['price']),
                         ('normalized_lots', 'mkt_42', '100'))
        self.assertEqual(item['lot']['title'], 'VERIFIED WORK')
        self.assertIsNone(item['lot']['sale_id'])  # The native API does not invent a normalized sale ID.
        self.assertEqual(item['provenance']['source_primary_key'],
                         {'normalized_id': 'exact-normalized', 'source_lot_id': 42})
        self.assertEqual(item['provenance']['source_snapshot'], str(self.db) + '#normalized_lots')
        self.assertEqual(urls, {('normalized_lots', record['house'], record['url']): 1})
        row, imported_at = self.importer.normalized_candidate.call_args.args
        self.assertEqual((row['normalized_id'], row['source_lot_id'], row['raw_price'], row['raw_sale_year']),
                         ('exact-normalized', 42, 100, 2018))
        self.assertEqual(imported_at, '2026-11-26T00:00:00+00:00')
        self.importer.harvested_candidate.assert_not_called()
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.registry.read_bytes(), manifest_before)
        item['provenance']['official_records'][0]['evidence'][0]['excerpt'] = 'candidate copy only'
        self.assertEqual(self.registry.read_bytes(), manifest_before)

    def test_registered_normalized_id_wins_over_audits_first_semantic_match(self):
        record = self.record()
        self.normalized(record, source_id=1, normalized_id='a-first-match')
        self.normalized(record, source_id=42, normalized_id='z-registered-match')
        self.register(record)
        self.con.execute("UPDATE auction_record_registry SET duplicate_normalized_id='z-registered-match'")
        self.assertEqual(auction_records.audit(self.con, self.registry)['records'][0]['duplicate_normalized_id'],
                         'a-first-match')
        candidates, urls = self.build()
        self.assertEqual([item['lot']['lot_uid'] for item in candidates], ['mkt_42'])
        self.assertEqual(candidates[0]['provenance']['source_primary_key']['normalized_id'], 'z-registered-match')
        self.assertEqual(urls, {('normalized_lots', record['house'], record['url']): 2})

    def test_harvested_record_keeps_native_price_and_evidence(self):
        record = self.record()
        self.register(record)
        before = self.snapshot()
        candidates, urls = self.build()
        self.assertEqual(len(candidates), 1)
        item = candidates[0]
        self.assertEqual((item['kind'], item['lot']['price'], item['lot']['amount_usd']),
                         ('harvested_lots', '100.0', '100.0'))
        evidence = item['provenance']['official_records'][0]
        self.assertEqual(evidence['evidence'], record['evidence'])
        self.assertEqual(evidence['resolution_path'], [record['record_id']])
        self.assertEqual(urls, {('harvested_lots', record['house'], record['url']): 1})
        self.importer.normalized_candidate.assert_not_called()
        self.importer.harvested_candidate.assert_called_once()
        self.assertEqual(self.snapshot(), before)

    def test_duplicate_record_chain_deduplicates_uid_and_keeps_every_evidence(self):
        first = self.record()
        second = self.record(record_id='record-b', sale_id='alternate-sale', notes='Second official record')
        third = self.record(record_id='record-c', sale_id='third-sale', notes='Third official record')
        self.register(first, second, third)
        self.con.execute('UPDATE auction_record_registry SET duplicate_of_record_id=? WHERE record_id=?',
                         (second['record_id'], third['record_id']))
        before = self.snapshot()
        candidates, _ = self.build()
        self.assertEqual(len(candidates), 1)
        evidence = candidates[0]['provenance']['official_records']
        self.assertEqual([row['record_id'] for row in evidence], ['record-a', 'record-b', 'record-c'])
        self.assertEqual([row['notes'] for row in evidence], [first['notes'], second['notes'], third['notes']])
        self.assertEqual([row['evidence'] for row in evidence], [first['evidence'], second['evidence'], third['evidence']])
        self.assertEqual(evidence[2]['resolution_path'], ['record-c', 'record-b', 'record-a'])
        self.importer.harvested_candidate.assert_called_once()
        self.assertEqual(self.snapshot(), before)

    def test_duplicate_record_can_resolve_to_registered_normalized_event(self):
        first = self.record()
        second = self.record(record_id='record-b', sale_id='alternate-sale')
        self.register(first, second)
        self.normalized(first)
        self.con.execute('DELETE FROM harvested_lots')
        self.con.execute('UPDATE auction_record_registry SET duplicate_normalized_id=? WHERE record_id=?',
                         ('normalized-1', first['record_id']))
        candidates, _ = self.build()
        self.assertEqual([item['lot']['lot_uid'] for item in candidates], ['mkt_1'])
        self.assertEqual([row['record_id'] for row in candidates[0]['provenance']['official_records']],
                         ['record-a', 'record-b'])
        self.importer.normalized_candidate.assert_called_once()
        self.importer.harvested_candidate.assert_not_called()

    def test_missing_duplicate_target_fails_without_building_candidate(self):
        record = self.record()
        self.register(record)
        self.con.execute("UPDATE auction_record_registry SET duplicate_of_record_id='not-registered'")
        with self.assertRaisesRegex(ValueError, 'Missing or out-of-registry duplicate target'):
            self.build()
        self.importer.normalized_candidate.assert_not_called()
        self.importer.harvested_candidate.assert_not_called()

    def test_cyclic_and_self_duplicate_targets_fail(self):
        first = self.record()
        second = self.record(record_id='record-b', sale_id='alternate-sale')
        self.register(first, second)
        self.con.execute('UPDATE auction_record_registry SET duplicate_of_record_id=? WHERE record_id=?',
                         (second['record_id'], first['record_id']))
        with self.assertRaisesRegex(ValueError, 'Cyclic'):
            self.build()
        self.con.execute('UPDATE auction_record_registry SET duplicate_of_record_id=record_id')
        with self.assertRaisesRegex(ValueError, 'Cyclic'):
            self.build()
        self.importer.harvested_candidate.assert_not_called()

    def test_multiple_registered_target_types_fail_as_ambiguous(self):
        record = self.record()
        self.normalized(record)
        self.register(record)
        self.con.execute('UPDATE auction_record_registry SET duplicate_of_record_id=record_id')
        with self.assertRaisesRegex(ValueError, 'ambiguous registered duplicate targets'):
            self.build()

    def test_duplicate_with_an_extra_harvested_physical_row_fails(self):
        record = self.record()
        self.register(record)
        self.normalized(record)
        self.con.execute("UPDATE auction_record_registry SET duplicate_normalized_id='normalized-1'")
        with self.assertRaisesRegex(ValueError, 'ambiguous harvested'):
            self.build()

    def test_missing_normalized_or_raw_target_fails_instead_of_falling_back(self):
        record = self.record()
        self.normalized(record)
        self.register(record)
        self.con.execute('DELETE FROM raw_lots')
        with self.assertRaisesRegex(ValueError, 'Registered raw target'):
            self.build()
        self.con.execute('DELETE FROM normalized_lots')
        with self.assertRaisesRegex(ValueError, 'registered normalized duplicate missing'):
            self.build()
        self.importer.harvested_candidate.assert_not_called()

    def test_ambiguous_raw_target_fails(self):
        record = self.record()
        self.normalized(record)
        self.register(record)
        self.con.execute('ALTER TABLE raw_lots RENAME TO original_raw_lots')
        self.con.execute('CREATE TABLE raw_lots AS SELECT * FROM original_raw_lots')
        self.con.execute('INSERT INTO raw_lots SELECT * FROM original_raw_lots')
        with self.assertRaisesRegex(ValueError, 'ambiguous target'):
            self.build()

    def test_unrelated_rows_are_never_candidates_and_shared_urls_stay_nonunique(self):
        record = self.record()
        self.normalized(record)
        self.register(record)
        unrelated = self.record(record_id='unlisted', sale_id='unrelated-sale', lot_number='2', title='Other work')
        self.normalized(unrelated, source_id=2, normalized_id='unrelated-normalized')
        self.con.execute(
            'INSERT INTO harvested_lots (house,sale_id,lot_number,title,status,price_comparability,fetched_at,url) '
            'VALUES (?,?,?,?,?,?,?,?)',
            (record['house'], 'unrelated-sale', '3', 'Another work', 'sold', 'non_comparable_missing_fx',
             '2026-11-27T00:00:00+00:00', record['url']))
        candidates, urls = self.build()
        self.assertEqual([item['lot']['lot_uid'] for item in candidates], ['mkt_1'])
        self.assertEqual(urls, {('normalized_lots', record['house'], record['url']): 2})
        self.assertEqual(candidates[0]['source_url_count'], 2)
        self.importer.normalized_candidate.assert_called_once()
        self.importer.harvested_candidate.assert_not_called()

    def test_unregistered_manifest_and_unlisted_ledger_records_fail(self):
        first = self.record()
        self.manifest(first)
        with self.assertRaisesRegex(ValueError, 'Registered record'):
            self.build()
        second = self.record(record_id='record-b', sale_id='other', lot_number='2', title='Other work')
        self.register(first, second)
        self.manifest(first)
        with self.assertRaisesRegex(ValueError, 'unlisted_registered_record'):
            self.build()
        self.importer.harvested_candidate.assert_not_called()

    def test_native_normalized_price_currency_and_basis_conflicts_fail(self):
        record = self.record()
        self.normalized(record)
        self.register(record)
        for field, value in (('price_native', 99), ('currency', 'GBP'), ('price_basis', 'hammer')):
            with self.subTest(field=field):
                self.con.execute(f'UPDATE normalized_lots SET {field}=?', (value,))
                before = self.snapshot()
                with self.assertRaisesRegex(ValueError, field):
                    self.build()
                self.assertEqual(self.snapshot(), before)
                self.con.execute(f'UPDATE normalized_lots SET {field}=?', (record[field],))
        self.importer.normalized_candidate.assert_not_called()

    def test_raw_native_price_conflicts_and_nonfinite_values_fail_after_normalized_audit(self):
        record = self.record()
        self.normalized(record)
        self.register(record)
        for value in (99, 'Infinity', '-Infinity', 'NaN', 'sNaN', '1_00', 'not money', None):
            with self.subTest(value=value):
                self.con.execute('UPDATE raw_lots SET price=?', (value,))
                before = self.snapshot()
                with self.assertRaisesRegex(ValueError, 'ontology candidate fact conflict: price'):
                    self.build()
                self.assertEqual(self.snapshot(), before)
        self.importer.harvested_candidate.assert_not_called()

    def test_native_candidate_facts_are_checked_even_when_source_audit_passes(self):
        record = self.record()
        self.register(record)
        for field, value in (('currency', 'GBP'), ('price_basis', 'hammer'), ('price', '99'),
                             ('house', 'different'), ('lot_number', '99'), ('status', 'unsold')):
            with self.subTest(field=field):
                def mismatched(row):
                    item = self.harvested_candidate(row)
                    item['lot'][field] = value
                    return item
                self.importer.harvested_candidate.side_effect = mismatched
                before = self.snapshot()
                with self.assertRaisesRegex(ValueError, field):
                    self.build()
                self.assertEqual(self.snapshot(), before)

    def test_missing_fx_remains_null_and_reported_usd_stays_evidence_only(self):
        record = self.record(currency='GBP', reported_usd=999)
        self.register(record)
        candidates, _ = self.build()
        item = candidates[0]
        self.assertIsNone(item['lot']['amount_usd'])
        self.assertEqual(item['lot']['price'], '100.0')
        self.assertEqual(item['provenance']['official_records'][0]['reported_usd'], 999)
        conversion = item['provenance']['source_conversion']
        self.assertEqual(conversion['price_comparability'], 'non_comparable_missing_fx')
        self.assertIsNone(conversion['fx_rate_date'])
        self.assertIsNone(conversion['price_usd'])
        self.assertIsNone(conversion['ontology_amount_usd'])

    def test_normalized_missing_fx_does_not_use_reported_usd(self):
        record = self.record(currency='GBP', reported_usd=999)
        self.normalized(record)
        self.register(record)
        candidates, _ = self.build()
        self.assertIsNone(candidates[0]['lot']['amount_usd'])
        self.assertEqual(candidates[0]['provenance']['official_records'][0]['reported_usd'], 999)
        self.assertEqual(candidates[0]['provenance']['source_conversion']['price_comparability'],
                         'non_comparable_missing_fx')


class VerifiedAliasPlanTests(unittest.TestCase):
    def setUp(self):
        self.lot = dict(lot_uid='source', house="Christie's", lot_number='9C', sale_date='2018-11-15',
                        artist_key='verified artist', title='Verified work', status='sold', price='100',
                        currency='USD', price_basis='hammer_plus_premium')
        self.candidates = [dict(lot=self.lot)]
        self.plan = dict(inserts=[], aliases=[dict(lot_uid='source', matched_lot_uid='original', matched_by='lot_uid')],
                         quarantine=[], provenance=[dict(lot_uid='source', resolution='alias',
                                                         matched_lot_uid='original', official_records=[{'record_id': 'a'}])])
        self.existing = dict(self.lot, lot_uid='original', price='100.000')

    def test_price_currency_and_basis_conflicts_quarantine_without_mutating_inputs(self):
        for field, value in (('price', '90'), ('currency', 'GBP'), ('price_basis', 'hammer'), ('status', 'unsold'),
                             ('title', 'Other work'), ('lot_number', '2'), ('house', 'other'), ('price', 'Infinity')):
            with self.subTest(field=field):
                existing = dict(self.existing, **{field: value})
                before = copy.deepcopy((self.candidates, self.plan, existing))
                result = bridge.validate_plan_facts(self.candidates, self.plan, [existing])
                self.assertEqual(result['aliases'], [])
                self.assertIn(field, result['quarantine'][0]['reason'])
                self.assertEqual(result['provenance'][0]['resolution'], 'quarantine')
                self.assertEqual(result['provenance'][0]['official_records'], [{'record_id': 'a'}])
                self.assertEqual((self.candidates, self.plan, existing), before)

    def test_equal_native_facts_keep_alias_and_preserve_decimal_representation(self):
        result = bridge.validate_plan_facts(self.candidates, self.plan, [self.existing])
        self.assertEqual(result['aliases'], self.plan['aliases'])
        self.assertEqual(result['quarantine'], [])
        self.assertEqual(self.existing['price'], '100.000')

    def test_missing_or_ambiguous_existing_fact_rows_quarantine(self):
        for rows in ([], [self.existing, self.existing]):
            with self.subTest(rows=rows):
                result = bridge.validate_plan_facts(self.candidates, self.plan, rows)
                self.assertEqual(result['aliases'], [])
                self.assertIn('missing or ambiguous', result['quarantine'][0]['reason'])

    def test_planned_aliases_validate_against_planned_lot_not_an_absent_postgres_row(self):
        planned = dict(lot=dict(self.lot, lot_uid='planned'))
        self.plan['inserts'] = [planned]
        self.plan['aliases'][0].update(matched_lot_uid='planned', matched_by='source_key_or_unique_url')
        result = bridge.validate_plan_facts(self.candidates, self.plan, [])
        self.assertEqual(result['quarantine'], [])
        self.assertEqual(len(result['aliases']), 1)
        planned['lot']['currency'] = 'GBP'
        result = bridge.validate_plan_facts(self.candidates, self.plan, [])
        self.assertIn('currency', result['quarantine'][0]['reason'])


class VerifiedImportReceiptTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.latest = self.root / 'custom' / 'latest.json'
        self.root_patch = patch.object(bridge, 'ROOT', self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def test_later_preview_and_idempotent_apply_keep_all_prior_applied_receipts(self):
        applied = dict(mode='apply', applied=True, applied_at='2026-11-27T09:00:00+09:00', inserts=[{'lot_uid': 'a'}])
        before = copy.deepcopy(applied)
        first = bridge.persist_report(applied, self.latest)
        first_bytes = first.read_bytes()
        second = bridge.persist_report(dict(mode='preview', applied=False, inserts=[]), self.latest)
        third = bridge.persist_report(dict(mode='apply', applied=True, inserts=[]), self.latest)
        self.assertEqual(applied, before)
        self.assertEqual(len({first, second, third}), 3)
        self.assertEqual(first.read_bytes(), first_bytes)
        self.assertEqual(first.parent, self.root / 'work/audit')
        self.assertRegex(first.name, r'verified_auction_ontology_import_[0-9]{8}T[0-9]{12}Z_[0-9a-f]{32}\.json')
        self.assertTrue(json.loads(first.read_text(encoding='utf-8'))['applied'])
        self.assertFalse(json.loads(second.read_text(encoding='utf-8'))['applied'])
        self.assertEqual(json.loads(self.latest.read_text(encoding='utf-8'))['receipt'], str(third))
        self.assertEqual(len(list((self.root / 'work/audit').glob('*.json'))), 3)
        self.assertEqual(list(self.latest.parent.glob('*.tmp')), [])

    def test_first_replacement_preserves_an_unarchived_latest_report_byte_for_byte(self):
        original = b'{ "mode": "apply", "applied": true, "insert_result": "INSERT 0 2" }\n'
        self.latest.parent.mkdir(parents=True)
        self.latest.write_bytes(original)
        current = bridge.persist_report(dict(mode='preview', applied=False), self.latest)
        report = json.loads(current.read_text(encoding='utf-8'))
        previous = Path(report['superseded_report_receipt'])
        self.assertEqual(previous.read_bytes(), original)
        self.assertEqual(previous.parent, self.root / 'work/audit')
        following = bridge.persist_report(dict(mode='preview', applied=False), self.latest)
        self.assertEqual(previous.read_bytes(), original)
        self.assertEqual(json.loads(following.read_text(encoding='utf-8'))['superseded_report_receipt'], str(current))
        self.assertEqual(len(list((self.root / 'work/audit').glob('*.json'))), 3)

    def test_cli_paths_apply_opt_in_and_retained_receipts_without_database_operations(self):
        source = self.root / 'offline.sqlite'
        sqlite3.connect(source).close()
        registry = self.root / 'records.json'
        candidates = [dict(lot=dict(lot_uid='only-verified'), provenance=dict(official_records=[{'record_id': 'a'}]))]
        importer = SimpleNamespace(load_existing_index=Mock(return_value='index'),
                                   plan_candidates=Mock(side_effect=lambda items, existing, urls:
                                                        dict(inserts=copy.deepcopy(items), aliases=[], quarantine=[],
                                                             provenance=[dict(lot_uid='only-verified')])),
                                   psql_csv_rows=Mock(), apply_inserts=Mock(return_value='INSERT 0 1'))
        argv = ['--source-db', str(source), '--registry', str(registry), '--report', str(self.latest)]
        with patch.object(bridge, 'load_importer', return_value=importer), \
                patch.object(bridge, 'build_candidates', return_value=(candidates, {})) as build, \
                contextlib.redirect_stdout(io.StringIO()):
            bridge.main(argv)
            importer.apply_inserts.assert_not_called()
            importer.psql_csv_rows.assert_not_called()
            self.assertEqual(build.call_args.args[2:], (registry, source))
            bridge.main([*argv, '--apply'])
            importer.apply_inserts.assert_called_once()
            applied = json.loads(self.latest.read_text(encoding='utf-8'))
            receipt = Path(applied['receipt'])
            receipt_bytes = receipt.read_bytes()
            self.assertTrue(applied['applied'])
            bridge.main(argv)
        self.assertEqual(receipt.read_bytes(), receipt_bytes)
        self.assertFalse(json.loads(self.latest.read_text(encoding='utf-8'))['applied'])
        self.assertEqual(len(list((self.root / 'work/audit').glob('*.json'))), 4)

    def test_quarantine_blocks_apply_and_still_persists_a_receipt(self):
        source = self.root / 'offline.sqlite'
        sqlite3.connect(source).close()
        importer = SimpleNamespace(load_existing_index=Mock(return_value='index'),
                                   plan_candidates=Mock(return_value=dict(inserts=[], aliases=[],
                                                                          quarantine=[{'reason': 'conflict'}], provenance=[])),
                                   apply_inserts=Mock())
        with patch.object(bridge, 'load_importer', return_value=importer), \
                patch.object(bridge, 'build_candidates', return_value=([], {})):
            with self.assertRaisesRegex(ValueError, 'no rows written'):
                bridge.main(['--source-db', str(source), '--report', str(self.latest), '--apply'])
        importer.apply_inserts.assert_not_called()
        report = json.loads(self.latest.read_text(encoding='utf-8'))
        self.assertFalse(report['applied'])
        self.assertTrue(Path(report['receipt']).is_file())
