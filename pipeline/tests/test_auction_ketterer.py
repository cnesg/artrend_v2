import datetime as dt
import unittest

from artrend_mag.auctions import ketterer as M

SELECT = """<select name="anr" style="width:300px;"><option value="0">Alle</option>
<option value="612">612 - Evening Sale - 04.12.2026</option><option value="609">609 - Online Sale - 15.11.2026</option>
<option value="606">606 - Evening Sale - 12.06.2026</option></select>"""

PAGE = """<div id='koerper'><div id='einzigespalte'>
<div class='result_objekt' style=''><a href='/result.php?limit_von_details=0&objsei=1&shw=1&anr=606&sortieren=katnr'>
<button type='submit'><div class='result_obild'><img src='/still/kunst/pic570/606/123000169.jpg' alt='x' /></div>
<div class='result_otxt'><div style='margin:0px;'>Auktion 606 - Lot 1<br />
<span style='font-size:16px;'><b>Alexej von Jawlensky</b></span><br />
<div style='max-width:195px;' >Nordisch (Großer Abstrakter Kopf)</div><div style='float:left;'>,&nbsp;</div><div style='width:40px;' >1931 </div><br clear='all' />
<span style='color:darkred;'><b>Ergebnis:</b> &euro; 374.100 </span>
</div></div></button></a></div>
<div class='result_objekt' style=''><a href='/result.php?limit_von_details=1'>
<button type='submit'><div class='result_obild'><img src='/still/kunst/pic570/606/125000959.jpg' alt='x' /></div>
<div class='result_otxt'><div style='margin:0px;'>Auktion 606 - Lot 2<br />
<span style='font-size:16px;'><b>Lyonel Feininger</b></span><br />
<div style='width:250px;' >The Red Streetsweeper (II), 1920 </div>
<span style='color:darkred;'><b>Ergebnis:</b> &euro; 1.419.000 </span>
</div></div></button></a></div></div></div>"""

CATALOG = """<div class="auktionsanzeige">Auktion: <b>606 Evening Sale</b> am 12.06.2026 in M&uuml;nchen &nbsp;</div>"""


class KettererTest(unittest.TestCase):
    def test_sales_from_dropdown(self):
        s = M.parse_sales(SELECT)
        self.assertEqual([x[0] for x in s], ["612", "609", "606"])
        self.assertEqual(s[1], ("609", "Online Sale", dt.date(2026, 11, 15)))

    def test_location(self):
        self.assertEqual(M.parse_location(CATALOG), "München")
        self.assertIsNone(M.parse_location("<div>Auktion: <b>609 Online Sale</b> am 15.11.2026</div>"))

    def test_lots_price_title_and_image_id(self):
        r = M.parse_result_page(PAGE)
        self.assertEqual(len(r), 2)
        self.assertEqual(r[0], {"lot_number": "1", "artist": "Alexej von Jawlensky",
                                "title": "Nordisch (Großer Abstrakter Kopf), 1931", "price": 374100.0, "obnr": "123000169"})
        self.assertEqual(r[1]["price"], 1419000.0)  # german thousands dots
        self.assertEqual(r[1]["title"], "The Red Streetsweeper (II), 1920")

    def test_harvest_filters_window_skips_and_sets_basis(self):
        class F:
            def __init__(self):
                self.calls = []

            def get(self, url, params=None, **kw):
                self.calls.append((url, params))

                class R:
                    pass
                r = R()
                if url.endswith("/result.php") and not params:
                    r.text = SELECT
                elif url.endswith("/result.php"):
                    r.text = PAGE if params["seite"] == 1 else "<html></html>"
                else:
                    r.text = CATALOG
                return r

        f = F()
        rows = list(M.harvest(f, dt.date(2026, 6, 1), dt.date(2026, 6, 30)))
        self.assertEqual({r["sale_id"] for r in rows}, {"606"})
        self.assertEqual(rows[0]["price_basis"], "premium")
        self.assertEqual((rows[0]["status"], rows[0]["currency"], rows[0]["location"], rows[0]["sale_date"]),
                         ("sold", "EUR", "München", "2026-06-12"))
        self.assertEqual((rows[0]["sale_sold_n"], rows[0]["sale_offered_n"]), (2, None))
        self.assertTrue(rows[0]["url"].endswith("obnr=123000169&anummer=606"))
        f2 = F()
        self.assertEqual(list(M.harvest(f2, dt.date(2026, 6, 1), dt.date(2026, 6, 30), skip=frozenset({"606"}))), [])
        self.assertEqual(len(f2.calls), 1)  # skipped before any lot request


if __name__ == "__main__":
    unittest.main()
