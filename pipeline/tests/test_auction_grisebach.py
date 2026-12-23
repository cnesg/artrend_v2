import datetime as dt
import html
import json
import unittest

from artrend_mag.auctions import grisebach as M

SNAPSHOT = {"data": {"block": [{"select_catalogs": [[[{
    "aftersale": True, "date": "2026-11-01 18:00:00", "display_title": "766 - Online Only Modern & Contemporary Art, 21 Oct - 1 Nov 2026",
    "external_id": 766, "id": 19, "number_of_lots": 44, "title": "Online Only Modern & Contemporary Art, 21 Oct - 1 Nov 2026"},
    {"s": "arr"}]], {"s": "arr"}], "type": "auction_results"}, {"s": "arr"}]},
    "memo": {"name": "auction.auction-results"}}
RESULTS_PAGE = """<div wire:snapshot="%s" wire:effects="[]"></div>
<h2>Auctions year by year</h2>
<button type="button"><svg></svg> 2026 </button>
<div><a href="/assets/downloads/auktionshaus/auktionsergebnisse/grisebach_766_ergebnisse-1.pdf" download="x"> Auction 766, 1 November (Online Only Modern &amp; Contemporary Art) </a></div>
<div><a href="/assets/downloads/auktionshaus/auktionsergebnisse/grisebach_765_poo.pdf"> Auction 765, 11 October (Photography Online Only) </a></div>
<div><a href="/assets/downloads/auktionshaus/auktionsergebnisse/gri_375-377_results_final.pdf"> Auctions 375-377, 4 &amp; 5 June (Summer Auctions) </a></div>
<button type="button"><svg></svg> 2025 </button>
<div><a href="/assets/downloads/auktionshaus/auktionsergebnisse/gri_370-373_results.pdf"> Auctions 370-373, 27 &amp; 28 November (Winter Auctions) </a></div>
""" % html.escape(json.dumps(SNAPSHOT), quote=True)


def lot_card(number, artist, title, est, sold=None, sup=""):
    return """<a class="col-span-12 pb-8" x-lot-url-with-params="[&quot;https:\\/\\/www.grisebach.com\\/en\\/lot\\/%(n)s&quot;]" href="https://www.grisebach.com/en/lot/40%(n)s?artist=&amp;catalog=19&amp;page=1">
<div class=""><div class="flex"><p class="text-bu">Lot</p><p class="text-bu min-w-10">%(n)s%(sup)s</p></div>
<p class="text-bu font-serif uppercase">%(artist)s</p><p class="text-bu font-text mb-4">%(title)s</p>
<p class="text-bu font-text">Estimate:</p><div class="inline-flex"><p class="text-bu">EUR %(lo)s</p><p class="text-bu">&nbsp;- %(hi)s</p></div>
%(sold)s</div></a>""" % {"n": number, "artist": artist, "title": title, "lo": est[0], "hi": est[1], "sup": sup,
                         "sold": '<p class="text-bu">Sold for:</p><p class="text-bu">EUR %s</p>' % sold if sold else ""}


LIST = "<html>" + lot_card(2624, "Lotte Laserstein", "”Mädchen mit Katze”. 1955", ("6,000", "8,000"), "10,965") \
    + lot_card(2600, "Georg Tappert", "”Nächtliche Straße”. 1911", ("1,000", "1,500")) \
    + lot_card(2604, "Walter Gramatté", "Untitled", ("300", "500"), "516", sup='<sup style="font-size: 75%">R</sup>') + "</html>"


def archive_row(artist, sale, lot_no, title, price):
    return """<a class="grid-12 hover-anim" href="https://www.grisebach.com/en/object-archive/40%(lot)s">
<div><div class="flex"><p class="text-h4 uppercase"> %(artist)s </p><div><p class="text-bu min-w-10"> %(sale)s </p></div>
<p class="text-bu font-light"> | </p><div><p class="text-bu min-w-10"> %(lot)s </p></div></div>
<p class="text-bu font-text"> %(title)s </p><p class="text-bu font-text"> %(price)s </p></div></a>""" % {
        "artist": artist, "sale": sale, "lot": lot_no, "title": title, "price": price}


ARCHIVE = "<html>" + archive_row("Cy Twombly", 765, 2497, "Interior, Bassano in Teverina. 1980", "Sold for 28,380 EUR (incl. premium)") \
    + archive_row("Rob Wynne", 766, 2774, "”Dreams”. 2004", "Sold for 12,900 EUR (incl. premium)") + "</html>"


