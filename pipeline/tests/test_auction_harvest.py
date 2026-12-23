import sqlite3
import tempfile
import unittest
from pathlib import Path

from artrend_mag import auction_harvest as H
from artrend_mag.auction_kr import SCHEMA as KR_SCHEMA
from artrend_mag.auctions import lot


def fx_con():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE fx_rates (rate_date TEXT, base TEXT, quote TEXT, rate REAL, source_id TEXT)")
    con.executemany("INSERT INTO fx_rates VALUES (?,?,?,?,'ecb_fx')", [
        ("2026-11-13", "EUR", "USD", 1.10), ("2026-11-13", "EUR", "GBP", 0.88), ("2026-11-16", "EUR", "USD", 1.20)])
    return con


class FxTest(unittest.TestCase):
    def test_uses_latest_rate_on_or_before_the_sale_day(self):
        fx = H.Fx(fx_con())
        usd, day = fx.usd(880, "GBP", "2026-11-15")  # Saturday: Friday's rates
        self.assertAlmostEqual(usd, 1100.0)
        self.assertEqual(day, "2026-11-13")
        self.assertAlmostEqual(fx.usd(100, "EUR", "2026-11-16")[0], 120.0)
        self.assertEqual(fx.usd(100, "CHF", "2026-11-16"), (None, None))
        self.assertEqual(fx.usd(100, "USD", "2026-01-01"), (None, None))
        self.assertEqual(fx.usd(100, "GBP", "2026-11-25"), (None, None))  # GBP rate 12 days old


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE normalized_lots (house TEXT, artist_raw TEXT, artist_key TEXT, sale_name TEXT, location TEXT, "
                         "title TEXT, lot_number TEXT, sale_date TEXT, currency TEXT, status TEXT, price_basis TEXT, price_native REAL, "
                         "price_usd REAL, price_comparability TEXT, normalized_id TEXT, fx_rate_date TEXT, fx_rate_source TEXT, "
                         "comparison_group TEXT, source_lot_id INTEGER, source_db_sha256 TEXT)")
        self.con.execute("INSERT INTO normalized_lots (house, sale_date, status, price_comparability) VALUES "
                         "('Bonhams', '2026-08-14', 'sold', 'comparable_within_basis')")
        self.con.executescript(KR_SCHEMA + H.SCHEMA)

    def row(self, **kw):
        base = dict(house="Bonhams", sale_id="1", sale_name="Modern Art", location="London, United Kingdom", sale_date="2026-11-13",
                    lot_number="1", artist="Lee Ufan (b. 1936)", title="From Line", currency="GBP", price=880.0,
                    price_basis="hammer", status="sold", url="u")
        base.update(kw)
        return lot(**base)

    def test_foreign_lots_get_usd_and_join_the_view_only_after_the_import(self):
        n, sold, sales = H.store_foreign(self.con, H.Fx(fx_con()), [
            self.row(), self.row(lot_number="2", status="unsold", price=None), self.row(lot_number="3", sale_date="2026-08-01")], "t")
        self.assertEqual((n, sold, sales), (3, 2, {"1"}))
        key, usd, comp = self.con.execute("SELECT artist_key, price_usd, price_comparability FROM harvested_lots WHERE lot_number='1'").fetchone()
        self.assertEqual(key, "lee ufan")
        self.assertAlmostEqual(usd, 1100.0)
        self.assertEqual(comp, "comparable_within_basis")
        # lot 3 predates the imported Bonhams record, so the view keeps the imported copy only
        self.assertEqual(self.con.execute("SELECT count(*) FROM lots_all WHERE house='Bonhams'").fetchone()[0], 3)
        self.assertEqual(H.latest(self.con, "Bonhams"), "2026-11-13")

    def test_korean_lots_land_in_kr_lots(self):
        H.store_korean(self.con, [self.row(house="서울옥션", currency="KRW", price=5e8, sale_name="제197회 미술품경매")])
        self.assertEqual(self.con.execute("SELECT house, price_krw, sold FROM kr_lots").fetchone(), ("서울옥션", 5e8, 1))
        self.assertEqual(H.latest(self.con, "서울옥션"), "2026-11-13")


class ConcurrentReaderTest(unittest.TestCase):
    def test_auction_commit_succeeds_while_reader_holds_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "auction.sqlite"
            writer = H.connect_writer(path)
            reader = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                writer.execute("CREATE TABLE records (value INTEGER)")
                writer.execute("INSERT INTO records VALUES (1)")
                writer.commit()
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT value FROM records").fetchone()[0], 1)
                writer.execute("PRAGMA busy_timeout=100")
                writer.execute("INSERT INTO records VALUES (2)")
                writer.commit()
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM records").fetchone()[0], 1)
                reader.rollback()
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM records").fetchone()[0], 2)
            finally:
                reader.close()
                writer.close()


if __name__ == "__main__":
    unittest.main()
