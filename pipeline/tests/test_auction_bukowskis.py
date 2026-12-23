import datetime as dt
import unittest

from artrend_mag.auctions import bukowskis as B

LIVE = """<ul><li class="c-auctions"><div class="c-auctions__image"><a href="/en/auctions/676/lots"><img alt="x" /></a></div>
<div class="c-auctions__name">Modern Art &amp; Design</div><div>Live auction <time datetime="2026-11-18/2026-11-19">Nov 18-19, 2026</time></div></li>
<li class="c-auctions"><div class="c-auctions__name">Winter</div><a href="/en/auctions/677/home">x</a><time datetime="2026-12-09/2026-12-11">d</time></li></ul>"""

CAT = """<aside><ul><li class="c-filter-options__heading">Live auction&nbsp;Nov&nbsp;18</li>
<li><a href="/en/auctions/676/lots/department/glass/auction_day/194">Glass</a></li>
<li class="c-filter-options__heading">Live auction&nbsp;Nov&nbsp;19</li>
<li><a href="/en/auctions/676/lots/department/art/auction_day/195">Art</a></li></ul></aside>
<p>431 items</p>
<div class="c-lot-index-lot"><a href="/en/auctions/676/1-axel-boman-vase"><img/></a>
<div class="c-lot-index-lot__catalogue-number">1</div><div class="c-lot-index-lot__artist">Axel Enoch Boman</div>
<div class="c-lot-index-lot__title u-line-clamp">A cameo glass vase, Reijmyre 1908.</div>
<div class="c-lot-index-lot__result-caption">Hammer price</div><div class="c-lot-index-lot__result-value">32&nbsp;000&nbsp;SEK</div>
<div class="c-lot-index-lot__estimate-caption">Estimate</div><div class="c-lot-index-lot__estimate-value">25&nbsp;000&nbsp;- 30&nbsp;000&nbsp;SEK</div></div>
<div class="c-lot-index-lot"><a href="/en/auctions/676/6-simon-gate-bowl"><img/></a>
<div class="c-lot-index-lot__catalogue-number">6</div><div class="c-lot-index-lot__artist">Simon Gate</div>
<div class="c-lot-index-lot__title">An engraved glass bowl.</div>
<div class="c-lot-index-lot__result-caption">Hammer price</div><div class="c-lot-index-lot__result-value">Unsold</div>
<div class="c-lot-index-lot__estimate-value">80&nbsp;000&nbsp;- 100&nbsp;000&nbsp;SEK</div></div>
<div class="c-lot-index-lot"><div class="c-lot-index-lot__catalogue-number">7</div><div class="c-lot-index-lot__title">Open lot</div>
<div class="c-lot-index-lot__estimate-value">1&nbsp;000&nbsp;- 2&nbsp;000&nbsp;SEK</div></div>"""


class BukowskisTest(unittest.TestCase):
    def test_live_list(self):
        s = B.parse_live(LIVE)
        self.assertEqual(s[0]["id"], "676")
        self.assertEqual((s[0]["start"], s[0]["end"]), (dt.date(2026, 11, 18), dt.date(2026, 11, 19)))
        self.assertEqual(s[0]["name"], "Modern Art & Design")

    def test_days(self):
        self.assertEqual(B.parse_days(CAT, dt.date(2026, 11, 18), dt.date(2026, 11, 19)),
                         [("194", dt.date(2026, 11, 18)), ("195", dt.date(2026, 11, 19))])

    def test_lots(self):
        rows, total = B.parse_lots(CAT)
        self.assertEqual(total, 431)
        sold, unsold, open_ = rows
        self.assertEqual((sold["price"], sold["status"], sold["currency"], sold["caption"]), (32000.0, "sold", "SEK", "Hammer price"))
        self.assertEqual((sold["est_low"], sold["est_high"]), (25000.0, 30000.0))
        self.assertEqual((unsold["price"], unsold["status"], unsold["est_high"]), (None, "unsold", 100000.0))
        self.assertIsNone(open_["status"])  # no result yet: not harvested

    def test_harvest(self):
        class F:
            def get(self, url, **kw):
                class R:
                    pass
                r = R()
                r.text = LIVE if url == B.LIVE else CAT.replace("431 items", "2 items")
                return r
        rows = list(B.harvest(F(), dt.date(2026, 11, 1), dt.date(2026, 11, 19)))
        self.assertEqual(len(rows), 4)  # 2 results x 2 days; the open lot is dropped
        self.assertEqual({r["sale_date"] for r in rows}, {"2026-11-18", "2026-11-19"})
        self.assertTrue(all(r["price_basis"] == "hammer" and r["sale_sold_n"] == 2 and r["sale_offered_n"] == 4 for r in rows))
        self.assertEqual(list(B.harvest(F(), dt.date(2026, 11, 1), dt.date(2026, 11, 19), frozenset({"676"}))), [])


if __name__ == "__main__":
    unittest.main()
