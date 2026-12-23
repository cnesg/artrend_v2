import unittest
import sqlite3
import re

from artrend_mag import auction_kr, market


class MarketNewsTest(unittest.TestCase):
    def test_prices_in_each_language(self):
        fx = {"KRW": 1.0, "USD": 1400.0}
        self.assertEqual(market.parse_price("김환기 점화 28억부터 경매", fx)["krw"], 28e8)
        self.assertEqual(market.parse_price("Van Gogh sells for $180m", fx)["krw"], 180e6 * 1400)
        self.assertIsNone(market.parse_price("응찰 2만2천원에 2주간", fx))

    def test_company_accounts_and_targets_are_not_sales_disputes_are_flagged(self):
        self.assertIsNone(market.kind_of("서울옥션, 3분기 영업이익 2억원…흑자전환"))
        self.assertEqual(market.kind_of("2400억 고흐 그림 놓고 공방…소더비 18일 뉴욕 경매"), "경매 쟁점")
        self.assertEqual(market.kind_of("Sotheby's auction of $180m Van Gogh challenged over claims"), "경매 쟁점")
        out = market.reported([dict(title="서울옥션, 3Q 누적 낙찰총액 773억…연간 1000억 돌파 가시권", date="2026-11-11")], {"KRW": 1.0})
        self.assertEqual((out[0]["kind"], out[0]["price"]), ("낙찰 결과", "773억"))
        self.assertIsNone(market.parse_price("1000점 '옥션쇼' 연다…연간 낙찰총액 1000억원 돌파 시동", {"KRW": 1.0}))

    def test_announced_sale_shows_its_leading_figure(self):
        rows = [dict(title="케이옥션 11월 경매 126억 규모…나라·김창열 대작 맞붙는다", n_outlets=2, date="2026-11-13"),
                dict(title="김환기의 미공개 점화…서울옥션 28억부터 경매", n_outlets=1, date="2026-11-11")]
        out = market.reported(rows, {"KRW": 1.0})
        self.assertEqual([(r["kind"], r["price"]) for r in out], [("경매 예정", "126억"), ("경매 예정", "28억")])

    def test_broken_estimate_band_is_ignored(self):
        self.assertIsNone(market._vs(2.7e9, 1.6e9, 1))
        self.assertEqual(market._vs(2.7e9, 1.6e9, 2.4e9), "추정가 상단 초과")

    def test_collection_news_skips_collection_shows(self):
        rows = [dict(title="정부미술은행 신규 소장품에 남원 작가 5점 선정", date="2026-11-10"),
                dict(title="대림미술관 30주년 소장품전, 피카소·백남준 공개", date="2026-11-16"),
                dict(title="시립미술관 작품 구입가격 비공개 논란", date="2026-11-09")]
        self.assertEqual(len(market.acquisitions_news(rows)), 2)

    def test_art_sales_and_art_lots(self):
        self.assertTrue(market.art_sale("Modern British and Irish Art"))
        self.assertTrue(market.art_sale("北京保利古代书画第三期线上拍卖会"))
        self.assertFalse(market.art_sale("Travel & Exploration: including the Antarctic"))
        self.assertFalse(market.art_sale("Poly-Online2026年8月重要机构——贵州茅台酒拍卖会"))
        self.assertEqual(market.attribute(None, "张大千 1899-1983 五亭山色图"), ("张大千", "五亭山色图"))
        self.assertIsNone(market.attribute(None, "天然满绿翡翠珠配钻石及红宝石项链"))
        self.assertIsNone(market.attribute("An Important Blue And White Jar", None))
        self.assertIsNone(market.attribute(None, "Gold Necklace"))

    def test_jewelry_and_bags_are_not_art(self):
        rows = [dict(title="불가리 '24캐럿 핑크 다이아'…196억원 낙찰", topic="시장·경매·아트페어", n_outlets=4, date="2026-11-12"),
                dict(title="김환기 '우주' 132억원 낙찰…서울옥션", topic="시장·경매·아트페어", n_outlets=4, date="2026-11-12")]
        out = market.reported(rows, {"KRW": 1.0})
        self.assertEqual([r["house"] for r in out], ["서울옥션"])
        self.assertEqual(out[0]["kind"], "낙찰 결과")


