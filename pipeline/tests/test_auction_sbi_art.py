import datetime as dt
import unittest

from artrend_mag.auctions import sbi_art as M

RESULTS = """
<div class="rac-list-item"><div class="rac-li-head">2026</div>
<div class="rac-li-body"><div class="rac-li-child rac-li-date">
<p class="rac-li-date-md"><span>24 - 								25</span> <span>October</span></p><p class="rac-li-date-y">2026</p></div>
<div class="rac-li-child rac-li-info"><div class="rac-li-info-head"><h3>Modern and Contemporary Art</h3></div></div>
<div class="rac-li-child rac-li-link"><a href="https://www.sbiartauction.co.jp/results/catalogue/143" class="h__link">x</a></div></div>
<div class="rac-li-body"><div class="rac-li-child rac-li-date">
<p class="rac-li-date-md"><span>								30</span> <span>May</span></p><p class="rac-li-date-y">2026</p></div>
<div class="rac-li-child rac-li-info"><div class="rac-li-info-head"><h3>A Passage</h3></div></div>
<div class="rac-li-child rac-li-link"><a href="https://www.sbiartauction.co.jp/results/catalogue/140">x</a></div></div></div>
"""


def lot_html(n, aname, aname_en, title, price, cur):
    return """<div id="lot%d" class="lal-list_body_display" href="https://www.sbiartauction.co.jp/results/detail/143/%d">
<div class="lal-head"><p class="lal-head-num">LOT %03d</p></div>
<div class="lal-info"><a><h4 class="lal-info_Aname">%s<h4><p class="lal-info_Wname">
   %s	 </p></a></div>
<div class="lal-price"><a><p class="lal-price-head">落札価格</p><div class="lal-price-inner">
<span class="lal-price-num">%s</span><span class="lal-price-currency">%s</span></div></a></div>
<input type="hidden" name="auth_nm" value="%s"><input type="hidden" name="auth_nm_en" value="%s"></div>""" % (
        n, n, n, aname, title, price, cur, aname, aname_en)


CATALOGUE = ("<html><body>" + lot_html(1, "菅井　汲", "SUGAI Kumi", "日曜日の朝", "1,667,500", "JPY")
             + lot_html(2, "菅井　汲", "SUGAI Kumi", "Composition", "", "") + lot_html(45, "マルク・シャガール", "", "おとぎの国", "655,500", "JPY")
             + "</body></html>")


class Fake:
    def __init__(self):
        self.urls = []

    def get(self, url, **kw):
        self.urls.append(url)
        return type("R", (), {"text": RESULTS if url.endswith("/results/") else CATALOGUE})()


class SbiArtTest(unittest.TestCase):
    def test_sales_use_last_day_of_range(self):
        s = M.parse_sales(RESULTS)
        self.assertEqual([(x["sale_id"], x["date"], x["name"]) for x in s],
                         [("143", dt.date(2026, 10, 25), "Modern and Contemporary Art"), ("140", dt.date(2026, 5, 30), "A Passage")])

    def test_lots(self):
        l = M.parse_lots(CATALOGUE)
        self.assertEqual([(x["lot_number"], x["artist"], x["title"], x["price"]) for x in l],
                         [("1", "SUGAI Kumi", "日曜日の朝", 1667500.0), ("2", "SUGAI Kumi", "Composition", None),
                          ("45", "マルク・シャガール", "おとぎの国", 655500.0)])

    def test_harvest_window_status_basis_and_skip(self):
        f = Fake()
        rows = list(M.harvest(f, dt.date(2026, 10, 1), dt.date(2026, 11, 19)))
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["status"] for r in rows], ["sold", "unsold", "sold"])
        self.assertEqual([r["price"] for r in rows], [1667500.0, None, 655500.0])
        self.assertTrue(all(r["price_basis"] == "premium" and r["currency"] == "JPY" for r in rows))
        self.assertEqual((rows[0]["sale_sold_n"], rows[0]["sale_offered_n"], rows[0]["sale_date"]), (2, 3, "2026-10-25"))
        self.assertEqual(rows[0]["url"], "https://www.sbiartauction.co.jp/results/detail/143/1")
        f = Fake()
        self.assertEqual(list(M.harvest(f, dt.date(2026, 10, 1), dt.date(2026, 11, 19), frozenset({"143"}))), [])
        self.assertEqual(len(f.urls), 1)  # skipped sale's catalogue never fetched


if __name__ == "__main__":
    unittest.main()
