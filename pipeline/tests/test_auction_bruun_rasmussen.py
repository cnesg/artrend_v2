import datetime as dt
import unittest

from artrend_mag.auctions import bruun_rasmussen as B

PAST = """<section class="pattern"><h1><time datetime="2026-11-19" title="19 November 2026">Yesterday</time></h1>
<div class="cell"><a href="/m/auctions/1009100?status=sold"><h1><span>Modern design &ndash; furniture</span></h1></a>
<div class="p-2.5 content"><span class="auction-type">Live Auction in Lyngby</span> <span>&#8729;</span> 200 lots sold</div></div>
<div class="cell"><a href="/m/auctions/1008689?status=sold"><h1><span>Wine</span></h1></a>
<div class="p-2.5 content"><span>Online Auction</span> &#8729; 240 lots sold</div></div></section>
<section class="pattern"><h1><time datetime="2026-10-02">2 Oct</time></h1>
<div class="cell"><a href="/m/auctions/1000001?status=sold"><h1><span>Old</span></h1></a><div class="content">Online Auction &#8729; 5 lots sold</div></div></section>"""

LOTS = """<p>Page 1/2</p><ul class="lots">
<li id="lot_AAA"><a href="/m/lots/AAA"><div class="lot-details"><header><div>936/962</div></header>
<p class="description">Nina Bruun: "Vary". Adjustable sofa. Frame of oak.</p>
<div><p><span>Estimate</span><span>: </span><span><currency-range currency="DKK" from="20000" to="25000"></currency-range></span></p>
<p data-update-key="lot-price">Price realised: <span><currency-amount amount="14000" currency="DKK"></currency-amount></span></p></div></div></a></li>
<li id="lot_BBB"><a href="/m/lots/BBB"><div class="lot-details"><header><div>936/952</div></header>
<p class="description">Hans J. Wegner: "JH-701". Set of eight armchairs.</p>
<div><p><span>Estimate</span><span>: </span><span><currency-range currency="DKK" from="80000" to="100000"></currency-range></span></p>
<p data-update-key="lot-price">Not sold</p></div></div></a></li>
<li id="lot_CCC"><a href="/m/lots/CCC"><div class="lot-details"><header><div>936/953</div></header><p>Pending lot</p>
<p data-update-key="lot-price"></p></div></a></li></ul>"""


class BruunTest(unittest.TestCase):
    def test_past_list(self):
        s = B.parse_past(PAST)
        self.assertEqual([(x["id"], x["date"].isoformat(), x["location"], x["sold_n"]) for x in s],
                         [("1009100", "2026-11-19", "Lyngby", 200), ("1008689", "2026-11-19", "Online", 240),
                          ("1000001", "2026-10-02", "Online", 5)])

    def test_lots(self):
        rows, pages = B.parse_lots(LOTS)
        self.assertEqual(pages, 2)
        self.assertEqual(len(rows), 2)  # a card with no result is skipped
        sold, unsold = rows
        self.assertEqual((sold["lot"], sold["status"], sold["price"], sold["currency"]), ("936/962", "sold", 14000.0, "DKK"))
        self.assertEqual((sold["est_low"], sold["est_high"]), (20000.0, 25000.0))
        self.assertEqual((sold["artist"], sold["title"]), ("Nina Bruun", '"Vary". Adjustable sofa. Frame of oak.'))
        self.assertEqual((unsold["status"], unsold["price"], unsold["est_high"]), ("unsold", None, 100000.0))

    def test_harvest(self):
        class F:
            def get(self, url, params=None, **kw):
                class R:
                    pass
                r = R()
                r.text = PAST if url == B.PAST else LOTS.replace("Page 1/2", "Page 1/1")
                return r
        rows = list(B.harvest(F(), dt.date(2026, 11, 1), dt.date(2026, 11, 19)))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["price_basis"] == "hammer" and r["sale_date"] == "2026-11-19" for r in rows))
        self.assertEqual({r["sale_id"] for r in rows}, {"1009100", "1008689"})
        self.assertEqual(len(list(B.harvest(F(), dt.date(2026, 11, 1), dt.date(2026, 11, 19), frozenset({"1009100"})))), 2)


if __name__ == "__main__":
    unittest.main()
