import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artrend_mag import auction_coverage as C
from artrend_mag import auction_enrichments as E
from artrend_mag import auction_harvest as H
from artrend_mag import auction_kr as K
from artrend_mag import auction_records as R
from artrend_mag import market_normalize as N


class AuctionCoverageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "auction.sqlite"
        self.registry = self.root / "records.json"
        self.enrichments = self.root / "enrichments.json"
        self.review_queue = self.root / "review-queue.json"
        self.manifest(self.registry)
        self.manifest(self.enrichments)
        for module, path in ((R, self.registry), (E, self.enrichments)):
            replacement = patch.object(module, "REGISTRY_PATH", path)
            replacement.start()
            self.addCleanup(replacement.stop)
        review_path = patch.object(C, "REVIEW_QUEUE_PATH", self.review_queue)
        review_path.start()
        self.addCleanup(review_path.stop)
        self.con = sqlite3.connect(self.db)
        self.addCleanup(self.con.close)
        self.con.execute("CREATE TABLE raw_lots (id INTEGER PRIMARY KEY,house TEXT,sale_date TEXT,lot_number TEXT,"
                         "artist_key TEXT,title TEXT,price REAL,currency TEXT,price_basis TEXT,status TEXT)")
        N._create_normalized_table(self.con, "INTEGER")
        H.prepare_schema(self.con)
        self.con.executescript(K.SCHEMA)
        self.source_id = 0
        self.harvest_id = 0
        self.kr_id = 0

    def manifest(self, path, *records):
        path.write_text(json.dumps(dict(version=1, records=list(records)), ensure_ascii=False), encoding="utf-8")

    def insert(self, table, row):
        self.con.execute("INSERT INTO " + table + " (" + ",".join(row) + ") VALUES ("
                         + ",".join("?" for _ in row) + ")", tuple(row.values()))
        self.con.commit()
        return row

    def normalized(self, **updates):
        self.source_id += 1
        row = dict(normalized_id="n" + str(self.source_id), source_lot_id=self.source_id, source_db_sha256="a" * 64,
                   house="Christie's", artist_raw="Artist", artist_key="artist", sale_name="Modern Art",
                   title="A work", lot_number=str(self.source_id), sale_date="2026-11-20", status="sold",
                   price_basis="hammer_plus_premium", price_native=100, currency="USD", price_usd=100,
                   price_comparability="comparable_within_basis")
        row.update(updates)
        raw = {field: row.get(field) for field in ("house", "sale_date", "lot_number", "artist_key", "title", "currency", "price_basis", "status")}
        raw.update(id=row["source_lot_id"], price=row["price_native"])
        if raw["currency"] is None:
            raw["currency"] = ""
        self.insert("raw_lots", raw)
        return self.insert("normalized_lots", row)

    def harvested(self, **updates):
        self.harvest_id += 1
        row = dict(house="Christie's", sale_id="sale-" + str(self.harvest_id), lot_number="1", sale_name="Modern Art",
                   artist_raw="Artist", artist_key="artist", title="A recent work", sale_date="2026-11-25", status="sold",
                   price_basis="premium", price_native=200, currency="USD", price_usd=200,
                   price_comparability="comparable_within_basis", fetched_at="2026-11-27T00:00:00Z")
        row.update(updates)
        return self.insert("harvested_lots", row)

    def korean(self, **updates):
        self.kr_id += 1
        row = dict(house="서울옥션", sale_name="근현대 미술", sale_date="2026-11-22", lot_number=str(self.kr_id),
                   artist="작가", title="작품", price_krw=1000000, sold=1, source_file="/original/read-only.csv",
                   source_sha256="b" * 64)
        row.update(updates)
        return self.insert("kr_lots", row)

    def record(self, **updates):
        excerpt = "David Hockney, Documented work, sold for USD 1,000 including buyer's premium."
        row = dict(record_id="known-hockney-identity", house="Christie's", sale_id="historical-sale", lot_number="9C",
                   sale_name="Post-War and Contemporary Art", location="New York", sale_date="2018-11-15",
                   artist_raw="David Hockney", artist_key="david hockney", title="Documented work", medium=None,
                   currency="USD", price_native=1000, price_basis="hammer_plus_premium",
                   url="https://www.christies.com/en/lot/lot-6171867", verified_at="2026-11-27T09:00:00+09:00",
                   evidence=[dict(url="https://press.christies.com/results", checked_at="2026-11-27T08:00:00+09:00",
                                  excerpt=excerpt, sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest())],
                   record_scope="documented_historical_result", reported_usd=1000, notes="Specific identity, not exhaustive history.")
        row.update(updates)
        return row

    def review_record(self, record=None, **updates):
        if record is None:
            excerpt = "Yoshitomo Nara, Knife Behind Back, sold for HK$195,696,000."
            url = "https://www.sothebys.com/en/artists/yoshitomo-nara"
            record = dict(record_id="nara-knife-behind-back-2019", artist_key="yoshitomo nara", house="Sotheby's London",
                          sale_id="HK0884", lot_number="1142", sale_date="2019-10-06", title="Knife Behind Back",
                          currency="HKD", price_native=195696000, url=url, verified_at="2026-11-27T09:00:00+09:00",
                          evidence=[dict(url=url, checked_at="2026-11-27T08:00:00+09:00", excerpt=excerpt,
                                         sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest())])
        row = {field: record[field] for field in ("record_id", "artist_key", "house", "sale_id", "lot_number", "sale_date",
                                                  "title", "currency", "price_native", "url", "evidence")}
        row.update(price_basis=None, status="awaiting_price_basis", checked_at=record["verified_at"],
                   notes="Identity and native amount documented; price basis still requires verification.")
        row.update(updates)
        return row

    def enrichment(self, row, currency="USD"):
        excerpt = "Official lot result denominated in " + currency + "."
        record = {field: row[field] for field in ("normalized_id", "source_lot_id", "source_db_sha256", "house", "sale_date",
                                                  "lot_number", "artist_key", "title", "price_native", "price_basis")}
        record.update(record_id="currency-" + row["normalized_id"], currency_before=None, currency_after=currency,
                      url="https://www.christies.com/en/lot/lot-6171867", verified_at="2026-11-27T09:00:00+09:00",
                      notes="Verified currency, unchanged original lot.",
                      evidence=[dict(url="https://www.christies.com/en/lot/lot-6171867", checked_at="2026-11-27T08:00:00+09:00",
                                     excerpt=excerpt, sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest())])
        return record

    def audit(self, baseline=None):
        return C.audit(self.con, as_of="2026-11-27", baseline=baseline)

    def codes(self, report, locator=None):
        return {issue["code"] for issue in report["issues"] if locator is None or issue["locator"] == locator}

    def test_all_three_stores_and_source_house_scoped_labels(self):
        self.normalized(artist_key="same label")
        self.harvested(artist_key="same label")
        self.korean(artist="same label")
        self.korean(house="케이옥션", artist="same label")
        report = self.audit()
        self.assertEqual(report["summary"]["counts"]["rows"], 4)
        self.assertEqual(report["summary"]["scoped_key_count"], 4)
        self.assertEqual(report["summary"]["counts"]["native_comparable"], 4)
        self.assertEqual(report["summary"]["counts"]["usd_eligible"], 2)
        self.assertEqual(report["summary"]["counts"]["native_only_krw"], 2)
        self.assertEqual(report["issues"], [])
        self.assertEqual({row["benchmark_status"] for row in report["artist_keys"]}, {"unverified"})
        self.assertIn("not unique people", report["coverage_note"])
        self.assertEqual({row["source"] for row in report["artist_keys"]}, set(C.STORES))

    def test_independent_gaps_do_not_confuse_unsold_undisclosed_and_native_krw(self):
        self.normalized(normalized_id="currency-gap", currency=None, price_usd=None)
        self.normalized(normalized_id="unknown-price", price_native=None, price_usd=None, sale_date=None,
                        price_comparability="non_comparable_unknown_date")
        self.harvested(sale_id="unsupported-fx", currency="TWD", price_usd=None, fx_rate_date=None,
                       price_comparability="non_comparable_missing_fx")
        self.harvested(sale_id="unsold", status="unsold", price_native=0, price_usd=None, currency=None,
                       price_comparability="non_comparable_not_sold")
        self.harvested(sale_id="undisclosed", price_native=None, price_usd=None, currency=None,
                       price_comparability="non_comparable_undisclosed")
        self.korean()
        report = self.audit()
        self.assertEqual(self.codes(report, C._locator("normalized_lots", ["currency-gap"])), {"currency_missing"})
        self.assertEqual(self.codes(report, C._locator("normalized_lots", ["unknown-price"])),
                         {"sale_date_missing", "sold_price_unverified"})
        fx = [issue for issue in report["issues"] if issue["code"] == "fx_unresolved"]
        self.assertEqual(len(fx), 1)
        self.assertFalse(fx[0]["actionable"])
        for sale_id in ("unsold", "undisclosed"):
            self.assertEqual(self.codes(report, C._locator("harvested_lots", ["Christie's", sale_id, "1"])), set())
        self.assertEqual(report["summary"]["raw_missing_fields"]["currency"], 3)
        self.assertEqual(report["summary"]["counts"]["known_undisclosed"], 1)
        self.assertEqual(report["summary"]["counts"]["usd_eligible"], 0)
        self.assertEqual({row["currency"] for row in report["summary"]["native_statistics"]}, {"TWD", "KRW"})
        self.assertEqual(self.con.execute("SELECT price_usd FROM harvested_lots WHERE sale_id='unsupported-fx'").fetchone(), (None,))

    def test_missing_date_does_not_mask_an_independent_fx_gap(self):
        self.normalized(currency="TWD", price_usd=None, sale_date=None,
                        price_comparability="non_comparable_unknown_date")
        report = self.audit()
        self.assertEqual(self.codes(report), {"sale_date_missing", "fx_unresolved"})
        self.assertEqual(report["artist_keys"][0]["issue_counts"], {"sale_date_missing": 1, "fx_unresolved": 1})
        self.assertEqual(report["summary"]["counts"]["native_comparable"], 0)

    def test_upcoming_dates_and_original_versus_api_korean_provenance(self):
        self.harvested(status="open", sale_date="2026-12-01", price_native=None, price_usd=None, currency=None)
        self.korean(source_file="/original/read-only.csv")
        self.korean(source_file="api:recent-sale")
        report = self.audit()
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["summary"]["counts"]["upcoming"], 1)
        korean_ranges = [row for row in report["source_ranges"] if row["source"] == "kr_lots"]
        self.assertEqual({row["stratum"] for row in korean_ranges}, {"legacy", "recent"})

    def test_bad_prices_currency_and_fx_are_independent_actionable_defects(self):
        self.normalized(normalized_id="zero", price_native=0, price_usd=0)
        self.normalized(normalized_id="usd-bad", price_usd=90)
        self.harvested(sale_id="bad-fx", currency="GBP", price_usd=250, fx_rate_date="2026-11-26")
        self.harvested(sale_id="stale-fx", currency="EUR", price_usd=250, fx_rate_date="2026-11-01")
        self.harvested(sale_id="malformed-fx", currency="GBP", price_usd=250, fx_rate_date="2026-02-30")
        self.harvested(sale_id="bad-currency", currency="£", price_usd=None)
        self.harvested(sale_id="invented-currency", currency="ZZZ", price_usd=None)
        self.harvested(sale_id="basis", price_basis=None)
        report = self.audit()
        self.assertIn("sold_price_nonpositive", self.codes(report, C._locator("normalized_lots", ["zero"])))
        self.assertIn("usd_identity_mismatch", self.codes(report, C._locator("normalized_lots", ["usd-bad"])))
        for sale_id in ("bad-fx", "stale-fx", "malformed-fx"):
            self.assertEqual(self.codes(report, C._locator("harvested_lots", ["Christie's", sale_id, "1"])), {"fx_invalid"})
        self.assertIn("currency_invalid", self.codes(report))
        self.assertIn("price_basis_unverified", self.codes(report))
        self.assertTrue(all(issue["actionable"] for issue in report["issues"]))

    def test_comparisons_separate_currency_and_canonical_basis(self):
        self.harvested(price_basis="hammer", price_native=100, price_usd=100)
        self.harvested(price_basis="premium", price_native=120, price_usd=120)
        self.harvested(price_basis="hammer_plus_premium", price_native=130, price_usd=130)
        self.harvested(price_basis="buyers_premium", price_native=140, price_usd=140)
        self.harvested(currency="EUR", price_basis="hammer", price_native=900, price_usd=None)
        self.harvested(currency="KRW", price_basis="hammer", price_native=100000, price_usd=None)
        report = self.audit()
        stats = {(row["currency"], row["basis"]): row for row in report["summary"]["native_statistics"]}
        self.assertEqual(len(stats), 4)
        premium = stats[("USD", "hammer_plus_premium")]
        self.assertEqual((premium["rows"], premium["minimum"], premium["maximum"]), (3, 120, 140))
        self.assertEqual(premium["source_bases"], {"premium": 1, "hammer_plus_premium": 1, "buyers_premium": 1})
        self.assertEqual(stats[("USD", "hammer")]["maximum"], 100)
        self.assertEqual(report["summary"]["counts"]["native_comparable"], 6)
        self.assertEqual(report["summary"]["counts"]["usd_eligible"], 4)
        self.assertEqual(len([issue for issue in report["issues"] if issue["code"] == "fx_unresolved"]), 1)
        usd = {row["basis"]: row for row in report["summary"]["usd_statistics"]}
        self.assertEqual(usd["hammer_plus_premium"]["rows"], 3)
        self.assertEqual(len(report["artist_keys"]), 1)

    def test_exact_keys_null_blank_ambiguous_and_non_art_are_not_merged_or_dropped(self):
        labels = [None, "", "  ", "jeanmichel basquiat", "jean-michel basquiat", "a pair of figures", "Rolex", "unknown"]
        for label in labels:
            self.normalized(artist_key=label)
        self.harvested(artist_key="jeanmichel basquiat")
        report = self.audit()
        self.assertEqual(report["summary"]["scoped_key_count"], 9)
        self.assertEqual(report["summary"]["counts"]["rows"], 9)
        classes = report["summary"]["classifications"]
        self.assertEqual(classes["unnamed_null"], 1)
        self.assertEqual(classes["unnamed_blank"], 2)
        self.assertEqual(classes["unnamed_label"], 1)
        self.assertEqual(classes["ambiguous"], 1)
        self.assertEqual(classes["likely_non_art"], 1)
        self.assertEqual(classes["named_candidate"], 3)
        keys = [row["artist_key"] for row in report["artist_keys"] if row["source"] == "normalized_lots"]
        self.assertCountEqual(keys, labels)

    def test_registry_requires_the_actual_identity_not_a_larger_artist_maximum(self):
        record = self.record()
        self.manifest(self.registry, record)
        self.normalized(artist_raw="David Hockney", artist_key="david hockney", price_native=99999999, price_usd=99999999)
        missing = self.audit()
        self.assertIn("registry_record_missing", self.codes(missing))
        self.assertEqual(missing["artist_keys"][0]["benchmark_status"], "unverified")
        self.assertEqual(missing["exit_code"], 1)
        R.apply_records(self.con, None)
        present = self.audit(missing)
        self.assertEqual(present["summary"]["registry_failure_count"], 0)
        historical = [row for row in present["artist_keys"] if row["source"] == "harvested_lots"][0]
        self.assertEqual(historical["registered_records"], [record["record_id"]])
        self.assertEqual(historical["benchmark_status"], "registered_identity_verified")
        self.assertEqual(present["artist_keys"][1]["benchmark_status"], "unverified")
        self.con.execute("UPDATE harvested_lots SET title='Different identity' WHERE sale_id=?", (record["sale_id"],))
        self.con.commit()
        conflict = self.audit(present)
        self.assertGreater(conflict["summary"]["registry_failure_count"], 0)
        self.assertIn("registered_evidence_lost", self.codes(conflict))

    def test_legacy_recent_and_verified_supplement_ranges_are_not_stitched(self):
        record = self.record()
        self.manifest(self.registry, record)
        self.normalized(sale_date="2021-01-19")
        self.harvested(sale_date="2026-11-25")
        # An unregistered precutoff row is still audited, although lots_all hides it.
        self.harvested(sale_date="2010-01-01", sale_id="hidden-historical")
        R.apply_records(self.con, None)
        report = self.audit()
        ranges = {(row["source"], row["stratum"]): row for row in report["source_ranges"]}
        self.assertEqual(ranges[("normalized_lots", "legacy")]["first"], "2021-01-19")
        self.assertEqual(ranges[("harvested_lots", "verified_supplement")]["first"], "2018-11-15")
        self.assertEqual(ranges[("harvested_lots", "recent")]["observed_years"], {"2010": 1, "2026": 1})
        self.assertEqual(report["summary"]["counts"]["rows"], 4)
        self.assertEqual(self.con.execute("SELECT count(*) FROM lots_all").fetchone()[0], 3)
        years = {(row["stratum"], row["year"]) for row in report["house_year_observations"]}
        self.assertEqual(years, {("legacy", 2021), ("recent", 2010), ("recent", 2026), ("verified_supplement", 2018)})
        self.assertIn("do not imply continuous", report["coverage_note"])

    def test_normalized_registered_duplicate_is_verified_by_identity(self):
        record = self.record()
        values = {field: record[field] for field in ("house", "artist_raw", "artist_key", "sale_name", "title", "lot_number",
                                                     "sale_date", "currency", "price_native", "price_basis")}
        self.normalized(**values, price_usd=record["price_native"])
        self.manifest(self.registry, record)
        R.apply_records(self.con, None)
        report = self.audit()
        self.assertEqual(report["summary"]["registry_failure_count"], 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM harvested_lots").fetchone()[0], 0)
        self.assertEqual(report["artist_keys"][0]["registered_records"], [record["record_id"]])
        self.assertEqual(report["source_ranges"][0]["stratum"], "legacy")

    def test_initial_repeat_new_and_resolved_issues_have_stable_row_code_identity(self):
        self.normalized(normalized_id="first", currency=None, price_usd=None)
        initial = self.audit()
        self.assertEqual(initial["delta"]["counts"], dict(existing=1, new=0, resolved=0, persistent=0))
        self.assertEqual(initial["exit_code"], 0)
        repeat = self.audit(initial)
        self.assertEqual(repeat["delta"]["counts"], dict(existing=0, new=0, resolved=0, persistent=1))
        self.assertEqual(repeat["exit_code"], 0)
        self.normalized(normalized_id="second", price_native=None, price_usd=None)
        added = self.audit(repeat)
        self.assertEqual(added["delta"]["counts"], dict(existing=0, new=1, resolved=0, persistent=1))
        self.assertEqual(added["exit_code"], 1)
        self.con.execute("UPDATE normalized_lots SET currency='USD',price_usd=price_native WHERE normalized_id='first'")
        self.con.commit()
        resolved = self.audit(added)
        self.assertEqual(resolved["delta"]["counts"], dict(existing=0, new=0, resolved=1, persistent=1))
        self.assertEqual(resolved["delta"]["resolved"][0]["id"], initial["issues"][0]["id"])
        self.assertEqual(resolved["exit_code"], 0)

    def test_equal_issue_counts_on_different_rows_are_new_and_resolved_not_persistent(self):
        self.normalized(normalized_id="first", currency=None, price_usd=None)
        self.normalized(normalized_id="second")
        before = self.audit()
        self.con.execute("UPDATE normalized_lots SET currency='USD',price_usd=price_native WHERE normalized_id='first'")
        self.con.execute("UPDATE normalized_lots SET currency=NULL,price_usd=NULL WHERE normalized_id='second'")
        self.con.commit()
        after = self.audit(before)
        self.assertEqual(before["summary"]["issue_counts"], after["summary"]["issue_counts"])
        self.assertEqual(after["delta"]["counts"], dict(existing=0, new=1, resolved=1, persistent=0))
        self.assertEqual(after["exit_code"], 1)

    def test_removed_row_detected_even_when_total_is_replaced_and_remains_persistent(self):
        self.normalized(normalized_id="removed")
        self.normalized(normalized_id="retained")
        first = self.audit()
        self.con.execute("DELETE FROM normalized_lots WHERE normalized_id='removed'")
        self.con.commit()
        self.normalized(normalized_id="replacement")
        second = self.audit(first)
        self.assertEqual(second["summary"]["counts"]["rows"], first["summary"]["counts"]["rows"])
        self.assertEqual(second["summary"]["source_rows_missing"], 1)
        self.assertEqual(second["delta"]["new"][0]["code"], "source_row_missing")
        self.assertEqual(second["exit_code"], 1)
        output_dir = self.root / "removal-reports"
        C.write_report(second, output_dir)
        third = self.audit(output_dir / "latest.json")
        self.assertEqual(third["delta"]["counts"], dict(existing=0, new=0, resolved=0, persistent=1))
        self.assertEqual(third["exit_code"], 0)
        self.normalized(normalized_id="removed")
        restored = self.audit(third)
        self.assertEqual(restored["delta"]["resolved"][0]["code"], "source_row_missing")
        self.assertEqual(restored["summary"]["source_rows_missing"], 0)

    def test_small_source_loss_is_visible_without_alerting(self):
        for index in range(12):
            self.normalized(normalized_id="row-" + str(index))
        first = self.audit()
        self.con.execute("DELETE FROM normalized_lots WHERE normalized_id='row-0'")
        self.con.commit()
        report = self.audit(first)
        self.assertEqual(report["summary"]["source_rows_missing"], 1)
        self.assertFalse(report["delta"]["new"][0]["actionable"])
        self.assertEqual(report["exit_code"], 0)

    def test_removed_harvested_and_korean_rows_use_source_primary_key_identities(self):
        self.normalized()
        harvested = self.harvested()
        korean = self.korean()
        first = self.audit()
        self.con.execute("DELETE FROM harvested_lots")
        self.con.execute("DELETE FROM kr_lots")
        self.con.commit()
        report = self.audit(first)
        missing = {row["locator"] for row in report["issues"] if row["code"] == "source_row_missing"}
        self.assertEqual(missing, {C._locator("harvested_lots", [harvested["house"], harvested["sale_id"], harvested["lot_number"]]),
                                   C._locator("kr_lots", [korean["house"], korean["sale_name"], korean["sale_date"], korean["lot_number"]])})
        self.assertEqual(report["summary"]["new_actionable_count"], 2)

    def test_null_composite_primary_keys_keep_distinct_source_row_locators(self):
        self.korean(lot_number=None)
        self.korean(lot_number=None)
        first = self.audit()
        self.assertEqual(len(first["inventory"]["kr_lots"]), 2)
        self.assertEqual(len(set(first["inventory"]["kr_lots"])), 2)
        self.con.execute("DELETE FROM kr_lots WHERE rowid=1")
        self.con.commit()
        second = self.audit(first)
        self.assertEqual(second["summary"]["source_rows_missing"], 1)

    def test_registered_evidence_loss_persists_and_does_not_depend_on_manifest_survival(self):
        record = self.record()
        self.manifest(self.registry, record)
        R.apply_records(self.con, None)
        first = self.audit()
        evidence = self.con.execute("SELECT * FROM auction_record_evidence").fetchall()
        self.con.execute("DELETE FROM auction_record_evidence")
        self.con.commit()
        lost = self.audit(first)
        self.assertIn("registry_evidence_invalid", self.codes(lost))
        self.assertIn("registered_evidence_lost", self.codes(lost))
        self.assertEqual(lost["exit_code"], 1)
        again = self.audit(lost)
        self.assertEqual(again["delta"]["counts"]["new"], 0)
        self.assertEqual(again["exit_code"], 1)  # Verified registry failures stay fail-closed.
        self.con.executemany("INSERT INTO auction_record_evidence VALUES (?,?,?,?,?,?,?,?)", evidence)
        self.con.commit()
        restored = self.audit(again)
        self.assertEqual(restored["issues"], [])
        self.assertEqual(restored["exit_code"], 0)
        self.manifest(self.registry)
        self.con.execute("DELETE FROM auction_record_registry")
        self.con.execute("DELETE FROM auction_record_evidence")
        self.con.execute("DELETE FROM harvested_lots")
        self.con.commit()
        removed = self.audit(restored)
        self.assertIn("registered_evidence_lost", self.codes(removed))
        self.assertEqual(removed["exit_code"], 1)

    def test_valid_enrichments_supply_effective_currency_without_hiding_original_gaps(self):
        usd = self.normalized(currency=None, price_usd=None)
        twd = self.normalized(currency=None, price_usd=None)
        self.manifest(self.enrichments, self.enrichment(usd), self.enrichment(twd, "TWD"))
        raw_before = self.con.execute("SELECT * FROM raw_lots ORDER BY id").fetchall()
        normalized_before = self.con.execute("SELECT * FROM normalized_lots ORDER BY normalized_id").fetchall()
        E.apply_records(self.con, None)
        report = self.audit()
        self.assertEqual(report["registry_audits"]["auction_enrichments"]["visible_count"], 2)
        self.assertEqual(report["summary"]["raw_missing_fields"]["currency"], 2)
        self.assertEqual(report["summary"]["effective_missing_fields"].get("currency", 0), 0)
        self.assertEqual(report["summary"]["counts"]["enriched_rows"], 2)
        self.assertEqual(report["summary"]["counts"]["usd_eligible"], 1)
        self.assertNotIn("currency_missing", self.codes(report))
        self.assertEqual(self.codes(report), {"fx_unresolved"})
        self.assertEqual({row["currency"] for row in report["summary"]["native_statistics"]}, {"USD", "TWD"})
        self.assertEqual(self.con.execute("SELECT * FROM raw_lots ORDER BY id").fetchall(), raw_before)
        self.assertEqual(self.con.execute("SELECT * FROM normalized_lots ORDER BY normalized_id").fetchall(), normalized_before)
        self.con.execute("DELETE FROM auction_enrichment_evidence WHERE record_id=?", ("currency-" + usd["normalized_id"],))
        self.con.commit()
        invalid = self.audit(report)
        self.assertIn("registry_evidence_invalid", self.codes(invalid))
        self.assertIn("currency_missing", self.codes(invalid))
        self.assertEqual(invalid["summary"]["counts"]["enriched_rows"], 1)

    def test_expected_enrichment_is_audited_before_its_optional_tables_exist(self):
        original = self.normalized(currency=None, price_usd=None)
        self.manifest(self.enrichments, self.enrichment(original))
        self.con.executescript("DROP TABLE auction_enrichment_fx; DROP TABLE auction_enrichment_evidence; "
                               "DROP TABLE auction_enrichment_registry;")
        report = self.audit()
        enrichment = report["registry_audits"]["auction_enrichments"]
        self.assertEqual(enrichment["record_count"], 1)
        self.assertEqual(enrichment["registered_count"], 0)
        self.assertEqual(enrichment["conflicts"], [])
        self.assertIn("registry_record_missing", self.codes(report))
        self.assertIn("currency_missing", self.codes(report))
        self.assertEqual(report["exit_code"], 1)

    def test_absent_optional_review_queue_is_not_an_audit_failure(self):
        self.normalized()
        report = self.audit()
        self.assertEqual(report["summary"]["pending_review_count"], 0)
        self.assertEqual(report["summary"]["audit_warning_count"], 0)
        self.assertFalse(report["review_queue"]["present"])
        self.assertTrue(report["review_queue"]["valid"])
        self.assertEqual(report["review_queue"]["records"], [])
        self.assertEqual(report["exit_code"], 0)

    def test_review_queue_is_informational_read_only_and_never_ingested_despite_larger_artist_maximum(self):
        candidate = self.review_record()
        self.normalized(artist_key=candidate["artist_key"], artist_raw="Yoshitomo Nara",
                        price_native=999999999, price_usd=999999999)
        before_queue = self.audit()
        self.manifest(self.review_queue, candidate)
        original_input = self.review_queue.read_bytes()
        inputs = {table: self.con.execute("SELECT * FROM " + table).fetchall() for table in ("raw_lots",) + C.STORES}
        changes = self.con.total_changes
        self.con.execute("PRAGMA query_only=ON")
        initial = self.audit(before_queue)
        self.assertEqual(self.con.total_changes, changes)
        for table, expected in inputs.items():
            self.assertEqual(self.con.execute("SELECT * FROM " + table).fetchall(), expected)
        self.assertEqual(self.review_queue.read_bytes(), original_input)
        self.assertEqual(initial["summary"]["pending_review_count"], 1)
        self.assertEqual(initial["summary"]["registry_failure_count"], 0)
        self.assertEqual(initial["summary"]["new_actionable_count"], 0)
        self.assertEqual(initial["delta"]["counts"]["new"], 1)
        self.assertEqual(initial["exit_code"], 0)
        issue = initial["issues"][0]
        self.assertEqual(issue["id"], "review_queue:" + candidate["record_id"] + "#evidence_pending")
        self.assertFalse(issue["actionable"])
        repeated = self.audit(initial)
        self.assertEqual(repeated["delta"]["counts"], dict(existing=0, new=0, resolved=0, persistent=1))
        self.assertEqual(repeated["review_queue"]["records"][0]["price_basis"], None)
        self.assertEqual(repeated["review_queue"]["records"][0]["review_status"], "pending")

    def test_valid_registered_event_with_a_different_record_id_does_not_resolve_review(self):
        record = self.record(record_id="different-registered-id")
        candidate = self.review_record(record, record_id="pending-review-id")
        self.manifest(self.review_queue, candidate)
        self.manifest(self.registry, record)
        R.apply_records(self.con, None)
        report = self.audit()
        self.assertEqual(report["registry_audits"]["auction_records"]["visible_count"], 1)
        self.assertEqual(report["summary"]["registry_failure_count"], 0)
        self.assertEqual(report["summary"]["pending_review_count"], 1)
        self.assertIn("evidence_pending", self.codes(report))

    def test_only_same_fully_valid_registered_record_id_resolves_review(self):
        record = self.record()
        candidate = self.review_record(record)
        self.manifest(self.review_queue, candidate)
        self.normalized()
        initial = self.audit()
        self.manifest(self.registry, record)
        unregistered = self.audit(initial)
        self.assertEqual(unregistered["summary"]["pending_review_count"], 1)
        self.assertIn("evidence_pending", self.codes(unregistered))
        R.apply_records(self.con, None)
        registered = self.audit(unregistered)
        self.assertEqual(registered["summary"]["pending_review_count"], 0)
        self.assertEqual(registered["review_queue"]["resolved_count"], 1)
        self.assertEqual(registered["review_queue"]["records"][0]["review_status"], "resolved")
        self.assertNotIn("evidence_pending", self.codes(registered))
        resolved_codes = {issue["code"] for issue in registered["delta"]["resolved"]}
        self.assertIn("evidence_pending", resolved_codes)
        self.review_queue.unlink()
        self.con.execute("DELETE FROM auction_record_evidence")
        self.con.commit()
        invalid = self.audit(registered)
        self.assertEqual(invalid["summary"]["pending_review_count"], 1)
        self.assertIn("evidence_pending", self.codes(invalid))
        self.assertEqual(invalid["exit_code"], 1)

    def test_full_queue_artifact_keeps_known_gaps_pending_if_optional_input_disappears(self):
        candidate = self.review_record()
        self.manifest(self.review_queue, candidate)
        self.normalized()
        initial = self.audit()
        out_dir = self.root / "queue-reports"
        C.write_report(initial, out_dir)
        receipt = json.loads((out_dir / "latest.json").read_text(encoding="utf-8"))
        full_queue = json.loads((out_dir / receipt["artifacts"]["review_queue"]).read_text(encoding="utf-8"))
        self.assertEqual(full_queue["records"][0]["evidence"], candidate["evidence"])
        self.assertEqual(full_queue["records"][0]["price_native"], 195696000)
        self.assertIsNone(full_queue["records"][0]["price_basis"])
        self.review_queue.unlink()
        absent = self.audit(out_dir / "latest.json")
        self.assertEqual(absent["summary"]["pending_review_count"], 1)
        self.assertEqual(absent["delta"]["counts"], dict(existing=0, new=0, resolved=0, persistent=1))
        self.assertTrue(absent["review_queue"]["records"][0]["carried_from_baseline"])
        self.assertEqual(absent["exit_code"], 0)
        self.manifest(self.review_queue)
        removed = self.audit(absent)
        self.assertEqual(removed["summary"]["pending_review_count"], 1)
        self.assertEqual(removed["delta"]["counts"]["resolved"], 0)

    def test_invalid_review_queue_is_explicit_persisted_failure_without_hiding_prior_gaps(self):
        candidate = self.review_record()
        self.manifest(self.review_queue, candidate)
        self.normalized()
        initial = self.audit()
        bad_evidence = dict(candidate, evidence=[dict(candidate["evidence"][0], sha256="0" * 64)])
        missing = dict(candidate)
        del missing["currency"]
        invalid_inputs = ["not json", "[]", json.dumps(dict(version=True, records=[])),
                          json.dumps(dict(version=1, records=[missing])),
                          json.dumps(dict(version=1, records=[candidate, candidate])),
                          json.dumps(dict(version=1, records=[bad_evidence])),
                          json.dumps(dict(version=1, records=[dict(candidate, price_basis="hammer_plus_premium")])),
                          json.dumps(dict(version=1, records=[dict(candidate, price_native=float("inf"))]))]
        for text in invalid_inputs:
            with self.subTest(input=text):
                self.review_queue.write_text(text, encoding="utf-8")
                invalid = self.audit(initial)
                self.assertEqual(invalid["summary"]["audit_warning_count"], 1)
                self.assertEqual(invalid["summary"]["registry_failure_count"], 0)
                self.assertEqual(invalid["summary"]["pending_review_count"], 1)
                self.assertEqual(invalid["review_queue"]["invalid_input_text"], text)
                self.assertIn("review_queue_invalid", self.codes(invalid))
                self.assertEqual(invalid["delta"]["counts"]["resolved"], 0)
                self.assertEqual(invalid["exit_code"], 1)
        repeat = self.audit(invalid)
        self.assertEqual(repeat["delta"]["counts"]["new"], 0)
        self.assertEqual(repeat["exit_code"], 1)
        out_dir = self.root / "invalid-queue-reports"
        C.write_report(repeat, out_dir)
        receipt = json.loads((out_dir / "latest.json").read_text(encoding="utf-8"))
        artifact = json.loads((out_dir / receipt["artifacts"]["review_queue"]).read_text(encoding="utf-8"))
        self.assertEqual(artifact["invalid_input_text"], invalid_inputs[-1])
        self.assertFalse(artifact["valid"])
        self.manifest(self.review_queue, candidate)
        repaired = self.audit(repeat)
        self.assertEqual(repaired["summary"]["pending_review_count"], 1)
        self.assertEqual(repaired["summary"]["audit_warning_count"], 0)
        self.assertEqual({issue["code"] for issue in repaired["delta"]["resolved"]}, {"review_queue_invalid"})
        self.assertEqual(repaired["exit_code"], 0)

    def test_read_only_audit_keeps_schema_inputs_and_connection_state_unchanged(self):
        self.normalized()
        self.harvested()
        self.korean()
        before = {table: self.con.execute("SELECT * FROM " + table).fetchall()
                  for table in ("raw_lots",) + C.STORES}
        schema = self.con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
        changes = self.con.total_changes
        self.con.execute("PRAGMA query_only=ON")
        self.assertFalse(self.con.in_transaction)
        self.audit()
        self.assertFalse(self.con.in_transaction)
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.con.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall(), schema)
        for table, rows in before.items():
            self.assertEqual(self.con.execute("SELECT * FROM " + table).fetchall(), rows)

    def test_malformed_dates_are_reported_and_malformed_asof_or_baseline_is_rejected(self):
        for index, value in enumerate(("2026-02-30", "2026-2-01", "0000-01-01", "2026-11-20T00:00:00Z")):
            self.normalized(normalized_id="invalid-" + str(index), sale_date=value)
        self.normalized(normalized_id="missing", sale_date="")
        self.normalized(normalized_id="future", sale_date="2026-11-28")
        report = self.audit()
        self.assertEqual(report["summary"]["issue_counts"]["sale_date_invalid"], 4)
        self.assertEqual(report["summary"]["issue_counts"]["sale_date_missing"], 1)
        self.assertEqual(report["summary"]["issue_counts"]["sale_date_future"], 1)
        self.assertEqual(report["summary"]["counts"]["usd_eligible"], 0)
        for value in ("2026-02-30", "2026-2-01", "not-a-date", ""):
            with self.subTest(asof=value), self.assertRaisesRegex(ValueError, "as_of"):
                C.audit(self.con, value)
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.audit(dict(version=1, issues=[]))
        broken = self.root / "broken-baseline.json"
        broken.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "baseline"):
            self.audit(broken)

    def test_cli_persists_complete_jsonl_and_timestamped_latest_baselines_with_ro_sqlite(self):
        self.normalized(currency=None, price_usd=None)
        output_dir = self.root / "reports"
        args = ["--db", str(self.db), "--asof", "2026-11-27", "--out-dir", str(output_dir)]
        original_connect = sqlite3.connect
        database_before = self.db.read_bytes()
        calls = []

        def read_only_connect(database, **kwargs):
            calls.append((database, kwargs))
            self.assertTrue(database.endswith("?mode=ro"))
            self.assertTrue(kwargs["uri"])
            return original_connect(database, **kwargs)

        output = io.StringIO()
        with patch.object(C.sqlite3, "connect", side_effect=read_only_connect), contextlib.redirect_stdout(output):
            self.assertEqual(C.main(args), 0)
        first = json.loads(output.getvalue())
        self.assertLess(len(output.getvalue()), 1500)
        receipt = json.loads((output_dir / "latest.json").read_text(encoding="utf-8"))
        self.assertTrue(receipt["baseline_initial"])
        self.assertTrue(Path(first["receipt"]).exists())
        with (output_dir / receipt["artifacts"]["artist_keys"]).open(encoding="utf-8") as rows:
            groups = [json.loads(line) for line in rows]
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["raw_missing_fields"]["currency"], 1)
        followup = C.audit(self.con, "2026-11-27", output_dir / "latest.json")
        self.assertEqual(followup["delta"]["counts"]["persistent"], 1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(C.main(args), 0)
        self.assertTrue(Path(first["receipt"]).exists())
        self.assertEqual(self.db.read_bytes(), database_before)
        self.assertEqual(len(calls), 1)
        self.normalized(price_native=None, price_usd=None)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(C.main(args), 1)
        latest = json.loads((output_dir / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["summary"]["new_actionable_count"], 1)
        with (output_dir / latest["artifacts"]["delta"]).open(encoding="utf-8") as rows:
            delta = [json.loads(line) for line in rows]
        self.assertCountEqual([row["state"] for row in delta], ["new", "persistent"])
        # A malformed prior baseline must not silently reset the alert history.
        (output_dir / "latest.json").write_text("not json", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(C.main(args), 2)


if __name__ == "__main__":
    unittest.main()
