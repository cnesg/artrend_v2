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

from artrend_mag import auction_enrichments as E
from artrend_mag import auction_harvest as H
from artrend_mag import market as M
from artrend_mag import market_normalize as N


class AuctionEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.source = self.root / "art_market.db"
        self.path = self.root / "auction.sqlite"
        self.quality = self.root / "quality.json"
        self.registry = self.root / "enrichments.json"
        source = sqlite3.connect(self.source)
        source.execute(
            "CREATE TABLE lots (id INTEGER PRIMARY KEY,house TEXT,sale_date TEXT,lot_number TEXT,artist_raw TEXT,"
            "artist_key TEXT,title TEXT,currency TEXT,status TEXT,price_basis TEXT,price REAL,lot_url TEXT)"
        )
        source.executemany("INSERT INTO lots VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
            (1, "Phillips", "2020-02-11", "1", "Artist", "artist", "Work", " ", "SOLD", "hammer", 880,
             "https://www.phillips.com/detail/artist/NY010120/1"),
            (2, "Phillips", "2020-02-11", "2", "Artist", "artist", "Another work", None, "SOLD",
             "hammer_plus_premium", 900, "https://www.phillips.com/detail/artist/NY010120/2"),
            (3, "Phillips", "2020-02-11", "3", "Artist", "artist", "Known currency", "USD", "SOLD",
             "hammer", 100, "https://www.phillips.com/detail/artist/NY010120/3"),
        ])
        source.commit()
        source.close()
        N.normalize_auction_database(self.source, self.path, self.quality)
        self.con = H.connect_writer(self.path)
        self.addCleanup(self.con.close)

    def record(self, source_id=1, currency="USD", **updates):
        row = E._row(self.con, "SELECT * FROM normalized_lots WHERE source_lot_id=?", (source_id,))
        excerpt = "공식 낙찰 결과: Artist, Work, sold for " + currency + " " + str(row["price_native"]) + "."
        record = {field: row[field] for field in E._FACTS}
        record.update(
            record_id="phillips-currency-" + str(source_id), currency_before=None, currency_after=currency,
            url="https://www.phillips.com/detail/artist/NY010120/" + str(source_id),
            verified_at="2026-11-27T09:00:00+09:00",
            evidence=[dict(url="https://www.phillips.com/auctions/past/2020", checked_at="2026-11-27T08:00:00+09:00",
                           excerpt=excerpt, sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest())],
            notes="Verified missing currency only; not an exhaustive world record.",
        )
        record.update(updates)
        return record

    def manifest(self, *records):
        self.registry.write_text(json.dumps(dict(version=1, records=list(records)), ensure_ascii=False), encoding="utf-8")
        return self.registry

    def rates(self, rows=()):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE fx_rates (rate_date TEXT,base TEXT,quote TEXT,rate REAL,source_id TEXT)")
        con.executemany("INSERT INTO fx_rates VALUES (?,'EUR',?,?,?)",
                        [(*row, "ecb_fx") if len(row) == 3 else row for row in rows])
        return H.Fx(con)

    def original_pair(self):
        return (self.con.execute("SELECT * FROM raw_lots ORDER BY id").fetchall(),
                self.con.execute("SELECT * FROM normalized_lots ORDER BY source_lot_id").fetchall())

    def provenance(self):
        return (self.con.execute("SELECT * FROM auction_enrichment_registry ORDER BY record_id").fetchall(),
                self.con.execute("SELECT * FROM auction_enrichment_evidence ORDER BY record_id,evidence_index").fetchall())

    def projected(self, number="1"):
        return self.con.execute("SELECT price_native,currency,price_usd,price_comparability FROM lots_all WHERE lot_number=?",
                                (number,)).fetchone()

    def test_usd_identity_keeps_original_rows_diagnostics_and_lot_counts(self):
        record = self.record()
        self.manifest(record)
        pair = self.original_pair()
        before_count = self.con.execute("SELECT count(*) FROM lots_all").fetchone()[0]
        result = E.apply_records(self.con, None, self.registry)
        self.assertEqual((result["inserted"], result["registered"], result["enriched"]), (0, 1, 1))
        self.assertEqual(self.original_pair(), pair)
        self.assertEqual(self.con.execute("SELECT count(*) FROM lots_all").fetchone()[0], before_count)
        self.assertEqual(self.con.execute("SELECT count(*) FROM harvested_lots").fetchone()[0], 0)
        self.assertEqual(self.projected(), (880, "USD", 880, "comparable_within_basis"))
        self.assertEqual(self.con.execute(
            "SELECT currency,currency_reason,price_usd,fx_rate_source FROM normalized_lots WHERE source_lot_id=1"
        ).fetchone(), (None, "missing_currency", None, None))
        self.assertEqual(self.con.execute(
            "SELECT price_usd,fx_rate_date,fx_rate_source,fx_rate_native_per_eur,fx_rate_usd_per_eur "
            "FROM auction_enrichment_fx"
        ).fetchone(), (880, None, "identity:USD", None, None))
        self.assertEqual(self.con.execute("SELECT publishable,store_raw,images FROM auction_enrichment_registry").fetchone(),
                         (0, 0, 0))
        evidence = self.con.execute("SELECT url,checked_at,excerpt,sha256 FROM auction_enrichment_evidence").fetchone()
        self.assertEqual(evidence, tuple(record["evidence"][0][field] for field in ("url", "checked_at", "excerpt", "sha256")))
        state = E.audit(self.con, self.registry)
        self.assertEqual((state["record_count"], state["registered_count"], state["visible_count"]), (1, 1, 1))
        self.assertEqual(state["conflicts"], [])
        self.assertTrue(state["records"][0]["provenance_valid"])

    def test_real_same_day_or_prior_fx_not_reported_or_invented_usd(self):
        self.manifest(self.record(currency="GBP"))
        pair = self.original_pair()
        fx = self.rates([("2020-02-10", "GBP", .88), ("2020-02-10", "USD", 1.1)])
        E.apply_records(self.con, fx, self.registry)
        native, currency, usd, comp = self.projected()
        self.assertEqual((native, currency, comp), (880, "GBP", "comparable_within_basis"))
        self.assertAlmostEqual(usd, 1100)
        self.assertEqual(self.con.execute(
            "SELECT fx_rate_date,fx_rate_source,fx_rate_native_per_eur,fx_rate_usd_per_eur FROM auction_enrichment_fx"
        ).fetchone(), ("2020-02-10", "ecb_fx", .88, 1.1))
        self.assertEqual(self.original_pair(), pair)

    def test_split_future_stale_and_unregistered_rates_stay_noncomparable_then_boundary_rate_fills(self):
        self.manifest(self.record(currency="GBP"))
        bad_rates = [
            [("2020-02-10", "GBP", .88), ("2020-02-11", "USD", 1.1)],
            [("2020-02-12", "GBP", .88), ("2020-02-12", "USD", 1.1)],
            [("2020-02-03", "GBP", .88), ("2020-02-03", "USD", 1.1)],
            [("2020-02-11", "GBP", .88, "unregistered"), ("2020-02-11", "USD", 1.1, "unregistered")],
            [("2020-02-11", "GBP", .88, "ecb_fx"), ("2020-02-11", "USD", 1.1, "unregistered")],
        ]
        for rates in bad_rates:
            with self.subTest(rates=rates):
                E.apply_records(self.con, self.rates(rates), self.registry)
                self.assertEqual(self.projected(), (880, "GBP", None, "non_comparable_missing_fx"))
        provenance = self.provenance()
        pair = self.original_pair()
        result = E.apply_records(self.con, self.rates([("2020-02-04", "GBP", .88), ("2020-02-04", "USD", 1.1)]), self.registry)
        self.assertEqual((result["registered"], result["fx_backfilled"]), (0, 1))
        self.assertAlmostEqual(self.projected()[2], 1100)
        self.assertEqual(self.original_pair(), pair)
        self.assertEqual(self.provenance(), provenance)

    def test_daily_fx_recovery_never_updates_original_or_manifest_provenance(self):
        self.manifest(self.record(currency="EUR"))
        E.apply_records(self.con, None, self.registry)
        pair, provenance = self.original_pair(), self.provenance()
        with patch.object(E, "_load_registry", side_effect=AssertionError("implicit manifest access")):
            count = H.backfill_fx(self.con, self.rates([("2020-02-11", "USD", 1.1)]))
        self.assertEqual(count, 1)
        self.assertAlmostEqual(self.projected()[2], 968)
        self.assertEqual(self.original_pair(), pair)
        self.assertEqual(self.provenance(), provenance)
        self.assertEqual(H.backfill_fx(self.con, self.rates()), 0)

    def test_reapply_and_prepare_schema_are_write_idempotent(self):
        self.manifest(self.record())
        E.apply_records(self.con, None, self.registry)
        pair, provenance = self.original_pair(), self.provenance()
        version = self.con.execute("PRAGMA schema_version").fetchone()[0]
        changes = self.con.total_changes
        result = E.apply_records(self.con, self.rates(), self.registry)
        self.assertEqual((result["registered"], result["unchanged"], result["fx_backfilled"]), (0, 1, 0))
        self.assertFalse(H.prepare_schema(self.con))
        self.assertEqual(self.con.execute("PRAGMA schema_version").fetchone()[0], version)
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.original_pair(), pair)
        self.assertEqual(self.provenance(), provenance)

    def test_invalid_evidence_timestamps_and_currency_codes_rejected_before_writes(self):
        record = self.record()
        variants = []
        for field, value in (("currency_before", "GBP"), ("currency_after", "usd"), ("currency_after", "ZZZ"),
                             ("source_db_sha256", "bad"), ("verified_at", "2026-11-27T09:00:00"),
                             ("source_lot_id", True), ("price_native", float("inf")), ("evidence", [])):
            variant = copy.deepcopy(record)
            variant[field] = value
            variants.append(variant)
        for field, value in (("sha256", "0" * 64), ("excerpt", "가" * 301),
                             ("checked_at", "2026-11-27T08:00:00"), ("checked_at", "2026-11-27T10:00:00+09:00"),
                             ("checked_at", "2019-01-01T00:00:00Z")):
            variant = copy.deepcopy(record)
            variant["evidence"][0][field] = value
            if field == "excerpt":
                variant["evidence"][0]["sha256"] = hashlib.sha256(value.encode("utf-8")).hexdigest()
            variants.append(variant)
        changes, pair = self.con.total_changes, self.original_pair()
        for variant in variants:
            with self.subTest(variant=variant):
                self.manifest(variant)
                with self.assertRaises(ValueError):
                    E.apply_records(self.con, None, self.registry)
                self.assertEqual(self.provenance(), ([], []))
                self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.original_pair(), pair)

    def test_official_hostname_boundaries_apply_to_record_and_evidence_urls(self):
        for url in ("https://phillips.com.evil.test/lot", "https://notphillips.com/lot",
                    "https://phillips.com@evil.test/lot", "https://evil.test@phillips.com/lot",
                    "https://phillips.com:444/lot", "http://phillips.com/lot"):
            for evidence in (False, True):
                with self.subTest(url=url, evidence=evidence):
                    record = self.record()
                    if evidence:
                        record["evidence"][0]["url"] = url
                    else:
                        record["url"] = url
                    self.manifest(record)
                    with self.assertRaises(ValueError):
                        E.apply_records(self.con, None, self.registry)
        self.manifest(self.record(url="https://www.phillips.com:443/lot"))
        self.assertEqual(E.apply_records(self.con, None, self.registry)["registered"], 1)

    def test_wrong_original_ids_hash_and_exact_facts_are_conflicts(self):
        for field, value in (("normalized_id", "other-id"), ("source_lot_id", 2), ("source_lot_id", "1"),
                             ("source_db_sha256", "f" * 64), ("sale_date", "2020-02-10"), ("lot_number", "01"),
                             ("artist_key", "ARTIST"), ("title", "work"), ("price_native", 881),
                             ("price_basis", "hammer_plus_premium")):
            with self.subTest(field=field, value=value):
                pair = self.original_pair()
                self.manifest(self.record(**{field: value}))
                with self.assertRaises(E.RecordConflictError):
                    E.apply_records(self.con, None, self.registry)
                self.assertEqual(self.provenance(), ([], []))
                self.assertEqual(self.original_pair(), pair)

    def test_nonmissing_original_currency_in_either_table_is_never_overwritten(self):
        for table, key, currency in (("normalized_lots", "source_lot_id", "USD"),
                                     ("normalized_lots", "source_lot_id", "GBP"),
                                     ("raw_lots", "id", "USD"), ("raw_lots", "id", "invalid")):
            with self.subTest(table=table, currency=currency):
                self.con.execute("SAVEPOINT currency_fixture")
                self.con.execute("UPDATE " + table + " SET currency=? WHERE " + key + "=1", (currency,))
                pair = self.original_pair()
                self.manifest(self.record())
                with self.assertRaises(E.RecordConflictError):
                    E.apply_records(self.con, None, self.registry)
                self.assertEqual(self.original_pair(), pair)
                self.assertEqual(self.provenance(), ([], []))
                self.con.execute("ROLLBACK TO SAVEPOINT currency_fixture")
                self.con.execute("RELEASE SAVEPOINT currency_fixture")
        self.manifest(self.record(source_id=3))
        with self.assertRaises(E.RecordConflictError):
            E.apply_records(self.con, None, self.registry)

    def test_changed_verified_evidence_and_removed_registered_records_are_conflicts(self):
        record = self.record()
        self.manifest(record)
        E.apply_records(self.con, None, self.registry)
        provenance = self.provenance()
        record["evidence"][0]["excerpt"] = "A different but correctly hashed official excerpt."
        record["evidence"][0]["sha256"] = hashlib.sha256(record["evidence"][0]["excerpt"].encode("utf-8")).hexdigest()
        self.manifest(record)
        with self.assertRaises(E.RecordConflictError):
            E.apply_records(self.con, None, self.registry)
        self.assertEqual(self.provenance(), provenance)
        self.manifest()
        self.assertEqual(E.audit(self.con, self.registry)["conflicts"][0]["kind"], "unlisted_registered_record")
        with self.assertRaises(E.RecordConflictError):
            E.apply_records(self.con, None, self.registry)
        self.assertEqual(self.provenance(), provenance)

    def test_tampered_evidence_or_derived_conversion_is_detected_not_repaired(self):
        self.manifest(self.record())
        E.apply_records(self.con, None, self.registry)
        for sql in ("UPDATE auction_enrichment_evidence SET excerpt='Changed'",
                    "UPDATE auction_enrichment_fx SET price_usd=1",
                    "UPDATE auction_enrichment_registry SET title='Changed'"):
            with self.subTest(sql=sql):
                self.con.execute("SAVEPOINT tamper_fixture")
                self.con.execute(sql)
                self.assertTrue(E.audit(self.con, self.registry)["conflicts"])
                with self.assertRaises(E.RecordConflictError):
                    E.apply_records(self.con, None, self.registry)
                self.con.execute("ROLLBACK TO SAVEPOINT tamper_fixture")
                self.con.execute("RELEASE SAVEPOINT tamper_fixture")

    def test_late_failure_rolls_back_all_ledgers_preserving_outer_transaction(self):
        records = [self.record(currency="GBP"), self.record(source_id=2, currency="GBP")]
        self.manifest(*records)
        pair = self.original_pair()
        self.con.execute("DROP VIEW lots_all")
        self.con.execute("CREATE VIEW lots_all AS SELECT house,artist_key,title,lot_number,sale_date,currency,status,"
                         "price_basis,price_native,price_usd,price_comparability FROM normalized_lots")
        view_before = self.con.execute("SELECT sql FROM sqlite_master WHERE name='lots_all'").fetchone()[0]
        self.con.execute("CREATE TABLE caller_work (value TEXT)")
        self.con.execute("INSERT INTO caller_work VALUES ('keep')")
        convert = E._conversion

        def failing_conversion(record, fx):
            if record["source_lot_id"] == 2:
                raise ValueError("late conversion failure")
            return convert(record, fx)

        fx = self.rates([("2020-02-10", "GBP", .88), ("2020-02-10", "USD", 1.1)])
        with patch.object(E, "_conversion", side_effect=failing_conversion):
            with self.assertRaisesRegex(ValueError, "late conversion"):
                E.apply_records(self.con, fx, self.registry)
        self.assertTrue(self.con.in_transaction)
        self.assertEqual(self.con.execute("SELECT value FROM caller_work").fetchone()[0], "keep")
        self.assertEqual(self.provenance(), ([], []))
        self.assertEqual(self.con.execute("SELECT count(*) FROM auction_enrichment_fx").fetchone()[0], 0)
        self.assertEqual(self.original_pair(), pair)
        self.assertEqual(self.con.execute("SELECT sql FROM sqlite_master WHERE name='lots_all'").fetchone()[0], view_before)
        self.assertEqual(self.projected()[1:3], (None, None))

    def test_source_drift_immediately_disables_projection_and_blocks_reapplication(self):
        self.manifest(self.record())
        E.apply_records(self.con, None, self.registry)
        provenance = self.provenance()
        for field, value in (("normalized_id", "changed-id"), ("source_db_sha256", "a" * 64),
                             ("house", "Bonhams"), ("sale_date", "2020-02-10"), ("lot_number", "changed"),
                             ("artist_key", "different"), ("title", "Changed"), ("price_native", 1),
                             ("price_basis", "hammer_plus_premium"), ("currency", "GBP"), ("status", "unsold")):
            with self.subTest(field=field):
                self.con.execute("SAVEPOINT drift_fixture")
                self.con.execute("UPDATE normalized_lots SET " + field + "=? WHERE source_lot_id=1", (value,))
                projected = self.con.execute("SELECT currency,price_usd,price_comparability FROM lots_all WHERE title!='Another work' "
                                             "AND title!='Known currency'").fetchone()
                self.assertEqual(projected[0], "GBP" if field == "currency" else None)
                self.assertIsNone(projected[1])
                self.assertNotEqual(projected[2], "comparable_within_basis")
                self.assertTrue(E.audit(self.con, self.registry)["conflicts"])
                with self.assertRaises(E.RecordConflictError):
                    E.apply_records(self.con, None, self.registry)
                self.assertEqual(self.provenance(), provenance)
                self.con.execute("ROLLBACK TO SAVEPOINT drift_fixture")
                self.con.execute("RELEASE SAVEPOINT drift_fixture")

    def test_readonly_audit_and_default_cli_never_open_writer(self):
        self.manifest(self.record())
        schema = self.con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
        changes = self.con.total_changes
        self.con.execute("PRAGMA query_only=ON")
        self.assertEqual(E.audit(self.con, self.registry)["registered_count"], 0)
        with patch.object(H, "connect_writer", side_effect=AssertionError("writer opened")), contextlib.redirect_stdout(io.StringIO()):
            status = E.main(["--registry", str(self.registry), "--db", str(self.path)])
        self.assertEqual(status, 0)
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall(), schema)

    def test_cli_apply_is_explicit_and_invalid_registry_cannot_create_database(self):
        self.manifest(self.record())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = E.main(["--registry", str(self.registry), "--db", str(self.path),
                             "--fx-db", str(self.root / "missing-fx.sqlite"), "--apply"])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())["registered"], 1)
        self.assertEqual(self.projected(), (880, "USD", 880, "comparable_within_basis"))
        missing_db = self.root / "must-not-exist.sqlite"
        self.registry.write_text('{"version":2,"records":[]}', encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            status = E.main(["--registry", str(self.registry), "--db", str(missing_db), "--apply"])
        self.assertEqual(status, 2)
        self.assertFalse(missing_db.exists())

    def test_default_manifest_is_never_implicitly_applied_to_temporary_database(self):
        self.manifest(self.record())
        with patch.object(E, "REGISTRY_PATH", self.registry), \
                patch.object(E, "apply_records", side_effect=AssertionError("production manifest applied")):
            self.assertIsNone(E.apply_default_registry(self.con, None))
        self.assertEqual(self.provenance(), ([], []))

    def test_daily_hook_applies_existing_manifest_only_for_configured_auction_database(self):
        self.manifest(self.record())
        fx_path = self.root / "rates.sqlite"
        rates = sqlite3.connect(fx_path)
        rates.execute("CREATE TABLE fx_rates (rate_date TEXT,base TEXT,quote TEXT,rate REAL,source_id TEXT)")
        rates.close()
        with patch.object(H, "DB_PATH", fx_path), patch.object(H, "connect_writer", return_value=self.con), \
                patch.object(H, "apply_records", return_value={}), patch.object(H, "_collectors", return_value={}), \
                patch.object(M, "AUCTION_DB", self.path), patch.object(E, "REGISTRY_PATH", self.registry):
            result = H.run()
        self.assertEqual(result["auction_enrichments"]["registered"], 1)
        with sqlite3.connect(self.path) as check:
            self.assertEqual(check.execute("SELECT currency,price_usd FROM lots_all WHERE lot_number='1'").fetchone(), ("USD", 880))

    def test_normalization_preserves_provenance_without_manifest_and_recovers_later_fx(self):
        self.manifest(self.record(currency="GBP"))
        E.apply_records(self.con, None, self.registry)
        pair, provenance = self.original_pair(), self.provenance()
        self.registry.unlink()
        fx_path = self.root / "rates.sqlite"
        rates = sqlite3.connect(fx_path)
        rates.executescript("CREATE TABLE sources(source_id TEXT,source_kind TEXT);"
                            "INSERT INTO sources VALUES('ecb_fx','reference');"
                            "CREATE TABLE fx_rates(rate_date TEXT,base TEXT,quote TEXT,rate REAL,source_id TEXT);")
        rates.executemany("INSERT INTO fx_rates VALUES ('2020-02-10','EUR',?,?,'ecb_fx')", [("GBP", .88), ("USD", 1.1)])
        rates.commit()
        rates.close()
        with patch.object(E, "_load_registry", side_effect=AssertionError("production manifest read")):
            result = N.normalize_auction_database(self.source, self.path, self.quality, fx_path)
        self.assertEqual(result["auction_enrichments"]["fx_backfilled"], 1)
        self.assertEqual(self.original_pair(), pair)
        self.assertEqual(self.provenance(), provenance)
        self.assertAlmostEqual(self.projected()[2], 1100)
        self.assertEqual(self.con.execute("SELECT count(*) FROM lots_all").fetchone()[0], 3)

    def test_normalization_source_drift_rolls_back_original_pair_and_preserved_ledger(self):
        self.manifest(self.record())
        E.apply_records(self.con, None, self.registry)
        pair, provenance = self.original_pair(), self.provenance()
        quality_before = self.quality.read_bytes()
        source = sqlite3.connect(self.source)
        source.execute("UPDATE lots SET title='Different source work' WHERE id=1")
        source.commit()
        source.close()
        with self.assertRaises(E.RecordConflictError):
            N.normalize_auction_database(self.source, self.path, self.quality)
        self.assertEqual(self.original_pair(), pair)
        self.assertEqual(self.provenance(), provenance)
        self.assertEqual(self.quality.read_bytes(), quality_before)
        self.assertEqual(self.projected(), (880, "USD", 880, "comparable_within_basis"))


if __name__ == "__main__":
    unittest.main()