class GrisebachTest(unittest.TestCase):
    def test_catalogues_from_livewire_snapshot(self):
        c = M.parse_catalogues(RESULTS_PAGE)
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["id"], c[0]["sale_id"], c[0]["date"]), (19, "766", dt.date(2026, 11, 1)))

    def test_year_list(self):
        y = M.parse_year_list(RESULTS_PAGE)
        self.assertEqual([(e["numbers"], e["first"], e["last"]) for e in y], [
            ([766], dt.date(2026, 11, 1), dt.date(2026, 11, 1)),
            ([765], dt.date(2026, 10, 11), dt.date(2026, 10, 11)),
            ([375, 376, 377], dt.date(2026, 6, 4), dt.date(2026, 6, 5)),
            ([370, 371, 372, 373], dt.date(2025, 11, 27), dt.date(2025, 11, 28))])
        self.assertEqual(y[1]["name"], "Photography Online Only")

    def test_catalogue_lots_prices_estimates_unsold_and_resale_mark(self):
        r = M.parse_catalogue_lots(LIST)
        self.assertEqual([x["lot_number"] for x in r], ["2624", "2600", "2604"])
        self.assertEqual((r[0]["artist"], r[0]["title"], r[0]["price"], r[0]["est_low"], r[0]["est_high"]),
                         ("Lotte Laserstein", "”Mädchen mit Katze”. 1955", 10965.0, 6000.0, 8000.0))
        self.assertIsNone(r[1]["price"])
        self.assertEqual(r[0]["url"], "https://www.grisebach.com/en/lot/402624")

    def test_lot_number_after_livewire_comment(self):
        page = ('<a x-lot-url-with-params="1" href="https://www.grisebach.com/en/lot/1?x=1">'
                '<p>\n  <!--[if BLOCK]><![endif]-->    Lot\n  <!--[if ENDBLOCK]><![endif]--></p>'
                '<p>\n  <!--[if BLOCK]><![endif]-->    2600\n  <!--[if ENDBLOCK]><![endif]--></p>'
                '<p>Georg Tappert</p><p>Strasse. 1911</p><p>Sold for:</p><p>12,900 EUR</p></a>')
        self.assertEqual([x["lot_number"] for x in M.parse_catalogue_lots(page)], ["2600"])

    def test_archive_rows_need_the_premium_label(self):
        r = M.parse_archive(ARCHIVE)
        self.assertEqual([(x["sale_no"], x["lot_number"], x["price"]) for x in r], [(765, "2497", 28380.0), (766, "2774", 12900.0)])
        bare = archive_row("A", 765, 1, "t", "Sold for 100 EUR")
        self.assertIsNone(M.parse_archive(bare)[0]["price"])

    def test_harvest_catalogue_and_archive_with_skip(self):
        class R:
            def __init__(self, text):
                self.text = text

        class F:
            def __init__(self):
                self.calls = []

            def get(self, url, params=None, **kw):
                self.calls.append((url, params))
                if url == M.RESULTS:
                    return R(RESULTS_PAGE)
                if url == M.CATALOGUE_LIST:
                    return R(LIST if params["page"] == 1 else "<html></html>")
                return R(ARCHIVE if params["page"] == 1 else "<html></html>")

        f = F()
        rows = list(M.harvest(f, dt.date(2026, 10, 1), dt.date(2026, 11, 19)))
        by = {}
        for r in rows:
            by.setdefault(r["sale_id"], []).append(r)
        self.assertEqual(set(by), {"766", "765"})
        self.assertEqual([r["status"] for r in by["766"]], ["sold", "unsold", "sold"])
        self.assertEqual((by["766"][0]["sale_sold_n"], by["766"][0]["sale_offered_n"]), (2, 3))
        self.assertEqual(by["765"][0]["price"], 28380.0)  # archive row of 765 only; 766's archive row is ignored
        self.assertEqual(len(by["765"]), 1)
        self.assertEqual((by["765"][0]["sale_date"], by["765"][0]["sale_offered_n"]), ("2026-10-11", None))
        self.assertTrue(all(r["price_basis"] == "premium" and r["currency"] == "EUR" for r in rows))
        f2 = F()
        self.assertEqual(list(M.harvest(f2, dt.date(2026, 10, 1), dt.date(2026, 11, 19), skip=frozenset({"766", "765"}))), [])
        self.assertEqual([c[0] for c in f2.calls], [M.RESULTS])


if __name__ == "__main__":
    unittest.main()
