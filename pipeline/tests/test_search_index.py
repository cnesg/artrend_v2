import unittest
import json
import sqlite3
import tempfile
from pathlib import Path

from artrend_mag import search_index as S


class SearchDocsTest(unittest.TestCase):
    def test_one_item_on_two_editions_is_one_doc_listing_both(self):
        story = dict(title="Restitution Claim on $180M Van Gogh", url="https://x/1", date="2026-11-16", topic="시장·경매·아트페어")
        pages = {"AMERICAS": dict(slug="americas", news_week=[story]), "EUROPE": dict(slug="europe", news_week=[story])}
        docs = S._docs(pages)
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0][0], "뉴스")
        self.assertEqual(docs[0][6], "AMERICAS,EUROPE")

    def test_rookies_shows_and_sales_are_searchable(self):
        page = dict(slug="kr",
                    rookie=dict(people=[dict(name="이영호", status="주목할 신진", award="제27회 단원미술제", points=["첫 개인전"])], awards=[]),
                    exhibitions=dict(opened=[dict(title="기억의 빛 속으로", venue="헤레디움", city="Daejeon", start="2026-08-30",
                                                  end="2027-02-28", artists=["시오타 치하루"], url="https://h")]),
                    market=dict(kr_sales=[dict(house="서울옥션", sale="제195회 미술품 경매", end="2026-09-22", sold=80, offered=90,
                                               total_krw=5_000_000_000, top=dict(artist="야요이 쿠사마", title="Pumpkin"))]))
        docs = {d[0]: d for d in S._docs({"KR": page})}
        self.assertEqual(docs["신진"][1], "이영호")
        self.assertIn("시오타 치하루", docs["전시"][7])
        self.assertIn("헤레디움", docs["전시"][2])
        self.assertIn("낙찰총액 5,000,000,000원", docs["경매 결과"][2])
        self.assertIn("야요이 쿠사마", docs["경매 결과"][7])


class HistoricalLotSearchTest(unittest.TestCase):
    def test_korean_hockney_queries_include_foreign_results_without_entity_merging(self):
        con = sqlite3.connect(":memory:")
        con.executescript("CREATE TABLE aliases(entity_id,name); CREATE TABLE entities(entity_id,entity_type);")
        aliases = S._aliases(con, [["David Hockney"]])
        self.assertIn("david hockney", aliases["호크니"])
        self.assertIn("david hockney", aliases["데이비드호크니"])
        self.assertIn("pablo picasso", aliases["피카소"])
        self.assertIn("gerhard richter", aliases["게르하르트리히터"])
        self.assertEqual(aliases["바스키아"], ["jean-michel basquiat", "jeanmichel basquiat"])
        self.assertEqual(con.execute("SELECT count(*) FROM entities").fetchone()[0], 0)
        con.close()

    def test_verified_historical_result_survives_age_filter_without_other_old_lots(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "auction.sqlite"
            con = sqlite3.connect(path)
            con.executescript("""
                CREATE TABLE lots_all (artist_raw,title,house,sale_date,price_native,currency,price_usd,
                  price_basis,location,sale_name,status,price_comparability,lot_number,artist_key);
                CREATE TABLE auction_record_registry (house,lot_number,record_json);
                CREATE TABLE auction_enrichment_registry
                  (house,sale_date,lot_number,artist_key,title,currency_after,price_native);
            """)
            for title, date, number in (("Verified work", "2018-11-15", "9 C"),
                                        ("Other old work", "2017-01-01", "10"),
                                        ("Recent work", "2026-11-20", "11"),
                                        ("Verified currency", "2020-12-07", "12"),
                                        ("Conflicting currency", "2020-12-07", "13")):
                con.execute("INSERT INTO lots_all VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            ("David Hockney", title, "Christie's", date, 90312500, "USD", 90312500,
                             "hammer_plus_premium", "New York", "Contemporary Art Evening Sale", "sold",
                             "comparable_within_basis", number, "david hockney"))
            con.execute("INSERT INTO auction_record_registry VALUES (?,?,?)", (
                "Christie's", "9C", json.dumps({"sale_date": "2018-11-15",
                    "artist_key": "david hockney", "title": "Verified work"})))
            con.executemany("INSERT INTO auction_enrichment_registry VALUES (?,?,?,?,?,?,?)", [
                ("Christie's", "2020-12-07", "12", "david hockney", "Verified currency", "USD", 90312500),
                ("Christie's", "2020-12-07", "13", "david hockney", "Conflicting currency", "GBP", 90312500),
            ])
            con.execute("UPDATE lots_all SET price_basis=NULL WHERE title='Recent work'")
            con.commit(); con.close()
            rows = S._lots(path)
            self.assertEqual({r[1] for r in rows}, {"Verified work", "Recent work", "Verified currency"})
            self.assertEqual(sum(r[1] == "Verified work" for r in rows), 1)
            self.assertEqual(next(r[7] for r in rows if r[1] == "Recent work"), "U")
            self.assertEqual(next(r[7] for r in rows if r[1] == "Verified work"), "P")


if __name__ == "__main__":
    unittest.main()
