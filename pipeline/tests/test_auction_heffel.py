import datetime as dt
import unittest

from artrend_mag.auctions import heffel as H

CHOOSE = ('<a href="/Links/Results_E.aspx?Request=AAA+b/c==">Fall 2026</a>'
          '<a href="/Links/Results_E.aspx?Request=BBB">HBC Online Auction 8</a>')

RESULTS = """<span id="MainContent_lblSaleName">FALL 2026 LIVE AUCTION RESULTS</span>
<span id="MainContent_lblAuctionDate">Wednesday, November 18 2026</span>
<div class="auction-item"><a class="text" href="../Auction/Lots_E.aspx?Request=S1">Post-War <i>()</i></a></div>
Prices include Buyer's Premium.
<table><tr class="height-adj-md-0x fixed_height_1"><td><a href='#' class='text ez'>001   <span class='ez'><img src='x.jpg'></span></a></td>
<td><span class="text"><a href="/Auction/LotDetails_E.aspx?Request=L1">Wharves at Chemainus <br /><i>Hughes, Edward John (E.J.)  </i></a></span></td>
<td style="text-align: right"><span class="text">$571,250 </span></td></tr></table>"""

TILES = """<div class="tile-size"><a href="LotDetails_E.aspx?Request=L1"><img src="x"></a></div>
<div class="height-adj-sm-2 tile-align-text">
 <div class="text col-md-10">LOT 001   </div><div class="headings col-md-10"> Edward John (E.J.) Hughes </div>
 <div class="text col-md-10">Wharves at Chemainus </div><div class="text col-md-10">watercolour on paper</div>
 <div class="text col-md-10">10 x 12 in, 25 x 30 cm</div>
 <div class="text col-md-10"><b>Estimate:</b> $30,000 - $40,000 CAD</div>
 <div class="text col-md-12 soldonly"><b>Sold for:</b> $571,250 (including Buyer's Premium)</div>
 <div class="text col-md-10"><a href="LotDetails_E.aspx?Request=L1">Details</a></div></div>
<div class="tile-size"><a href="LotDetails_E.aspx?Request=L2"><img src="x"></a></div>
<div class="height-adj-sm-2 tile-align-text">
 <div class="text col-md-10">LOT 002   </div><div class="headings col-md-10"> Lawren Harris </div>
 <div class="text col-md-10">Mount Leah </div><div class="text col-md-10">oil on board</div>
 <div class="text col-md-10"><b>Estimate:</b> $250,000 - $350,000 CAD</div>
 <div class="text col-md-12 soldonly"><b>Price:</b> $301,250 <a href="/Links/BuyNow_E">BUY NOW</a></div>
 <div class="text col-md-10"><a href="LotDetails_E.aspx?Request=L2">Details</a></div></div>"""


class HeffelTest(unittest.TestCase):
    def test_choose(self):
        self.assertEqual([x[0] for x in H.parse_choose(CHOOSE)], ["Fall 2026", "HBC Online Auction 8"])
        self.assertTrue(H._plausible("Fall 2026", dt.date(2026, 10, 1), dt.date(2026, 11, 19)))
        self.assertFalse(H._plausible("Spring 2026", dt.date(2026, 10, 1), dt.date(2026, 11, 19)))

    def test_results_table(self):
        r = H.parse_results(RESULTS, "https://www.heffel.com/Links/Results_E.aspx?Request=AAA")
        self.assertEqual(r["date"], dt.date(2026, 11, 18))
        self.assertTrue(r["premium_note"])
        self.assertEqual(r["sold"]["001"]["price"], 571250.0)
        self.assertEqual(r["sold"]["001"]["artist"], "Hughes, Edward John (E.J.)")
        self.assertEqual(r["sessions"], ["https://www.heffel.com/Auction/Lots_E.aspx?Request=S1"])

    def test_tiles(self):
        t = H.parse_tiles(TILES, "https://www.heffel.com/Auction/Lots_E.aspx?x")
        self.assertEqual([x["lot"] for x in t], ["001", "002"])
        self.assertEqual((t[0]["est_low"], t[0]["est_high"], t[0]["currency"]), (30000.0, 40000.0, "CAD"))
        self.assertEqual(t[0]["sold_for"], 571250.0)
        self.assertEqual(t[0]["medium"], "watercolour on paper")
        self.assertEqual(t[0]["artist"], "Edward John (E.J.) Hughes")
        self.assertIsNone(t[1]["sold_for"])  # BUY NOW offer is not a result

    def test_harvest(self):
        class F:
            def get(self, url, **kw):
                class R:
                    pass
                r = R()
                r.text = {H.CHOOSE: CHOOSE.replace("HBC Online Auction 8", "Spring 2026"),
                          "https://www.heffel.com/Links/Results_E.aspx?Request=AAA+b/c==": RESULTS,
                          "https://www.heffel.com/Auction/Lots_E.aspx?Request=S1": TILES}[url]
                return r
        rows = list(H.harvest(F(), dt.date(2026, 10, 1), dt.date(2026, 11, 19)))
        self.assertEqual([(r["lot_number"], r["status"], r["price"]) for r in rows],
                         [("001", "sold", 571250.0), ("002", "unsold", None)])
        self.assertTrue(all(r["price_basis"] == "premium" and r["sale_offered_n"] == 2 and r["sale_sold_n"] == 1 for r in rows))


if __name__ == "__main__":
    unittest.main()