class ArtSaleNameTest(unittest.TestCase):
    def test_art_and_design_sale_is_an_art_sale(self):
        for name in ("Modern Art & Design", "Art + Design de la collection personnelle", "Contemporary Art & Design"):
            self.assertTrue(market.art_sale(name), name)

    def test_design_wine_and_watch_sales_are_not(self):
        for name in ("Essential Design", "Design Contemporain", "Paris Fine Watches", "Finest and Rarest Wines"):
            self.assertFalse(market.art_sale(name), name)


class AcquisitionNewsTest(unittest.TestCase):
    def test_same_place_and_count_a_week_apart_is_one_story(self):
        rows = [dict(title="남원 작가 작품 5점, '미술은행' 입점", date="2026-11-16", url="a"),
                dict(title="\"남원 작가 작품, 국가가 인정했다\"…정부미술은행 신규 소장품에 5점 선정", date="2026-11-10", url="b"),
                dict(title="여주시 작가 작품, 정부미술은행 2점 선정", date="2026-10-28", url="c")]
        got = market.acquisitions_news(rows)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0]["n_outlets"], 2)


class ArtistPriceBasisTest(unittest.TestCase):
    def test_gross_synonyms_share_sample_without_mixing_hammer_prices(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE lots_all (sale_date,price_usd,house,title,price_basis,artist_key,status,price_comparability)")
        con.executemany("INSERT INTO lots_all VALUES ('2026-01-01',?,'House',?,?,'artist','sold','comparable_within_basis')",
                        [(20, "A", "hammer_plus_premium"), (30, "B", "hammer_plus_premium"),
                         (90, "C", "premium"), (1000, "D", "hammer")])
        reader = market.AuctionRecords.__new__(market.AuctionRecords)
        reader.con = con
        result = reader.artist(["Artist"])
        self.assertEqual((result["n"], result["median_usd"], result["max_usd"]), (3, 30, 90))
        self.assertEqual(result["max_title"], "C")
        self.assertEqual(con.execute("SELECT price_basis FROM lots_all WHERE title='C'").fetchone()[0], "premium")


class AuctionLotExportTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)
        self.con.create_function("regexp", 2, lambda p, s: bool(re.search(p, s or "", re.I)))
        self.con.executescript("""
            CREATE TABLE lots_all (
                house, artist_raw, artist_key, sale_name, location, title, lot_number, sale_date,
                currency, status, price_basis, price_native, price_usd, price_comparability);
            CREATE TABLE normalized_lots AS SELECT *, NULL AS source_lot_id FROM lots_all WHERE 0;
            CREATE TABLE harvested_lots AS SELECT *, NULL AS sale_id, NULL AS medium,
                NULL AS est_low, NULL AS est_high, NULL AS url FROM lots_all WHERE 0;
            CREATE TABLE raw_lots (id INTEGER, est_low, est_high, lot_url);
        """)
        self.reader = market.AuctionRecords.__new__(market.AuctionRecords)
        self.reader.con = self.con
        self.reader.latest = self.reader.latest_public = "2026-12-16"
        self.n = 0

    def insert(self, table, record):
        self.con.execute(f"INSERT INTO {table} ({','.join(record)}) VALUES ({','.join('?' for _ in record)})", tuple(record.values()))

    def add_lot(self, store="harvested_lots", catalog=None, **updates):
        self.n += 1
        record = dict(house="House", artist_raw="LEE UFAN", artist_key="lee ufan", sale_name="Modern Art",
                      location="New York", title=f"Work {self.n}", lot_number=str(self.n), sale_date="2026-12-16",
                      currency="USD", status="sold", price_basis="hammer", price_native=100, price_usd=100,
                      price_comparability="comparable_within_basis")
        record.update(updates)
        self.insert("lots_all", record)
        catalog = catalog or {}
        if store == "normalized_lots":
            self.insert(store, dict(record, source_lot_id=self.n))
            self.insert("raw_lots", dict(id=self.n, est_low=catalog.get("est_low"), est_high=catalog.get("est_high"),
                                         lot_url=catalog.get("url")))
        else:
            self.insert(store, dict(record, sale_id=str(self.n), medium=catalog.get("medium"),
                                    est_low=catalog.get("est_low"), est_high=catalog.get("est_high"), url=catalog.get("url")))
        return record

    def test_normalized_lot_preserves_original_provenance_without_reconstructing_dimensions(self):
        title = "A long original catalogue title " * 3 + "20 x 30 cm"
        record = self.add_lot("normalized_lots", title=title, lot_number=0, currency="GBP", price_native=123.45, price_basis="premium",
                              catalog=dict(est_low=0, est_high=None, url="https://example.org/auction/1/lot/1"))
        # The public view may carry a verified currency overlay while the original remains missing it.
        self.con.execute("UPDATE normalized_lots SET currency=NULL")
        lot = self.reader.lots("AMERICAS")[0]
        self.assertEqual((lot["artist_raw"], lot["title_raw"]), (record["artist_raw"], title))
        self.assertEqual((lot["url"], lot["source"], lot["lot_number"]),
                         ("https://example.org/auction/1/lot/1", "House", 0))
        self.assertEqual((lot["currency"], lot["price_native"], lot["estimate"]), ("GBP", 123.45, [0, None]))
        self.assertEqual((lot["status"], lot["price_basis"], lot["basis"]), ("sold", "premium", "수수료 포함가"))
        self.assertEqual((lot["made"], lot["medium"], lot["size"]), (None, None, None))
        self.assertLessEqual(len(lot["title"]), 70)

    def test_distinct_lot_numbers_and_harvested_medium_survive_foreign_and_scene_exports(self):
        self.add_lot(title="Untitled", catalog=dict(medium="oil on canvas", est_low=10.25, est_high=20.75,
                                                    url="https://example.org/lot/1"))
        self.add_lot(title="Untitled", status="unsold", price_native=None, price_usd=None,
                     catalog=dict(url="https://example.org/lot/2"))
        self.add_lot(title="Untitled", catalog=dict(url="https://example.org/lot/3"))
        self.assertEqual({r["lot_number"] for r in self.reader.lots("AMERICAS")}, {"1", "3"})
        for rows in (self.reader.public_lots("AMERICAS"), self.reader.public_lots("KR", scene_only=True)):
            lots = {r["lot_number"]: r for r in rows}
            self.assertEqual(set(lots), {"1", "2", "3"})
            self.assertEqual((lots["1"]["medium"], lots["1"]["estimate"]), ("oil on canvas", [10.25, 20.75]))
            self.assertEqual((lots["2"]["status"], lots["2"]["url"]), ("unsold", "https://example.org/lot/2"))
        self.assertTrue(all(r["scene"] for r in self.reader.public_lots("KR", scene_only=True)))

    def test_status_and_basis_are_not_inferred_from_missing_zero_or_positive_prices(self):
        cases = [("sold", None, None), ("sold", 0, "hammer"), ("unsold", None, "unknown"),
                 ("bought_in", 0, "hammer"), ("withdrawn", 123, "premium"), ("unknown", 99, None),
                 (None, 77, None), ("undisclosed", None, None), ("not_shown", None, None), ("", None, "")]
        for status, price, basis in cases:
            self.add_lot(status=status, price_native=price, price_usd=0 if price == 0 else None, price_basis=basis,
                         catalog=dict(est_low=0, est_high=0))
        lots = {r["lot_number"]: r for r in self.reader.public_lots("AMERICAS")}
        self.assertEqual(len(lots), len(cases))
        for i, (status, price, basis) in enumerate(cases, 1):
            lot = lots[str(i)]
            self.assertEqual((lot["status"], lot["price_native"], lot["price_basis"]), (status or None, price, basis or None))
            self.assertEqual(lot["estimate"], [0, 0])
        self.assertIsNone(lots["1"]["price_native"])
        self.assertEqual((lots["2"]["price_native"], lots["2"]["price_usd"]), (0, 0))
        self.assertIsNone(lots["6"]["basis"])
        self.assertEqual(self.reader.lots("AMERICAS"), [])

    def test_ambiguous_or_mismatched_source_identity_does_not_attach_catalogue_data(self):
        record = self.add_lot(catalog=dict(medium="oil", url="https://example.org/first"))
        self.insert("harvested_lots", dict(record, sale_id="other-sale", medium="ink", est_low=5, est_high=9,
                                          url="https://example.org/other"))
        self.add_lot("normalized_lots", catalog=dict(url="https://example.org/normalized"))
        self.con.execute("UPDATE normalized_lots SET title='Different work'")
        lots = self.reader.public_lots("AMERICAS")
        self.assertEqual(len(lots), 2)
        for lot in lots:
            self.assertEqual((lot["medium"], lot["estimate"], lot["url"]), (None, None, None))

    def test_ambiguous_normalized_or_raw_identifiers_do_not_attach_original_url(self):
        record = self.add_lot("normalized_lots", catalog=dict(url="https://example.org/first"))
        self.insert("normalized_lots", dict(record, source_lot_id=999))
        self.insert("raw_lots", dict(id=999, est_low=1, est_high=2, lot_url="https://example.org/other"))
        self.add_lot("normalized_lots", catalog=dict(url="https://example.org/second"))
        self.insert("raw_lots", dict(id=2, est_low=3, est_high=4, lot_url="https://example.org/duplicate-id"))
        self.assertTrue(all(lot["url"] is None for lot in self.reader.lots("AMERICAS")))

    def test_public_sample_is_bounded_recent_and_includes_non_sold_without_affecting_summaries(self):
        for i in range(10):
            self.add_lot(price_native=100 + i, price_usd=100 + i)
        for i in range(2):
            self.add_lot(status="unsold", price_native=None, price_usd=None, sale_date="2026-12-15")
        self.add_lot(status="unsold", sale_date="2026-08-17", title="Outside recent window")
        sales, artist = self.reader.sales("AMERICAS"), self.reader.artist(["Lee Ufan"])
        rows = self.reader.public_lots("AMERICAS", limit=4)
        self.assertEqual((len(rows), sum(r["status"] == "unsold" for r in rows)), (4, 2))
        self.assertEqual([r["date"] for r in rows], sorted((r["date"] for r in rows), reverse=True))
        self.assertEqual(len(self.reader.public_lots("AMERICAS", limit=8)), 8)
        self.assertEqual(self.reader.public_lots("AMERICAS", limit=0), [])
        self.assertEqual(self.reader.public_lots("AMERICAS", limit=-1), [])
        self.assertEqual(self.reader.lots("AMERICAS", limit=1)[0]["price_usd"], 109)
        self.assertEqual((self.reader.sales("AMERICAS"), self.reader.artist(["Lee Ufan"])), (sales, artist))
        self.assertEqual((sales[0]["offered"], sales[0]["sold"], sales[0]["total_usd"]), (12, 10, 1045))

    def test_scene_window_and_public_records_do_not_require_any_sold_lots(self):
        self.add_lot(status="unknown", price_native=None, price_usd=None, sale_date="2026-01-15")
        self.add_lot(status="unknown", price_native=None, price_usd=None, location="London", artist_key="other artist")
        self.reader.latest = None
        self.assertEqual(self.reader.lots("AMERICAS"), [])
        self.assertEqual(self.reader.sales("AMERICAS"), [])
        self.assertEqual(self.reader.public_lots("AMERICAS"), [])
        rows = self.reader.public_lots("KR", scene_only=True)
        self.assertEqual((len(rows), rows[0]["status"], rows[0]["price_native"]), (1, "unknown", None))


class KoreanLotExportTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)
        self.con.executescript(auction_kr.SCHEMA)
        self.reader = market.KoreanRecords.__new__(market.KoreanRecords)
        self.reader.con = self.con
        self.n = 0

    def add_lot(self, **updates):
        self.n += 1
        record = dict(house="서울옥션", sale_name="Modern Art", sale_date="2026-12-16", lot_number=str(self.n),
                      artist="이우환", title=f"Work {self.n}", price_krw=100.25, sold=1,
                      source_file="/private/PRIVATE_SOURCE_FILE.csv", source_sha256="a" * 64)
        record.update(updates)
        self.con.execute(f"INSERT INTO kr_lots ({','.join(record)}) VALUES ({','.join('?' for _ in record)})", tuple(record.values()))
        return record

    def test_physical_fields_native_amount_and_public_source_are_preserved(self):
        title = "긴 작품명 " * 30
        self.add_lot(title=title, made="1978", medium="oil on canvas", size="40 × 50 cm", estimate_low_krw=10.5,
                     estimate_high_krw=20.75, house_url="https://www.seoulauction.com")
        for rows in (self.reader.lots(), self.reader.public_lots()):
            lot = rows[0]
            self.assertEqual((lot["made"], lot["medium"], lot["size"]), ("1978", "oil on canvas", "40 × 50 cm"))
            self.assertEqual((lot["currency"], lot["price_native"], lot["price_krw"]), ("KRW", 100.25, 100))
            self.assertEqual((lot["estimate"], lot["price_basis"], lot["basis"]), ([10.5, 20.75], "hammer", "낙찰가(수수료 제외)"))
            self.assertEqual((lot["status"], lot["source"], lot["lot_number"]), ("sold", "서울옥션", "1"))
            self.assertEqual((lot["artist_raw"], lot["title_raw"], lot["url"]), ("이우환", title, "https://www.seoulauction.com"))
            self.assertIsNone(lot["location"])
            self.assertNotIn("PRIVATE_SOURCE_FILE", str(lot))
            self.assertNotIn("source_sha256", lot)

    def test_false_sold_flag_is_not_invented_unsold_or_undisclosed_status(self):
        cases = [(1, None), (1, 0), (0, None), (0, 0), (0, 999)]
        for sold, price in cases:
            self.add_lot(sold=sold, price_krw=price, estimate_low_krw=0, estimate_high_krw=None,
                         made="", medium="", size="", house_url="")
        lots = {r["lot_number"]: r for r in self.reader.public_lots()}
        self.assertEqual(len(lots), len(cases))
        for i, (sold, price) in enumerate(cases, 1):
            lot = lots[str(i)]
            self.assertEqual((lot["status"], lot["price_native"]), ("sold" if sold else "not_sold", price))
            self.assertEqual(lot["estimate"], [0, None])
            self.assertIsNone(lot["vs_estimate"])
            self.assertEqual((lot["made"], lot["medium"], lot["size"], lot["url"]), (None, None, None, None))
        self.assertIsNone(lots["1"]["price_krw"])
        self.assertEqual(lots["2"]["price_krw"], 0)
        self.assertEqual(self.reader.lots(), [])

    def test_invalid_and_partial_estimate_bands_are_preserved_without_comparison(self):
        self.add_lot(estimate_low_krw=200, estimate_high_krw=1)
        self.add_lot(estimate_low_krw=None, estimate_high_krw=0)
        lots = {r["lot_number"]: r for r in self.reader.public_lots()}
        self.assertEqual(lots["1"]["estimate"], [200, 1])
        self.assertEqual(lots["2"]["estimate"], [None, 0])
        self.assertTrue(all(lot["vs_estimate"] is None for lot in lots.values()))

    def test_public_sample_is_bounded_excludes_old_records_and_does_not_change_sales(self):
        for _ in range(4):
            self.add_lot()
        for _ in range(2):
            self.add_lot(sold=0, price_krw=None, sale_date="2026-12-15")
        self.add_lot(sold=0, price_krw=None, sale_date="2026-08-17")
        before = self.reader.sales()
        lots = self.reader.public_lots(limit=4)
        self.assertEqual((len(lots), sum(lot["status"] == "not_sold" for lot in lots)), (4, 2))
        self.assertTrue(all(lot["date"] >= "2026-08-18" for lot in lots))
        self.assertEqual(len(self.reader.public_lots(limit=6)), 6)
        self.assertEqual(self.reader.public_lots(limit=0), [])
        self.assertEqual(self.reader.public_lots(limit=-1), [])
        self.assertEqual(self.reader.sales(), before)
        self.assertTrue(all(lot["status"] == "sold" for lot in self.reader.lots()))


if __name__ == "__main__":
    unittest.main()
