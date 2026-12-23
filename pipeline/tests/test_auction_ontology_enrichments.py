import contextlib
import copy
import hashlib
import io
import json
import math
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from artrend_mag import auction_enrichments as E
from artrend_mag import auction_harvest as H
from artrend_mag import auction_ontology_enrichments as O
from artrend_mag import auction_ontology_import as receipts
from artrend_mag import market_normalize as N


LOT_COLUMNS = (
    "lot_uid", "house", "sale_id", "sale_name", "sale_date", "sale_year", "location", "lot_number",
    "artist_raw", "artist_key", "title", "medium", "year_made", "status_raw", "status", "currency",
    "price_basis", "est_low", "est_high", "price", "amount_usd", "amount_usd_real2024", "lot_url", "source_dataset",
)


def server_entry(row):
    text = json.dumps(row, ensure_ascii=False, allow_nan=False)
    return dict(before_json=text, before=json.loads(text, parse_float=str))


def numeric(value):
    if value is None:
        return None
    number = Decimal(str(value))
    return int(number) if number == number.to_integral_value() else float(number)


class FakeBridge:
    """Only installed API boundaries are simulated; no external importer or PostgreSQL is opened."""
    LOT_COLUMNS = LOT_COLUMNS

    def __init__(self, root, latest):
        self.ROOT = root
        self.PG_SH = root / "must-not-run-pg.sh"
        self.latest = latest
        self.rows = []
        self.queries = []
        self.calls = []
        self.update_counts = {}
        self.receipt_bytes = {}

    @staticmethod
    def normalize_status(value):
        return "sold" if str(value).casefold() == "sold" else "unknown"

    @staticmethod
    def text(value):
        return str(value) if value is not None and str(value).strip() else None

    @staticmethod
    def positive_number(value):
        if value is None or value == "":
            return None
        number = float(str(value).replace(",", ""))
        return str(value) if math.isfinite(number) and number > 0 else None

    @staticmethod
    def read_import_metadata(con):
        cursor = con.execute("SELECT * FROM auction_import WHERE singleton=1")
        return dict(zip([column[0] for column in cursor.description], cursor.fetchone()))

    def normalized_candidate(self, row, imported_at):
        lot = {field: self.text(row[field]) for field in (
            "house", "sale_name", "sale_date", "location", "lot_number", "artist_raw", "artist_key", "title",
            "currency", "price_basis",
        )}
        lot.update(lot_uid=f"mkt_{row['source_lot_id']}", sale_id=None, sale_year=row["raw_sale_year"],
                   medium=None, year_made=None, status_raw=self.text(row["raw_status"]) or row["status"],
                   status=self.normalize_status(row["raw_status"]), est_low=self.positive_number(row["raw_est_low"]),
                   est_high=self.positive_number(row["raw_est_high"]), price=self.positive_number(row["raw_price"]),
                   amount_usd=self.positive_number(row["raw_amount_usd"]),
                   amount_usd_real2024=self.positive_number(row["raw_amount_usd_real2024"]),
                   lot_url=self.text(row["lot_url"]), source_dataset=O.NORMALIZED_DATASET)
        return dict(lot=lot, date_error=None)

    def psql_csv_rows(self, query, temp_dir):
        if not query.startswith("SELECT row_to_json(l)::text AS before_json"):
            raise AssertionError("Only an exact-target full-row SELECT is permitted")
        self.queries.append(query)
        return [dict(before_json=server_entry(row)["before_json"]) for row in self.rows]

    def run(self, command, **kwargs):
        """Model all-or-nothing row-count failures, while checking the emitted SQL guards."""
        script = kwargs["input"]
        self.calls.append((command, kwargs))
        if (script.count("\nCOMMIT;\n") != 1 or not script.startswith("BEGIN;\n")
                or kwargs["cwd"] != self.ROOT or command[1] != str(self.PG_SH)):
            raise AssertionError("Repairs must use one installed-bridge transaction")
        latest = json.loads(self.latest.read_text(encoding="utf-8"))
        receipt = Path(latest["receipt"])
        if latest["phase"] != "before_apply" or latest["applied"]:
            raise AssertionError("An immutable before receipt must precede the transaction")
        self.receipt_bytes[receipt] = receipt.read_bytes()
        plan = latest["plan"]
        working = copy.deepcopy(self.rows)
        for item in [*plan["updates"], *plan["already_applied"]]:
            uid = item["lot_uid"]
            if O._quote(item["before_json"]) + "::jsonb" not in script:
                raise AssertionError("Missing full checked preimage")
            if f"IF changed <> 1 THEN RAISE EXCEPTION 'Currency repair preimage/count conflict: %', {O._quote(uid)};" not in script:
                raise AssertionError("Missing per-row count guard")
            matches = [row for row in working if row["lot_uid"] == uid and server_entry(row)["before"] == item["before"]]
            count = self.update_counts.get(uid, len(matches))
            if count != 1:
                # Nothing is published from the temporary working batch on any row failure.
                return SimpleNamespace(returncode=1, stdout="BEGIN\n", stderr="preimage/count conflict")
            if item["before"]["currency"] is None:
                if "AND target.currency IS NULL" not in script:
                    raise AssertionError("Only NULL currency may be filled")
                for field, value in item["changes"].items():
                    matches[0][field] = numeric(value) if field in O.MONEY_FIELDS else value
            elif "FOR UPDATE;" not in script:
                raise AssertionError("Already-applied rows still require exact-state locking")
        self.rows = working
        return SimpleNamespace(returncode=0, stdout="BEGIN\nDO\nCOMMIT\n", stderr="")


class AuctionOntologyEnrichmentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.registry = self.root / "registry.json"
        self.latest = self.root / "reports/latest.json"
        # All SQLite fixtures exist only in memory, never in a source or staging database file.
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)
        self.con.execute(
            "CREATE TABLE raw_lots (id INTEGER PRIMARY KEY,house TEXT,price_basis TEXT,sale_date TEXT,"
            "sale_year INTEGER,sale_name TEXT,location TEXT,currency TEXT,artist_raw TEXT,artist_key TEXT,"
            "title TEXT,lot_number TEXT,status TEXT,est_low REAL,est_high REAL,price REAL,amount_usd REAL,"
            "amount_usd_real2024 REAL,lot_url TEXT)"
        )
        N._create_normalized_table(self.con, "INTEGER")
        H.prepare_schema(self.con)
        self.con.execute(
            "CREATE TABLE auction_import (singleton INTEGER PRIMARY KEY,source_path TEXT,source_table TEXT,"
            "source_primary_key TEXT,source_db_sha256 TEXT,imported_rows INTEGER,imported_at TEXT)"
        )
        self.con.execute("INSERT INTO auction_import VALUES (1,'read-only/art_market.db','lots','id',?,2,?)",
                         ("a" * 64, "2026-11-26T00:00:00+00:00"))
        self.importer = FakeBridge(self.root, self.latest)
        for target, field, value in ((O, "ROOT", self.root), (receipts, "ROOT", self.root),
                                     (O, "load_importer", Mock(return_value=self.importer)),
                                     (O.subprocess, "run", Mock(side_effect=AssertionError("Real PostgreSQL is forbidden")))):
            handle = patch.object(target, field, value)
            handle.start()
            self.addCleanup(handle.stop)

    def lot(self, source_id=290593, currency="HKD", price=123725000, real=143230566.9, **updates):
        raw = dict(id=source_id, house="Phillips", price_basis="hammer_plus_premium", sale_date="2021-06-08",
                   sale_year=2021, sale_name="20th Century & Contemporary Art Evening Sale", location="Hong Kong",
                   currency="", artist_raw="Yoshitomo Nara", artist_key="yoshitomo nara", title="Missing in Action",
                   lot_number="17", status="SOLD", est_low=80000000, est_high=120000000, price=price,
                   amount_usd=price, amount_usd_real2024=real,
                   lot_url=f"https://www.phillips.com/detail/artist/{source_id}")
        raw.update(updates)
        self.con.execute("INSERT INTO raw_lots ({}) VALUES ({})".format(
            ",".join(raw), ",".join("?" for _ in raw)), tuple(raw.values()))
        normalized = {field: raw[field] for field in (
            "house", "artist_raw", "artist_key", "sale_name", "location", "title", "lot_number", "sale_date", "price_basis",
        )}
        normalized.update(normalized_id=N._normalized_id(source_id), source_lot_id=source_id, source_db_sha256="a" * 64,
                          currency=None, currency_reason="missing_currency", status="sold", price_native=price,
                          price_comparability="non_comparable_missing_currency")
        self.con.execute("INSERT INTO normalized_lots ({}) VALUES ({})".format(
            ",".join(normalized), ",".join("?" for _ in normalized)), tuple(normalized.values()))
        record = {field: normalized[field] for field in E._FACTS}
        excerpt = f'Official JSON-LD: "price":{price},"priceCurrency":"{currency}"'
        record.update(record_id=f"phillips-currency-{source_id}", currency_before=None, currency_after=currency,
                      url=raw["lot_url"], verified_at="2026-11-27T14:21:14+09:00",
                      evidence=[dict(url=raw["lot_url"], checked_at="2026-11-27T14:21:14+09:00", excerpt=excerpt,
                                     sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest())],
                      notes="Verified missing currency only; preserve all original source facts.")
        return record

    def fx(self, native=9.4, usd=1.2):
        rates = sqlite3.connect(":memory:")
        self.addCleanup(rates.close)
        rates.execute("CREATE TABLE fx_rates(rate_date TEXT,base TEXT,quote TEXT,rate REAL,source_id TEXT)")
        rates.executemany("INSERT INTO fx_rates VALUES ('2021-06-08','EUR',?,?,'ecb_fx')",
                          [("HKD", native), ("USD", usd)])
        return H.Fx(rates)

    def register(self, *records, fx=None):
        self.registry.write_text(json.dumps(dict(version=1, records=records), ensure_ascii=False), encoding="utf-8")
        E.apply_records(self.con, fx, self.registry)
        return O.build_candidates(self.con, self.importer, self.registry)

    @staticmethod
    def ontology_row(candidate, dataset=O.LEGACY_DATASET):
        row = copy.deepcopy(candidate["original_imports"][dataset])
        for field in O.MONEY_FIELDS:
            row[field] = numeric(row[field])
        return row

    def plan(self, candidate, **updates):
        row = self.ontology_row(candidate)
        row.update(updates)
        return O.plan_candidates([candidate], [server_entry(row)])

    def cli(self, candidates, *extra):
        connection = Mock()
        source = self.root / "not-opened.sqlite"
        argv = ["--source-db", str(source), "--registry", str(self.registry), "--report", str(self.latest), *extra]
        with patch.object(O.sqlite3, "connect", return_value=connection) as connect, \
                patch.object(O, "build_candidates", return_value=candidates) as build, \
                patch.object(O.subprocess, "run", side_effect=self.importer.run), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = O.main(argv)
        connect.assert_called_once_with(source.resolve().as_uri() + "?mode=ro", uri=True)
        connection.execute.assert_called_once_with("BEGIN")
        connection.close.assert_called_once_with()
        build.assert_called_once_with(connection, self.importer, self.registry)
        return status

    def test_hkd_repeated_native_usd_is_recomputed_and_invalid_cpi_cleared(self):
        candidate, = self.register(self.lot(), fx=self.fx())
        plan = self.plan(candidate)
        self.assertEqual(plan["conflicts"], [])
        item, = plan["updates"]
        self.assertEqual(item["changes"], dict(currency="HKD", amount_usd=str(123725000 / 9.4 * 1.2),
                                               amount_usd_real2024=None))
        self.assertNotEqual(item["changes"]["amount_usd"], item["before"]["amount_usd"])
        self.assertEqual(item["before"]["price"], 123725000)
        self.assertEqual(item["before"]["amount_usd_real2024"], "143230566.9")
        for field in set(item["before"]) - O.DERIVED_FIELDS:
            self.assertEqual(item["expected_after"][field], item["before"][field], field)

    def test_usd_identity_fills_currency_without_touching_either_usd_column(self):
        candidate, = self.register(self.lot(currency="USD"))
        item, = self.plan(candidate)["updates"]
        self.assertEqual(item["changes"], {"currency": "USD"})
        self.assertFalse(item["usd_changed"])
        self.assertEqual(item["expected_after"]["amount_usd_real2024"], "143230566.9")
        sql = O.transaction_sql(dict(updates=[item], already_applied=[], conflicts=[]))
        update = next(line for line in sql.splitlines() if line.startswith("UPDATE "))
        self.assertIn("SET currency = E'USD' WHERE", update)
        self.assertNotIn("amount_usd =", update)
        self.assertNotIn("amount_usd_real2024 =", update)

    def test_unknown_fx_never_falls_back_to_raw_usd(self):
        candidate, = self.register(self.lot())
        self.assertIsNone(candidate["amount_usd"])
        self.assertEqual(candidate["price_comparability"], "non_comparable_missing_fx")
        item, = self.plan(candidate)["updates"]
        self.assertEqual(item["changes"], dict(currency="HKD", amount_usd=None, amount_usd_real2024=None))
        self.assertIn("amount_usd = NULL::numeric", O.transaction_sql(self.plan(candidate)))

    def test_cpi_invalidation_depends_on_value_change_not_currency_name(self):
        candidate, = self.register(self.lot(), fx=self.fx(native=1.0, usd=1.0))
        item, = self.plan(candidate)["updates"]
        self.assertEqual(item["changes"], {"currency": "HKD"})
        self.assertEqual(item["expected_after"]["amount_usd_real2024"], "143230566.9")

    def test_usd_identity_rederives_from_native_not_wrong_raw_usd(self):
        candidate, = self.register(self.lot(currency="USD", amount_usd=100))
        item, = self.plan(candidate)["updates"]
        self.assertEqual(item["changes"], dict(currency="USD", amount_usd="123725000.0", amount_usd_real2024=None))

    def test_missing_original_usd_stays_null_without_inventing_cpi(self):
        candidate, = self.register(self.lot(amount_usd=None, amount_usd_real2024=None))
        item, = self.plan(candidate)["updates"]
        self.assertEqual(item["changes"], {"currency": "HKD"})
        self.assertIsNone(item["expected_after"]["amount_usd"])
        self.assertIsNone(item["expected_after"]["amount_usd_real2024"])

    def test_every_native_identity_and_fact_is_strictly_checked(self):
        candidate, = self.register(self.lot(), fx=self.fx())
        replacements = dict(house="Other", sale_id="extra", sale_name="Other sale", sale_date="2021-06-09",
                            sale_year=2020, location="Other city", lot_number="18", artist_raw="Other display",
                            artist_key="YOSHITOMO NARA", title="MISSING IN ACTION", medium="Oil", year_made="2000",
                            status_raw="Sold", status="unsold", price_basis="hammer", est_low=1, est_high=2,
                            price=123725001, lot_url="https://www.phillips.com/detail/other/1", source_dataset="unrelated")
        for field, value in replacements.items():
            with self.subTest(field=field):
                plan = self.plan(candidate, **{field: value})
                self.assertEqual(plan["updates"], [])
                self.assertEqual(len(plan["conflicts"]), 1)
                self.assertIn(field, plan["conflicts"][0]["reason"])
        self.assertEqual(len(self.plan(candidate, price="123725000.000000")["updates"]), 1)

    def test_missing_duplicate_wrong_uid_and_foreign_dataset_are_conflicts(self):
        candidate, = self.register(self.lot())
        entry = server_entry(self.ontology_row(candidate))
        for rows in ([], [entry, entry], [server_entry(dict(entry["before"], lot_uid="mkt_other"))]):
            with self.subTest(rows=rows):
                plan = O.plan_candidates([candidate], rows)
                self.assertTrue(plan["conflicts"])
                self.assertFalse(plan["updates"])
        plan = self.plan(candidate, source_dataset="harvested_lots")
        self.assertIn("source_dataset", plan["conflicts"][0]["reason"])

    def test_exact_final_state_is_idempotent_but_intermediate_states_conflict(self):
        candidate, = self.register(self.lot(), fx=self.fx())
        final = dict(currency="HKD", amount_usd=numeric(candidate["amount_usd"]), amount_usd_real2024=None)
        plan = self.plan(candidate, **final)
        self.assertEqual(plan["updates"], [])
        self.assertEqual(plan["conflicts"], [])
        self.assertEqual(len(plan["already_applied"]), 1)
        sql = O.transaction_sql(plan)
        self.assertNotIn("UPDATE market.auction_lot", sql)
        self.assertIn("FOR UPDATE;", sql)
        for updates in (
            dict(currency="USD"), dict(currency=""), dict(currency=" HKD"),
            dict(currency="HKD"), dict(amount_usd=numeric(candidate["amount_usd"]), amount_usd_real2024=None),
            dict(amount_usd_real2024=None), dict(currency="HKD", amount_usd=numeric(candidate["amount_usd"])),
            dict(currency="HKD", amount_usd=numeric(candidate["amount_usd"]), amount_usd_real2024=1),
            dict(amount_usd=1), dict(amount_usd_real2024=1),
        ):
            with self.subTest(updates=updates):
                conflict = self.plan(candidate, **updates)
                self.assertTrue(conflict["conflicts"])
                self.assertFalse(conflict["updates"])
                self.assertFalse(conflict["already_applied"])

    def test_already_applied_unknown_fx_and_identity_usd_require_exact_cpi(self):
        hkd, usd = self.register(self.lot(), self.lot(source_id=282039, currency="USD", price=85000000))
        # Manifest order is by record_id, not caller order.
        by_currency = {candidate["currency"]: candidate for candidate in (hkd, usd)}
        hkd, usd = by_currency["HKD"], by_currency["USD"]
        self.assertEqual(len(self.plan(hkd, currency="HKD", amount_usd=None, amount_usd_real2024=None)["already_applied"]), 1)
        self.assertEqual(len(self.plan(usd, currency="USD")["already_applied"]), 1)
        self.assertTrue(self.plan(usd, currency="USD", amount_usd_real2024=None)["conflicts"])

    def test_both_installed_origins_are_validated_without_relabelling(self):
        candidate, = self.register(self.lot(currency="USD"))
        for dataset in (O.LEGACY_DATASET, O.NORMALIZED_DATASET):
            with self.subTest(dataset=dataset):
                row = self.ontology_row(candidate, dataset)
                plan = O.plan_candidates([candidate], [server_entry(row)])
                self.assertFalse(plan["conflicts"])
                self.assertEqual(plan["updates"][0]["expected_after"]["source_dataset"], dataset)

    def test_audited_candidate_build_is_select_only_and_retains_official_evidence(self):
        record = self.lot()
        candidate, = self.register(record, fx=self.fx())
        before = (self.con.execute("SELECT * FROM raw_lots").fetchall(),
                  self.con.execute("SELECT * FROM normalized_lots").fetchall())
        changes = self.con.total_changes
        queries = []
        self.con.execute("PRAGMA query_only=ON")
        self.con.set_trace_callback(queries.append)
        result = O.build_candidates(self.con, self.importer, self.registry)
        self.con.set_trace_callback(None)
        self.assertEqual(result, [candidate])
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(before, (self.con.execute("SELECT * FROM raw_lots").fetchall(),
                                 self.con.execute("SELECT * FROM normalized_lots").fetchall()))
        self.assertTrue(all(query.lstrip().upper().startswith("SELECT ") for query in queries))
        self.assertTrue(any(E.PROJECTION_JOIN_SQL in query for query in queries))
        self.assertEqual(result[0]["official_record"]["evidence"], record["evidence"])
        self.assertEqual(result[0]["source_preimage"]["raw"]["currency"], "")
        self.assertIsNone(result[0]["source_preimage"]["normalized"]["currency"])
        self.assertEqual(result[0]["lot_uid"], "mkt_290593")

    def test_unregistered_source_hash_and_provenance_drift_never_reach_pg(self):
        record = self.lot()
        self.registry.write_text(json.dumps(dict(version=1, records=[record])), encoding="utf-8")
        with self.assertRaises(ValueError):
            O.build_candidates(self.con, self.importer, self.registry)
        E.apply_records(self.con, self.fx(), self.registry)
        for sql in (
            "UPDATE normalized_lots SET source_db_sha256='bad'",
            "UPDATE normalized_lots SET currency='HKD'",
            "UPDATE raw_lots SET price=123725001",
            "UPDATE raw_lots SET title='Another work'",
            "UPDATE auction_enrichment_evidence SET excerpt='changed'",
            "UPDATE auction_enrichment_fx SET price_usd=1",
            "UPDATE auction_import SET source_db_sha256='bad'",
        ):
            with self.subTest(sql=sql):
                self.con.execute("SAVEPOINT source_drift")
                self.con.execute(sql)
                with self.assertRaises(ValueError):
                    O.build_candidates(self.con, self.importer, self.registry)
                self.con.execute("ROLLBACK TO SAVEPOINT source_drift")
                self.con.execute("RELEASE SAVEPOINT source_drift")
        self.assertEqual(self.importer.queries, [])
        O.subprocess.run.assert_not_called()

    def test_sql_escaping_preserves_quotes_backslashes_and_dollar_delimiters(self):
        title = "Work '); DROP TABLE market.auction_lot; -- \\ path\n$auction_currency_repair$"
        candidate, = self.register(self.lot(title=title), fx=self.fx())
        plan = self.plan(candidate)
        sql = O.transaction_sql(plan)
        self.assertIn("DO $auction_currency_repair_$\n", sql)
        self.assertIn(O._quote(plan["updates"][0]["before_json"]) + "::jsonb", sql)
        self.assertIn("END;\n$auction_currency_repair_$;\nCOMMIT;", sql)
        self.assertEqual(O._quote("a\\b'c"), "E'a\\\\b''c'")
        uid = "mkt_1'\\; SELECT pg_sleep(1); --"
        O.load_existing([dict(lot_uid=uid)], self.importer, self.root)
        self.assertIn("WHERE l.lot_uid IN (" + O._quote(uid) + ")", self.importer.queries[-1])
        with self.assertRaises(ValueError):
            O._quote("bad\x00text")
        with self.assertRaises(ValueError):
            O._numeric_sql("1; COMMIT;")

    def test_full_server_preimage_keeps_numeric_precision_and_null_distinction(self):
        raw = '{"lot_uid":"mkt_1","price":123725000.000000000000000001,"title":"","currency":null}'
        with patch.object(self.importer, "psql_csv_rows", return_value=[dict(before_json=raw)]):
            entry, = O.load_existing([dict(lot_uid="mkt_1")], self.importer, self.root)
        self.assertEqual(entry["before_json"], raw)
        self.assertEqual(entry["before"]["price"], "123725000.000000000000000001")
        self.assertEqual(entry["before"]["title"], "")
        self.assertIsNone(entry["before"]["currency"])

    def test_preview_is_default_and_apply_saves_before_and_after_receipts(self):
        candidate, = self.register(self.lot(), fx=self.fx())
        self.importer.rows = [self.ontology_row(candidate)]
        before = copy.deepcopy(self.importer.rows)
        self.assertEqual(self.cli([candidate]), 0)
        self.assertEqual(self.importer.rows, before)
        self.assertEqual(self.importer.calls, [])
        preview = json.loads(self.latest.read_text(encoding="utf-8"))
        preview_path = Path(preview["receipt"])
        preview_bytes = preview_path.read_bytes()
        self.assertFalse(preview["applied"])
        self.assertEqual(self.cli([candidate], "--apply"), 0)
        applied = json.loads(self.latest.read_text(encoding="utf-8"))
        applied_path = Path(applied["receipt"])
        applied_bytes = applied_path.read_bytes()
        before_path = Path(applied["before_apply_receipt"])
        saved_before = json.loads(before_path.read_text(encoding="utf-8"))
        self.assertEqual(saved_before["phase"], "before_apply")
        self.assertFalse(saved_before["applied"])
        self.assertEqual(saved_before["plan"]["updates"][0]["before"], server_entry(before[0])["before"])
        self.assertEqual(saved_before["plan"]["updates"][0]["official_record"]["evidence"], candidate["official_record"]["evidence"])
        self.assertEqual(applied["apply_result"]["updated"], 1)
        self.assertTrue(applied["applied"])
        self.assertEqual(self.importer.rows[0]["currency"], "HKD")
        self.assertIsNone(self.importer.rows[0]["amount_usd_real2024"])
        self.assertEqual(self.cli([candidate], "--apply"), 0)
        idempotent = json.loads(self.latest.read_text(encoding="utf-8"))
        self.assertEqual(idempotent["apply_result"]["updated"], 0)
        self.assertEqual(idempotent["apply_result"]["already_applied"], 1)
        self.assertNotIn("UPDATE market.auction_lot", self.importer.calls[-1][1]["input"])
        self.assertEqual(self.cli([candidate]), 0)
        self.assertEqual(applied_path.read_bytes(), applied_bytes)
        self.assertEqual(preview_path.read_bytes(), preview_bytes)
        for path, content in self.importer.receipt_bytes.items():
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual(len(self.importer.calls), 2)

    def test_batch_row_count_failure_aborts_every_update_and_keeps_before_receipt(self):
        candidates = self.register(self.lot(), self.lot(source_id=282039, currency="USD", price=85000000), fx=self.fx())
        self.importer.rows = [self.ontology_row(candidate) for candidate in candidates]
        before = copy.deepcopy(self.importer.rows)
        # The first update would succeed; the second must abort the entire transaction.
        self.importer.update_counts[candidates[1]["lot_uid"]] = 0
        self.assertEqual(self.cli(candidates, "--apply"), 2)
        self.assertEqual(self.importer.rows, before)
        self.assertEqual(len(self.importer.calls), 1)
        saved = json.loads(self.latest.read_text(encoding="utf-8"))
        self.assertFalse(saved["applied"])
        self.assertEqual(saved["phase"], "before_apply")
        sql = self.importer.calls[0][1]["input"]
        self.assertEqual(sql.count("UPDATE market.auction_lot"), 2)
        self.assertEqual(sql.count("GET DIAGNOSTICS changed = ROW_COUNT;"), 2)
        self.assertEqual(sql.count("IF changed <> 1 THEN RAISE EXCEPTION"), 2)
        self.assertEqual(sql.count("IF checked IS DISTINCT FROM"), 2)
        self.assertEqual(len(list((self.root / "work/audit").glob("*.json"))), 1)
        for path, content in self.importer.receipt_bytes.items():
            self.assertEqual(path.read_bytes(), content)

    def test_count_greater_than_one_and_cas_drift_also_abort(self):
        candidate, = self.register(self.lot(currency="USD"))
        self.importer.rows = [self.ontology_row(candidate)]
        self.importer.update_counts[candidate["lot_uid"]] = 2
        before = copy.deepcopy(self.importer.rows)
        self.assertEqual(self.cli([candidate], "--apply"), 2)
        self.assertEqual(self.importer.rows, before)
        self.importer.update_counts.clear()
        original_runner = self.importer.run

        def concurrent_change(command, **kwargs):
            self.importer.rows[0]["title"] = "Concurrent native edit"
            return original_runner(command, **kwargs)

        with patch.object(self.importer, "run", side_effect=concurrent_change):
            self.assertEqual(self.cli([candidate], "--apply"), 2)
        self.assertEqual(self.importer.rows[0]["title"], "Concurrent native edit")
        self.assertIsNone(self.importer.rows[0]["currency"])

    def test_conflicts_and_missing_targets_block_the_whole_apply_batch(self):
        candidates = self.register(self.lot(), self.lot(source_id=282039, currency="USD", price=85000000))
        for rows in ([self.ontology_row(candidates[0])],
                     [self.ontology_row(candidate) for candidate in candidates]):
            self.importer.rows = rows
            if len(rows) == 2:
                rows[1]["currency"] = "EUR"
            before = copy.deepcopy(rows)
            self.assertEqual(self.cli(candidates, "--apply"), 1)
            self.assertEqual(self.importer.rows, before)
            self.assertEqual(self.importer.calls, [])
            saved = json.loads(self.latest.read_text(encoding="utf-8"))
            self.assertTrue(saved["plan"]["conflicts"])
            self.assertFalse(saved["applied"])

    def test_apply_requires_exact_persisted_project_before_receipt(self):
        candidate, = self.register(self.lot())
        plan = self.plan(candidate)
        with self.assertRaises(FileNotFoundError):
            O.apply_plan(self.importer, plan, self.root / "absent.json")
        report = dict(mode="preview", phase="preview", applied=False, plan=plan)
        receipt = O.persist_report(report, self.latest)
        with self.assertRaises(ValueError):
            O.apply_plan(self.importer, plan, receipt)
        report.update(mode="apply", phase="before_apply")
        receipt = O.persist_report(report, self.latest)
        original_bytes = receipt.read_bytes()
        altered = copy.deepcopy(plan)
        altered["updates"][0]["changes"]["currency"] = "EUR"
        with self.assertRaises(ValueError):
            O.apply_plan(self.importer, altered, receipt)
        self.assertEqual(receipt.read_bytes(), original_bytes)
        O.subprocess.run.assert_not_called()

    def test_failed_before_receipt_write_never_invokes_postgres(self):
        candidate, = self.register(self.lot())
        self.importer.rows = [self.ontology_row(candidate)]
        with patch.object(O, "persist_report", side_effect=OSError("receipt disk unavailable")):
            self.assertEqual(self.cli([candidate], "--apply"), 2)
        self.assertEqual(self.importer.calls, [])
        self.assertIsNone(self.importer.rows[0]["currency"])

    def test_empty_registry_has_no_pg_query_or_transaction(self):
        candidates = self.register()
        self.assertEqual(candidates, [])
        self.assertEqual(self.cli(candidates, "--apply"), 0)
        self.assertEqual(self.importer.queries, [])
        self.assertEqual(self.importer.calls, [])


if __name__ == "__main__":
    unittest.main()
