import contextlib
import copy
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artrend_mag import auction_harvest as H
from artrend_mag import auction_records as R
from artrend_mag import market_normalize as N
from artrend_mag.auctions import lot
from artrend_mag.config import WORK_ROOT


class AuctionRecordTests(unittest.TestCase):
    def setUp(self):
        temporary_root = WORK_ROOT / "work" / "tmp"
        temporary_root.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(dir=temporary_root)
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.path = self.root / "auction.sqlite"
        self.registry = self.root / "records.json"
        self.con = H.connect_writer(self.path)
        self.addCleanup(self.con.close)
        self.con.execute("CREATE TABLE raw_lots (id INTEGER PRIMARY KEY, price REAL)")
        self.con.execute("INSERT INTO raw_lots VALUES (1,100)")
        N._create_normalized_table(self.con, "INTEGER")
        self.con.execute(
            "INSERT INTO normalized_lots (normalized_id,source_lot_id,source_db_sha256,house,sale_date,lot_number,"
            "artist_key,title,status,price_basis,price_native,currency,price_usd,price_comparability) "
            "VALUES ('legacy-1',1,'source',\"Christie's\",'2026-08-14','1','another artist','Recent work',"
            "'sold','hammer_plus_premium',100,'USD',100,'comparable_within_basis')"
        )
        self.con.commit()

    def record(self, **updates):
        excerpt = "David Hockney, Portrait of an Artist (Pool with Two Figures), sold for USD 90,312,500 including premium."
        record = dict(
            record_id="hockney-pool-2018", house="Christie's", sale_id="15978", lot_number="9C",
            sale_name="Post-War and Contemporary Art Evening Sale", location="New York", sale_date="2018-11-15",
            artist_raw="David Hockney (b. 1937)", artist_key="david hockney",
            title="Portrait of an Artist (Pool with Two Figures)", medium=None, currency="USD", price_native=90312500,
            price_basis="hammer_plus_premium", url="https://www.christies.com/en/lot/lot-6170869",
            verified_at="2026-11-27T09:00:00+09:00",
            evidence=[dict(url="https://press.christies.com/auction-results", checked_at="2026-11-27T08:00:00+09:00",
                           excerpt=excerpt, sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest())],
            record_scope="documented_historical_result", reported_usd=90312500, notes="Documented official result, not exhaustive coverage.",
        )
        record.update(updates)
        return record

    def manifest(self, *records):
        self.registry.write_text(json.dumps(dict(version=1, records=list(records)), ensure_ascii=False), encoding="utf-8")
        return self.registry

    def rates(self, rows=()):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE fx_rates (rate_date TEXT, base TEXT, quote TEXT, rate REAL, source_id TEXT)")
        con.executemany("INSERT INTO fx_rates VALUES (?,'EUR',?,?,'ecb_fx')", rows)
        return H.Fx(con)

    def harvested(self, record, **updates):
        row = lot(house=record["house"], sale_id=record["sale_id"], lot_number=record["lot_number"],
                  sale_name=record["sale_name"], location=record["location"], sale_date=record["sale_date"],
                  artist=record["artist_raw"], title=record["title"], medium=record["medium"], currency=record["currency"],
                  price=record["price_native"], price_basis=record["price_basis"], status="sold", url=record["url"])
        row.update(updates)
        return row

    def normalized(self, record, **updates):
        values = dict(normalized_id="legacy-record", source_lot_id=2, source_db_sha256="source", status="sold",
                      price_comparability="comparable_within_basis")
        for field in ("house", "sale_date", "lot_number", "artist_key", "title", "currency", "price_native", "price_basis"):
            values[field] = record[field]
        values.update(updates)
        self.con.execute("INSERT INTO normalized_lots ({}) VALUES ({})".format(
            ",".join(values), ",".join("?" for _ in values)), tuple(values.values()))
        self.con.commit()

    def test_precutoff_record_visible_native_usd_identity_and_original_pair_unchanged(self):
        record = self.record()
        self.manifest(record)
        raw_before = self.con.execute("SELECT * FROM raw_lots").fetchall()
        normalized_before = self.con.execute("SELECT * FROM normalized_lots").fetchall()
        result = R.apply_records(self.con, None, self.registry)
        self.assertEqual((result["inserted"], result["registered"]), (1, 1))
        self.assertEqual(self.con.execute("SELECT * FROM raw_lots").fetchall(), raw_before)
        self.assertEqual(self.con.execute("SELECT * FROM normalized_lots").fetchall(), normalized_before)
        self.assertEqual(self.con.execute("SELECT count(*) FROM lots_all").fetchone()[0], 2)
        self.assertEqual(self.con.execute(
            "SELECT sale_date,price_native,currency,price_usd,fx_rate_date,price_basis,status,price_comparability "
            "FROM lots_all LEFT JOIN harvested_lots USING (house,sale_date,lot_number,artist_key,title,price_native,"
            "currency,price_usd,price_basis,status,price_comparability) WHERE title=?", (record["title"],)
        ).fetchone(), ("2018-11-15", 90312500, "USD", 90312500, None, "hammer_plus_premium", "sold", "comparable_within_basis"))

    def test_provenance_persisted_and_reapply_is_write_idempotent(self):
        record = self.record()
        self.manifest(record)
        R.apply_records(self.con, None, self.registry)
        snapshot = self.con.execute("SELECT * FROM auction_record_registry").fetchall()
        harvested = self.con.execute("SELECT * FROM harvested_lots").fetchall()
        evidence = self.con.execute("SELECT url,checked_at,excerpt,sha256 FROM auction_record_evidence").fetchone()
        self.assertEqual(evidence, tuple(record["evidence"][0][k] for k in ("url", "checked_at", "excerpt", "sha256")))
        self.assertEqual(self.con.execute("SELECT publishable,store_raw,images,reported_usd FROM auction_record_registry").fetchone(),
                         (0, 0, 0, 90312500))
        changes = self.con.total_changes
        result = R.apply_records(self.con, None, self.registry)
        self.assertEqual((result["inserted"], result["registered"], result["unchanged"]), (0, 0, 1))
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.con.execute("SELECT * FROM auction_record_registry").fetchall(), snapshot)
        self.assertEqual(self.con.execute("SELECT * FROM harvested_lots").fetchall(), harvested)
        audit = R.audit(self.con, self.registry)
        self.assertEqual(audit["conflicts"], [])
        self.assertEqual(audit["visible_count"], 1)
        self.assertTrue(audit["records"][0]["provenance_valid"])
        self.assertIn("does not establish an exhaustive world record", audit["coverage_note"])

    def test_audit_is_read_only_before_schema_preparation(self):
        self.manifest(self.record())
        before = self.con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
        changes = self.con.total_changes
        self.con.execute("PRAGMA query_only=ON")
        result = R.audit(self.con, self.registry)
        self.assertEqual(result["registered_count"], 0)
        self.assertEqual(result["visible_count"], 0)
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall(), before)

    def test_full_identity_dedup_keeps_normalized_row_only(self):
        record = self.record()
        self.normalized(record, title=record["title"].upper(), artist_key="DAVID HOCKNEY")
        self.manifest(record)
        result = R.apply_records(self.con, None, self.registry)
        self.assertEqual((result["inserted"], result["duplicates_normalized"]), (0, 1))
        self.assertEqual(self.con.execute("SELECT count(*) FROM normalized_lots").fetchone()[0], 2)
        self.assertEqual(self.con.execute("SELECT count(*) FROM harvested_lots").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM lots_all").fetchone()[0], 2)
        self.assertEqual(self.con.execute("SELECT duplicate_normalized_id FROM auction_record_registry").fetchone()[0], "legacy-record")
        # A later regular harvest cannot reintroduce the registered duplicate.
        H.store_foreign(self.con, self.rates(), [self.harvested(record)], "later")
        self.assertEqual(self.con.execute("SELECT count(*) FROM harvested_lots").fetchone()[0], 0)

    def test_no_title_only_or_fuzzy_identity_merge(self):
        H.prepare_schema(self.con)
        for field, changed in (("artist_key", "someone else"), ("lot_number", "09C"),
                               ("sale_date", "2018-11-14"), ("house", "Sotheby's London"),
                               ("title", "Portrait of an Artist [Pool with Two Figures]")):
            with self.subTest(field=field):
                self.con.execute("DELETE FROM normalized_lots WHERE normalized_id='legacy-record'")
                record = self.record(record_id="record-" + field, sale_id=field)
                self.normalized(record, **{field: changed})
                self.manifest(record)
                # Each subcase gets an independent explicit registry ledger.
                self.con.execute("DELETE FROM auction_record_evidence")
                self.con.execute("DELETE FROM auction_record_registry")
                self.con.execute("DELETE FROM harvested_lots")
                result = R.apply_records(self.con, None, self.registry)
                self.assertEqual(result["inserted"], 1)
                self.assertEqual(result["duplicates_normalized"], 0)

    def test_duplicate_registry_semantics_do_not_double_count(self):
        first = self.record(record_id="a-first")
        second = self.record(record_id="b-duplicate", sale_id="alternate-official-sale-id")
        self.manifest(second, first)
        result = R.apply_records(self.con, None, self.registry)
        self.assertEqual((result["inserted"], result["registered"]), (1, 2))
        self.assertEqual(self.con.execute("SELECT count(*) FROM harvested_lots").fetchone()[0], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM lots_all").fetchone()[0], 2)
        self.assertEqual(self.con.execute("SELECT duplicate_of_record_id FROM auction_record_registry WHERE record_id='b-duplicate'").fetchone()[0],
                         "a-first")
        self.assertEqual(R.apply_records(self.con, None, self.registry)["unchanged"], 2)

    def test_normalized_price_currency_basis_and_status_conflicts_are_rejected(self):
        record = self.record()
        self.manifest(record)
        for field, changed in (("price_native", 1), ("currency", "GBP"), ("price_basis", "hammer"), ("status", "unsold")):
            with self.subTest(field=field):
                self.con.execute("DELETE FROM normalized_lots WHERE normalized_id='legacy-record'")
                self.normalized(record, **{field: changed})
                before = self.con.execute("SELECT * FROM normalized_lots ORDER BY normalized_id").fetchall()
                with self.assertRaisesRegex(R.RecordConflictError, field):
                    R.apply_records(self.con, None, self.registry)
                self.assertEqual(self.con.execute("SELECT * FROM normalized_lots ORDER BY normalized_id").fetchall(), before)
                self.assertNotIn("auction_record_registry", R._tables(self.con))

    def test_existing_harvested_conflict_is_atomic_and_existing_regular_updates_remain(self):
        H.prepare_schema(self.con)
        record = self.record()
        H.store_foreign(self.con, self.rates(), [self.harvested(record, price=100)], "old")
        self.con.commit()
        self.manifest(record, self.record(record_id="another", sale_id="other", title="Another work"))
        before = self.con.execute("SELECT * FROM harvested_lots").fetchall()
        with self.assertRaisesRegex(R.RecordConflictError, "price_native"):
            R.apply_records(self.con, None, self.registry)
        self.assertEqual(self.con.execute("SELECT * FROM harvested_lots").fetchall(), before)
        self.assertEqual(self.con.execute("SELECT count(*) FROM auction_record_registry").fetchone()[0], 0)
        # Unregistered rows retain the normal collector update contract.
        H.store_foreign(self.con, self.rates(), [self.harvested(record, price=200)], "new")
        self.assertEqual(self.con.execute("SELECT price_native,fetched_at FROM harvested_lots").fetchone(), (200, "new"))

    def test_registered_updates_or_provenance_tampering_are_not_silent(self):
        record = self.record()
        self.manifest(record)
        R.apply_records(self.con, None, self.registry)
        before = self.con.execute("SELECT * FROM harvested_lots").fetchall()
        with self.assertRaisesRegex(R.RecordConflictError, "price_native"):
            H.store_foreign(self.con, self.rates(), [self.harvested(record, price=1)], "bad")
        H.store_foreign(self.con, self.rates(), [self.harvested(record, price_basis="premium")], "same")
        self.assertEqual(self.con.execute("SELECT * FROM harvested_lots").fetchall(), before)
        self.manifest(self.record(price_native=1))
        self.assertTrue(R.audit(self.con, self.registry)["conflicts"])
        with self.assertRaises(R.RecordConflictError):
            R.apply_records(self.con, None, self.registry)
        self.manifest(record)
        self.con.execute("UPDATE auction_record_evidence SET excerpt='tampered'")
        self.assertIn("evidence", R.audit(self.con, self.registry)["records"][0]["conflicts"][0])

    def test_native_currencies_same_day_prior_fx_and_reported_usd_not_analytic(self):
        rows = [("2020-02-10", "USD", 1.1), ("2020-02-10", "GBP", 0.88),
                ("2020-02-10", "HKD", 8.8), ("2020-02-10", "CNY", 7.7),
                ("2020-02-10", "JPY", 110), ("2020-02-10", "KRW", 1320)]
        fx = self.rates(rows)
        records = [self.record(record_id=currency, sale_id=currency, title=currency + " Work", sale_date="2020-02-11",
                               currency=currency, price_native=amount, reported_usd=999999)
                   for currency, amount in (("USD", 100), ("GBP", 880), ("EUR", 100), ("HKD", 880),
                                            ("CNY", 770), ("JPY", 11000), ("KRW", 132000), ("CHF", 500))]
        self.manifest(*records)
        R.apply_records(self.con, fx, self.registry)
        results = {row[0]: row[1:] for row in self.con.execute(
            "SELECT currency,price_native,price_usd,fx_rate_date,price_comparability FROM harvested_lots")}
        self.assertEqual(results["USD"], (100, 100, None, "comparable_within_basis"))
        self.assertEqual(results["GBP"][:1], (880,))
        self.assertAlmostEqual(results["GBP"][1], 1100)
        for currency in ("EUR", "HKD", "CNY", "JPY", "KRW"):
            self.assertAlmostEqual(results[currency][1], 110)
            self.assertEqual(results[currency][2], "2020-02-10")
        self.assertEqual(results["CHF"], (500, None, None, "non_comparable_missing_fx"))
        self.assertEqual(self.con.execute("SELECT count(*) FROM auction_record_registry WHERE reported_usd=999999").fetchone()[0], 8)

    def test_fx_does_not_mix_dates_future_rates_or_stale_rates(self):
        self.assertEqual(self.rates([("2020-02-10", "USD", 1.1), ("2020-02-11", "GBP", .88)]).usd(880, "GBP", "2020-02-11"),
                         (None, None))
        self.assertEqual(self.rates([("2020-02-03", "USD", 1.1), ("2020-02-03", "GBP", .88)]).usd(880, "GBP", "2020-02-11"),
                         (None, None))
        self.assertEqual(self.rates([("2020-02-12", "USD", 1.1), ("2020-02-12", "GBP", .88)]).usd(880, "GBP", "2020-02-11"),
                         (None, None))
        result = self.rates([("2020-02-04", "USD", 1.1), ("2020-02-04", "GBP", .88)]).usd(880, "GBP", "2020-02-11")
        self.assertAlmostEqual(result[0], 1100)
        self.assertEqual(result[1], "2020-02-04")

    def test_invalid_unverified_records_fail_before_any_writes(self):
        original = self.record()
        variants = [dict(price_native=v) for v in (0, -1, None, True, "90312500", float("inf"))]
        variants += [dict(price_basis="premium"), dict(evidence=[]), dict(verified_at="2026-11-27"),
                     dict(url="https://christies.com.evil.test/result"), dict(url="https://evilchristies.com/result"),
                     dict(url="http://www.christies.com/result"), dict(record_scope="world_record")]
        long = copy.deepcopy(original["evidence"])
        long[0]["excerpt"] = "x" * 301
        long[0]["sha256"] = hashlib.sha256(long[0]["excerpt"].encode()).hexdigest()
        wrong_hash = copy.deepcopy(original["evidence"])
        wrong_hash[0]["sha256"] = "0" * 64
        variants += [dict(evidence=long), dict(evidence=wrong_hash)]
        for updates in variants:
            with self.subTest(updates=updates):
                self.manifest(self.record(**updates))
                changes = self.con.total_changes
                with self.assertRaises(ValueError):
                    R.apply_records(self.con, None, self.registry)
                self.assertEqual(self.con.total_changes, changes)
                self.assertNotIn("auction_record_registry", R._tables(self.con))

    def test_schema_refresh_changes_only_when_needed_and_rolls_back(self):
        H.prepare_schema(self.con)
        self.con.execute("DROP VIEW lots_all")
        self.con.execute("CREATE VIEW lots_all AS SELECT house FROM normalized_lots")
        self.con.commit()
        self.con.execute("BEGIN")
        self.assertTrue(H.prepare_schema(self.con))
        self.assertIn("auction_record_registry", self.con.execute("SELECT sql FROM sqlite_master WHERE name='lots_all'").fetchone()[0])
        self.con.rollback()
        self.assertEqual([c[1] for c in self.con.execute("PRAGMA table_info(lots_all)")], ["house"])
        self.assertTrue(H.prepare_schema(self.con))
        version = self.con.execute("PRAGMA schema_version").fetchone()[0]
        statements = []
        self.con.set_trace_callback(statements.append)
        self.assertFalse(H.prepare_schema(self.con))
        self.con.set_trace_callback(None)
        self.assertEqual(self.con.execute("PRAGMA schema_version").fetchone()[0], version)
        self.assertFalse(any("DROP VIEW" in s for s in statements))

    def test_cli_audit_defaults_read_only_and_apply_is_explicit(self):
        self.manifest(self.record())
        output = io.StringIO()
        arguments = ["--db", str(self.path), "--registry", str(self.registry), "--fx-db", str(self.root / "missing-fx.sqlite")]
        with contextlib.redirect_stdout(output):
            self.assertEqual(R.main(arguments), 0)
        self.assertEqual(json.loads(output.getvalue())["registered_count"], 0)
        self.assertNotIn("auction_record_registry", R._tables(self.con))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(R.main(arguments + ["--apply"]), 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM harvested_lots").fetchone()[0], 1)

    def test_daily_run_applies_registry_without_collecting_in_test(self):
        self.manifest(self.record())
        rates_path = self.root / "fx.sqlite"
        rates = sqlite3.connect(rates_path)
        rates.execute("CREATE TABLE fx_rates (rate_date TEXT,base TEXT,quote TEXT,rate REAL,source_id TEXT)")
        rates.close()
        con = H.connect_writer(self.path)
        with patch.object(H, "DB_PATH", rates_path), patch.object(H, "connect_writer", return_value=con), \
                patch.object(H, "_collectors", return_value={}), patch.object(R, "REGISTRY_PATH", self.registry):
            result = H.run()
        self.assertEqual(result["auction_records"]["inserted"], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM lots_all").fetchone()[0], 2)

    def test_normalizer_preserves_historical_rows_ledger_evidence_and_view(self):
        source_path = self.root / "source.sqlite"
        output_path = self.root / "normalized.sqlite"
        source = sqlite3.connect(source_path)
        source.execute("CREATE TABLE lots (id INTEGER PRIMARY KEY,house TEXT,price_basis TEXT,sale_date TEXT,"
                       "currency TEXT,status TEXT,price REAL,artist_key TEXT,title TEXT,lot_number TEXT)")
        source.execute("INSERT INTO lots VALUES (1,\"Christie's\",'hammer_plus_premium','2026-08-14','USD','sold',"
                       "100,'other artist','Modern work','1')")
        source.commit()
        source.close()
        manifest_path = self.root / "normalize-manifest.json"
        N.normalize_auction_database(source_path, output_path, manifest_path)
        record = self.record()
        self.manifest(record)
        writer = H.connect_writer(output_path)
        try:
            R.apply_records(writer, None, self.registry)
            old_harvested = writer.execute("SELECT * FROM harvested_lots").fetchall()
            old_ledger = writer.execute("SELECT * FROM auction_record_registry").fetchall()
            old_evidence = writer.execute("SELECT * FROM auction_record_evidence").fetchall()
            reader = sqlite3.connect(output_path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT count(*) FROM lots_all").fetchone()[0], 2)
                N.normalize_auction_database(source_path, output_path, manifest_path)
                self.assertEqual(reader.execute("SELECT count(*) FROM lots_all").fetchone()[0], 2)
            finally:
                reader.close()
            self.assertEqual(writer.execute("SELECT * FROM harvested_lots").fetchall(), old_harvested)
            self.assertEqual(writer.execute("SELECT * FROM auction_record_registry").fetchall(), old_ledger)
            self.assertEqual(writer.execute("SELECT * FROM auction_record_evidence").fetchall(), old_evidence)
            self.assertEqual(writer.execute("SELECT count(*) FROM raw_lots").fetchone()[0], 1)
            self.assertEqual(writer.execute("SELECT count(*) FROM normalized_lots").fetchone()[0], 1)
            self.assertEqual(writer.execute("SELECT count(*) FROM lots_all").fetchone()[0], 2)
            self.assertEqual(R.audit(writer, self.registry)["conflicts"], [])
        finally:
            writer.close()


if __name__ == "__main__":
    unittest.main()
