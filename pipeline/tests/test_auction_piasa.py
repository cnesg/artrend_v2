import datetime as dt
import unittest

from artrend_mag.auctions import piasa as P

PAST = """<h2>novembre 2026</h2>
<div class="card auction-card"><h3><a href="/fr/auctions/design-contemporain_112026">Design Contemporain</a></h3>
<span class="flex items-center divide-x"><span>Paris</span><span class="px-3 font-bold">jeudi 12 nov.</span><span>17:00</span></span>
<a class="btn-line-black pb-0.5" href="/fr/auctions/design-contemporain_112026">Voir les lots</a></div>
<h2>octobre 2026</h2>
<div class="card auction-card"><h3>L'Art de la Table</h3><span class="flex items-center"><span>Du 15 oct. au 23 oct.</span></span>
<a class="btn-line-black" href="/fr/auctions/table">Informations</a></div>
<div class="card auction-card"><h3>Design</h3><span class="flex"><span>Bruxelles</span><span>jeudi 29 oct.</span><span>18:00</span></span>
<a class="btn-line-black" href="/fr/auctions/design_belge_102026">Voir les lots</a></div>"""

SALE = """<div class="card product-card"><a href="/fr/products/ingo-maurer-1"></a><div><div>01</div>
<h3>Ingo Maurer (n&eacute; en 1932)</h3><div>Paire d'appliques - Mod&egrave;le 'Uchiwa III'</div>
<div><div>Estimation</div><div>2&nbsp;000 / 3&nbsp;000 &euro;</div></div><div><div>R&eacute;sultat</div><div>4&nbsp;634 &euro;</div></div></div></div>
<div class="card product-card"><a href="/fr/products/open-2"></a><div><div>02</div><h3>Pending</h3>
<div><div>Estimation</div><div>100 / 200 &euro;</div></div></div></div>"""

LOTPAGE = "<div>Estimation 2 000 / 3 000 € Résultat (Frais de vente inclus) 4 634 €</div>"


class PiasaTest(unittest.TestCase):
    def test_past(self):
        s = P.parse_past(PAST)
        self.assertEqual([(x["slug"], x["city"], x["date"].isoformat()) for x in s],
                         [("design-contemporain_112026", "Paris", "2026-11-12"), ("design_belge_102026", "Bruxelles", "2026-10-29")])

    def test_sale(self):
        rows = P.parse_sale(SALE)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["lot"], r["artist"], r["price"], r["est_low"], r["est_high"]),
                         ("01", "Ingo Maurer (né en 1932)", 4634.0, 2000.0, 3000.0))
        self.assertEqual(r["title"], "Paire d'appliques - Modèle 'Uchiwa III'")

    def test_basis_from_label(self):
        self.assertEqual(P.lot_basis(LOTPAGE), "premium")
        self.assertEqual(P.lot_basis("Résultat (hors frais) 100 €"), "hammer")
        self.assertIsNone(P.lot_basis("Résultat 100 €"))

    def test_harvest(self):
        class F:
            lot_html = LOTPAGE

            def get(self, url, **kw):
                class R:
                    pass
                r = R()
                r.text = PAST if url == P.PAST else LOTPAGE if "/products/" in url else SALE
                return r
        rows = list(P.harvest(F(), dt.date(2026, 10, 1), dt.date(2026, 11, 19)))
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["price_basis"] == "premium" and r["status"] == "sold" and r["currency"] == "EUR" for r in rows))
        self.assertEqual(len(list(P.harvest(F(), dt.date(2026, 11, 1), dt.date(2026, 11, 19), frozenset({"design-contemporain_112026"})))), 0)


if __name__ == "__main__":
    unittest.main()
