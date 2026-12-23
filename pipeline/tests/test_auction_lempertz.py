import datetime as dt
import unittest

from artrend_mag.auctions import lempertz as M

CATALOGUES = """
<div class="catalogue-item " data-auction-number="1298" data-catalogue-id="726"><div class="row">
<div class="catalogue-item-img"><a href="/en/catalogues/detail/1298-1-jewellery-and-watches.html"></a></div>
<div class="catalogue-item-info"><div class="catalogue-item-info-auction">Auction 1298</div>
<div class="catalogue-item-info-title"><a href="/en/catalogues/detail/1298-1-jewellery-and-watches.html"><h3>Jewellery and Watches</h3></a></div>
<div class="catalogue-item-info-date"><div><span class="catalogue-item-info-date-date" data-catalogue-id="726"> 19.11.2026, 14:00 </span><span class="d-inline-block"><span class="catalogue-item-info-location">Cologne</span></span></div></div></div></div></div>
<div class="catalogue-item " data-auction-number="1291" data-catalogue-id="722"><div class="row">
<div class="catalogue-item-info"><div class="catalogue-item-info-title"><a href="/en/catalogues/detail/1291-1-evening-sale-modern-and-contemporary-art.html"><h3>Evening Sale - Modern and Contemporary Art</h3></a></div>
<div class="catalogue-item-info-date"><div><span class="catalogue-item-info-date-date"> 05.06.2026, 18:00 </span><span><span class="catalogue-item-info-location">Cologne</span></span></div></div></div></div></div>
<div class="catalogue-item " data-auction-number=""><div class="row"><div class="catalogue-item-info-title"><a href="https://www.lempertz.com/en/catalogues/detail/1305-2-asian-arts.html?lots=1,2">x</a></div></div></div>
"""

DATA = {
    "lots": [
        {"uid": 346494, "number": 1, "position": "", "state": "Z", "estimate": 40000, "estimate_to": 60000,
         "hammerprice": 50800, "title": "Emil Nolde", "subtitle": "Magnolien und Fuchsien",
         "description": "Emil Nolde\r\n\r\nMagnolien und Fuchsien\r\nCirca 1925\r\n\r\nWatercolour on Japan paper. 47 x 35.8 cm. Framed.",
         "link": "https://www.lempertz.com/en/catalogues/lot/1291-1/1-emil-nolde.html"},
        {"uid": 2, "number": 30, "position": "", "state": "Z", "estimate": 500000, "estimate_to": 600000, "hammerprice": 0,
         "title": "Pierre-Auguste Renoir", "subtitle": "Coco mangeant sa soupe", "description": "",
         "link": "https://www.lempertz.com/en/catalogues/lot/1291-1/30-pierre-auguste-renoir.html"},
        {"uid": 3, "number": 31, "position": "A", "state": "V", "estimate": 1000, "estimate_to": 2000, "hammerprice": 1270,
         "title": "A vase", "subtitle": "", "description": "", "link": None},
        {"uid": 4, "number": 32, "position": "", "state": "F", "estimate": 1000, "estimate_to": 2000, "hammerprice": 0,
         "title": "Not yet auctioned", "subtitle": "", "description": "", "link": None},
    ],
    "artists": {"1": {"first_name": "Emil", "last_name": "Nolde", "formatted_name": "", "alias": "Nolde, Emil", "lots": [346494]},
                "2": {"first_name": "Pierre-Auguste", "last_name": "Renoir", "formatted_name": "", "alias": "Renoir", "lots": [2]}},
}
SALE = {"sale_id": "1291-1", "name": "Evening Sale", "date": dt.date(2026, 6, 5), "location": "Cologne"}


class LempertzTest(unittest.TestCase):
    def test_catalogue_index(self):
        c = M.parse_catalogues(CATALOGUES)
        self.assertEqual([x["sale_id"] for x in c], ["1298-1", "1291-1"])  # promo tile without auction number dropped
        self.assertEqual(c[1]["uid"], "722")
        self.assertEqual((c[1]["date"], c[1]["location"]), (dt.date(2026, 6, 5), "Cologne"))

    def test_lot_prices_status_estimates_and_basis(self):
        rows = M.parse_lots(DATA, SALE)
        self.assertEqual([r["lot_number"] for r in rows], ["1", "30", "31A"])  # state F skipped
        sold, unsold, reserve = rows
        self.assertEqual((sold["artist"], sold["title"], sold["medium"]), ("Emil Nolde", "Magnolien und Fuchsien", "Watercolour on Japan paper"))
        self.assertEqual((sold["price"], sold["status"], sold["price_basis"], sold["currency"]), (50800.0, "sold", "premium", "EUR"))
        self.assertEqual((sold["est_low"], sold["est_high"]), (40000.0, 60000.0))
        self.assertEqual((unsold["price"], unsold["status"]), (None, "unsold"))
        self.assertEqual((reserve["status"], reserve["price"], reserve["artist"], reserve["title"]), ("sold", 1270.0, None, "A vase"))
        self.assertEqual((sold["sale_sold_n"], sold["sale_offered_n"]), (2, 3))

    def test_sale_without_prices_yields_nothing(self):
        data = {"lots": [dict(DATA["lots"][1], state="F")], "artists": {}}
        self.assertEqual(M.parse_lots(data, SALE), [])

    def test_harvest_window_skip_and_post(self):
        class R:
            def __init__(self, text=None, js=None):
                self.text, self._js = text, js

            def json(self):
                return self._js

        class F:
            def __init__(self):
                self.posts = []

            def get(self, url, **kw):
                return R(text=CATALOGUES)

            def post(self, url, body, **kw):
                self.posts.append(body)
                return R(js=DATA)

        f = F()
        rows = list(M.harvest(f, dt.date(2026, 6, 1), dt.date(2026, 6, 30)))
        self.assertEqual(f.posts, [{"catalogue_uid": "722", "catalogue_type": "resultList"}])
        self.assertEqual({r["sale_id"] for r in rows}, {"1291-1"})
        f2 = F()
        self.assertEqual(list(M.harvest(f2, dt.date(2026, 6, 1), dt.date(2026, 6, 30), skip=frozenset({"1291-1"}))), [])
        self.assertEqual(f2.posts, [])


if __name__ == "__main__":
    unittest.main()
