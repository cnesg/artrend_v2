import datetime as dt
import unittest

from artrend_mag.auctions import deutscher_hackett as D


def card(label, loc, date, slug, title):
    meta = ('<span class="featured-art-banner__location">%s</span>' % loc if loc else "") + \
           '<span class="featured-art-banner__date">%s</span>' % date
    return ('<div class="featured-art-banner__card"><div class="featured-art-banner__card-header">'
            '<div class="featured-art-banner__label">%s</div><div class="featured-art-banner__meta">%s</div>'
            '<h2 class="featured-art-banner__title"><a class="featured-art-banner__title-link" href="/auctions/%s/">%s'
            '</a></h2></div></div>' % (label, meta, slug, title))


INDEX = (card("Past Live Auction", "Sydney", "14 October 2026", "private-canberra", "An Important Private Collection")
         + card("Past Online Auction", "", "22 - 27 October 2026", "online-oct", "Australian Fine Art + Indigenous Art")
         + card("live Auction", "Melbourne", "2 December 2026", "december", "Important Australian + International Fine Art"))


def item(n, artist, title, year, est, sold):
    s = ('<div class="lot-listing__item"><div class="lot-listing__content"><div class="lot-listing__lot-header">'
         '<div class="lot-listing__lot-name"><a href="/auctions/x/%s/">Lot <!-- -->%s</a></div></div>'
         '<div class="lot-listing__artist"><h2 class="lot-listing__artist-name">%s</h2></div>'
         '<div class="lot-listing__artwork-details"><a class="lot-listing__artwork-title" href="/auctions/x/%s/">%s'
         '<!-- -->,<span class="lot-listing__year">%s</span></a></div>'
         '<p class="lot-listing__estimate"><span class="auction-lot-listing__estimate-label">Estimate</span>'
         '<span class="lot-listing__estimate-value">%s</span></p>' % (n, n, artist, n, title, year, est))
    if sold:
        s += ('<p class="lot-listing__estimate"><span class="auction-lot-listing__estimate-label">Sold</span>'
              '<span class="lot-listing__estimate-value">%s<!-- --> (inc. BP)</span></p>' % sold)
    return s + "</div></div>"


SALE = (item(1, "Roland Wakelin", "Underway at dawn", "1940", "$40,000<!-- --><!-- -->-<!-- --><!-- -->$60,000", "$36,818")
        + item(2, "Guy Grey-Smith", "Inland", "1977", "$50,000 - $70,000", None))


class DeutscherHackettTest(unittest.TestCase):
    def test_sales_only_past_and_end_date(self):
        sales = D.parse_sales(INDEX)
        self.assertEqual([s[0] for s in sales], ["private-canberra", "online-oct"])
        self.assertEqual(sales[0][2:], ("Sydney", dt.date(2026, 10, 14)))
        self.assertEqual(sales[1][2:], ("Online", dt.date(2026, 10, 27)))

    def test_sold_lot_price_estimate(self):
        l = D.parse_lots(SALE)[0]
        self.assertEqual((l["number"], l["artist"], l["title"], l["year"]), ("1", "Roland Wakelin", "Underway at dawn", "1940"))
        self.assertEqual((l["est_low"], l["est_high"], l["price"]), (40000.0, 60000.0, 36818.0))

    def test_unsold_lot_has_no_price(self):
        l = D.parse_lots(SALE)[1]
        self.assertIsNone(l["price"])
        self.assertEqual((l["est_low"], l["est_high"]), (50000.0, 70000.0))

    def test_harvest_rows(self):
        class F:
            def get(self, url, **kw):
                class R:
                    text = INDEX if url.endswith("/auctions/") else SALE
                return R()
        rows = list(D.harvest(F(), dt.date(2026, 10, 1), dt.date(2026, 10, 20)))
        self.assertEqual(len(rows), 2)
        a, b = rows
        self.assertEqual((a["status"], a["price"], a["price_basis"], a["currency"]), ("sold", 36818.0, "premium", "AUD"))
        self.assertEqual((b["status"], b["price"]), ("unsold", None))
        self.assertEqual((a["sale_sold_n"], a["sale_offered_n"], a["sale_date"]), (1, 2, "2026-10-14"))
        self.assertEqual(list(D.harvest(F(), dt.date(2026, 10, 1), dt.date(2026, 10, 20), skip=frozenset({"private-canberra"}))), [])


if __name__ == "__main__":
    unittest.main()
