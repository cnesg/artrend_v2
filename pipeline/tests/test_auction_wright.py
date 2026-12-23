import datetime as dt
import unittest

from artrend_mag.auctions import wright as W

ARCHIVE = """<div class="entry info-card"><div class="information"><p class="title">Objet</p><p class="date">17 November 2026</p>
<strong><a href="/auctions/2026/11/objet/info">information</a></strong><strong><a href="/auctions/2026/11/objet">view lots</a></strong></div></div>
<div class="entry info-card"><div class="information"><p class="title">Old Sale</p><p class="date">3 March 2026</p>
<a href="/auctions/2026/03/old">view lots</a></div></div>
<div class="entry info-card"><div class="information"><p class="title">Undated</p><a href="/auctions/2026/11/x">view lots</a></div></div>"""

SALE = """<div class="inline tile"><div class="inner"><a href="/auctions/2026/11/objet/100"><div class="artist"><p><span class="lot_no">100</span>
<span class="name">Huet</span></p></div><div class="title"><p><span>8x50 binoculars on stand</span></p></div>
<div class="estimate"><p><span>$3,000&ndash;5,000</span></p></div><div class="result vue-result"><p><span>result: $3,584</span></p></div></a></div></div>
<div class="inline tile"><div class="inner"><a href="/auctions/2026/11/objet/122"><div class="artist"><p><span class="lot_no">122</span>
<span class="name">Persian</span></p></div><div class="title"><p><span>Kulah Khud helmet</span></p></div>
<div class="estimate"><p><span>$4,000&ndash;6,000</span></p></div></a></div></div>"""


class WrightTest(unittest.TestCase):
    def test_archive(self):
        s = W.parse_archive(ARCHIVE)
        self.assertEqual([(x["id"], x["date"].isoformat(), x["name"]) for x in s],
                         [("2026-11/objet", "2026-11-17", "Objet"), ("2026-03/old", "2026-03-03", "Old Sale")])

    def test_sale(self):
        sold, passed = W.parse_sale(SALE)
        self.assertEqual((sold["lot"], sold["artist"], sold["title"], sold["price"]), ("100", "Huet", "8x50 binoculars on stand", 3584.0))
        self.assertEqual((sold["est_low"], sold["est_high"]), (3000.0, 5000.0))
        self.assertEqual(sold["url"], "https://www.wright20.com/auctions/2026/11/objet/100")
        self.assertIsNone(passed["price"])
        self.assertEqual(3584 / 1.28, 2800)  # result = 28% buyer's premium on the hammer

    def test_harvest(self):
        class F:
            def get(self, url, **kw):
                class R:
                    pass
                r = R()
                r.text = ARCHIVE if url == W.ARCHIVE else SALE
                return r
        rows = list(W.harvest(F(), dt.date(2026, 10, 1), dt.date(2026, 11, 19)))
        self.assertEqual([(r["lot_number"], r["status"], r["price"]) for r in rows], [("100", "sold", 3584.0), ("122", "unsold", None)])
        self.assertTrue(all(r["price_basis"] == "premium" and r["currency"] == "USD" and r["sale_offered_n"] == 2 for r in rows))
        self.assertEqual(list(W.harvest(F(), dt.date(2026, 10, 1), dt.date(2026, 11, 19), frozenset({"2026-11/objet"}))), [])


if __name__ == "__main__":
    unittest.main()
