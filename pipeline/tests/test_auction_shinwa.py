import datetime as dt
import unittest

from artrend_mag.auctions import shinwa as M

INDEX = """<table class="tablepress"><tbody>
<tr><td class="column-1">9/12</td><td class="column-2"><a href="https://www.shinwa-auction.com/news/20260912/">近代美術 / コンテンポラリーアート</a></td>
<td class="column-3"><a href="https://www.shinwa-auction.com/wp-content/uploads/2026/09/20260912m_s.pdf">詳細版（ハンマープライス）</a> /
<a href="https://www.shinwa-auction.com/wp-content/uploads/2026/09/20260912m.pdf">日本語</a></td></tr>
<tr><td class="column-1">8/1</td><td class="column-2">no detail</td><td class="column-3"><a href="/x/20260801m.pdf">日本語</a></td></tr>
</tbody></table>"""

H = 595.0
# (x, y, text) as PyMuPDF reports the landscape detail PDF (real coordinates)
PAGE = [(362, 31, "2026年 9月 12日開催"), (231, 88, "落札率　87.5％"), (37, 115, "Lot"), (66, 115, "作家名"),
        (454, 115, "落札価額（ハンマープライス）"),
        (41, 129, "1"), (66, 129, "藪野 健"), (232, 129, "塔からみつめる"), (586, 129, "¥30,000"), (750, 129, "¥34,500"),
        (38, 142, "21"), (66, 142, "池田 満寿夫"), (232, 142, "抽象"), (610, 142, "¥0"), (774, 142, "¥0"),
        (38, 156, "29"), (66, 153, "松尾 敏男/雨宮 敬子/大津 英敏/"), (66, 161, "奥谷 博/島田 章三"), (232, 156, "花眼素心(5点組)"),
        (610, 156, "¥0"), (774, 156, "¥0"),
        (38, 169, "43"), (66, 169, "棟方 志功"), (232, 169, "扇面「いろは図」"), (580, 169, "¥150,000"), (745, 169, "¥172,500"),
        (400, 570, "1")]  # page number in the footer


class ShinwaTest(unittest.TestCase):
    def test_index_keeps_only_detail_pdfs(self):
        s = M.parse_index(INDEX)
        self.assertEqual(len(s), 1)
        self.assertEqual((s[0]["sale_id"], s[0]["date"], s[0]["page"]),
                         ("20260912m", dt.date(2026, 9, 12), "https://www.shinwa-auction.com/news/20260912/"))

    def test_rows_hammer_premium_and_wrapped_names(self):
        r = M.parse_rows([(H, PAGE)])
        self.assertEqual([(x["lot_number"], x["hammer"], x["premium"]) for x in r],
                         [("1", 30000.0, 34500.0), ("21", 0.0, 0.0), ("29", 0.0, 0.0), ("43", 150000.0, 172500.0)])
        self.assertEqual(r[2]["artist"], "松尾 敏男/雨宮 敬子/大津 英敏/奥谷 博/島田 章三")
        self.assertEqual((r[3]["artist"], r[3]["title"]), ("棟方 志功", "扇面「いろは図」"))

    def test_harvest(self):
        class F:
            def get(self, url, **kw):
                return type("R", (), {"text": INDEX, "content": b""})()
        orig = M.pdf_pages
        M.pdf_pages = lambda content: [(H, PAGE)]
        try:
            rows = list(M.harvest(F(), dt.date(2026, 9, 1), dt.date(2026, 9, 30)))
            self.assertEqual([(r["status"], r["price"]) for r in rows],
                             [("sold", 30000.0), ("unsold", None), ("unsold", None), ("sold", 150000.0)])
            self.assertTrue(all(r["price_basis"] == "hammer" and r["currency"] == "JPY" for r in rows))
            self.assertEqual((rows[0]["sale_sold_n"], rows[0]["sale_offered_n"]), (2, 4))
            self.assertEqual(list(M.harvest(F(), dt.date(2026, 9, 1), dt.date(2026, 9, 30), frozenset({"20260912m"}))), [])
            self.assertEqual(list(M.harvest(F(), dt.date(2026, 10, 1), dt.date(2026, 11, 19))), [])
        finally:
            M.pdf_pages = orig


if __name__ == "__main__":
    unittest.main()
