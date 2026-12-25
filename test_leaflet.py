import json, sqlite3, subprocess, sys, tempfile, unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import leaflet

from fetch import OWN_FILE, aldi_page, penny_dates, spar_page
from leaflet import tidy, locate, missing, per_unit, period, publish, save_history, suspicious
from photos import cell, decorations, photo_boxes, photo_is_above, text_boxes, tiles


def product(**kw):
    return dict(dict(price=1299, old_price=None, article="5461", size=None, unit_price=None), **kw)


class Test(unittest.TestCase):
    text = "SAJT 5461\n1 799 Ft   1299 Ft\n4303 / 4296  29 999 Ft"

    def test_suspicious(self):
        self.assertFalse(suspicious(product(), self.text))
        self.assertFalse(suspicious(product(old_price=1799), self.text))
        self.assertFalse(suspicious(product(price=29999, article="4303 / 4296"), self.text))
        self.assertTrue(suspicious(product(price=1298), self.text))
        self.assertTrue(suspicious(product(article="9999"), self.text))
        self.assertTrue(suspicious(product(price=1799, old_price=1299), self.text))

    def test_unit_price(self):
        self.assertTrue(suspicious(product(size="400 g", unit_price="2 298 Ft/kg"), self.text))
        self.assertFalse(suspicious(product(size="4 x 100 g/csomag", unit_price="3 247,50 Ft/kg"), self.text))
        self.assertFalse(suspicious(product(size="280 g (170 g)/üveg", unit_price="4 641,18 Ft/kg"), self.text))

    def test_per_unit(self):
        def per(price, size=None, unit_price=None, price_unit=None):
            return per_unit(dict(price=price, size=size, unit_price=unit_price, price_unit=price_unit))
        self.assertEqual(per(569, "200 g", "2 845 Ft/kg"), (2845, "kg"))
        self.assertEqual(per(1999, "390/ 410 g", "5 126 / 4 876 Ft/kg"), (4876, "kg"))
        self.assertEqual(per(2099, "6 x 0,5 l"), (699.67, "l"))
        self.assertEqual(per(888, price_unit="/kg"), (888, "kg"))
        self.assertEqual(per(1598, unit_price="799 Ft/db"), (799, "db"))
        self.assertIsNone(per(4999))

    def test_period(self):
        day = date(2026, 12, 24)
        for text, want in {
            "12. 27. vasárnaptól 01. 03-ig": ("2026-12-27", "2027-01-03"),
            "12.27. VASÁRNAPTÓL 12.31. CSÜTÖRTÖKIG": ("2026-12-27", "2026-12-31"),
            "Az akció érvényessége: 2026.12.30.–01.06.": ("2026-12-30", "2027-01-06"),
            "12.28. HÉTFŐTŐL A KÉSZLET EREJÉIG!": ("2026-12-28", None),
            "PÉNTEKTŐL VASÁRNAPIG: 2026. 12. 18–20.": ("2026-12-18", "2026-12-20"),
            "Ajánlatunk 2026. 12. 29. és 12. 31. között érvényes!": ("2026-12-29", "2026-12-31"),
            "2026. december 28. és 2027. január 06. között": ("2026-12-28", "2027-01-06"),
            "12. 28., hétfő - 12. 31., csütörtök": ("2026-12-28", "2026-12-31"),
            "12.17. csütörtöktől 12.30. szerdától": ("2026-12-30", None),
            "11.05-től": ("2026-11-05", None),
            "2026/52. hét": (None, None),
            "Do.27.3.12. bis vasárnaptól Mi. 9.12.": (None, None),
            None: (None, None),
        }.items():
            self.assertEqual(period(text, day), want, text)

    def test_aldi_page(self):
        page = '<title>\n ALDI - 52. hét / 2026.12.27.-2026.12.30. - Oldal 1</title> "downloadPdfUrl":"https://x/pdfs/ab-1.pdf?a=1\\u0026b=2"'
        self.assertEqual(aldi_page(page), (date(2026, 12, 27), date(2026, 12, 30), "ab-1", "https://x/pdfs/ab-1.pdf?a=1&b=2"))
        self.assertIsNone(aldi_page("<title>Karbantartás</title>"))

    def test_spar_page(self):
        link = '<a href="/f/{0}.pdf" title="x" target="_blank">\n <div class="downloads__filename strong">{1}</div>'
        page = link.format("s1", "SPAR szórólap | 12.27 - 12.31.") + link.format("i1", "INTERSPAR szórólap | 01.02 - 01.06.") \
            + link.format("m1", "SPAR market és City SPAR | 12.27 - 12.31.")
        day = date(2026, 12, 24)
        self.assertEqual(spar_page(page, "SPAR", day),
                         [(date(2026, 12, 27), date(2026, 12, 31), "s1", "https://www.spar.hu/f/s1.pdf")])
        self.assertEqual(spar_page(page, "INTERSPAR", day),
                         [(date(2027, 1, 2), date(2027, 1, 6), "i1", "https://www.spar.hu/f/i1.pdf")])

    def test_penny_dates(self):
        page = '<meta name="description" content="Akci&#243;s aj&#225;nlatok december 28. &#233;s janu&#225;r 06. k&#246;z&#246;tt">'
        self.assertEqual(penny_dates(page, date(2026, 12, 24)), (date(2026, 12, 28), date(2027, 1, 6)))

    def test_own_file(self):
        self.assertEqual(OWN_FILE.fullmatch("2026-12-31_interspar_2026-12-27_x_1.pdf").groups(), ("2026-12-31", "interspar", "2026-12-27"))

    def test_tidy(self):
        self.assertEqual(tidy([product(unit_price="(3.998,86 Ft/1 kg)")])[0]["unit_price"], "3998,86 Ft/kg")

    def test_cell_is_left_of_the_price_until_the_neighbours(self):
        def text(x, y):
            return (x, y, x + .1, y + .02), (x - .04, y - .02, x + .04, y + .02)
        texts = [text(.25, .3), text(.6, .3), text(.6, .7), None]
        for got, want in zip(cell(texts[2], texts, 1.7), (.24, .38, .685, .81)):
            self.assertAlmostEqual(got, want)
        self.assertAlmostEqual(cell(texts[1], texts, 1.7)[0], .33)  # a bal szomszéd buborékjáig

    def test_photo_boxes(self):
        # Két ALDI-kártya egymás alatt: a fotó a saját felirata alatt van, a felső fotó közel ér az alsó felirathoz.
        def word(x, y, w, h, text):
            return f'<word xMin="{x}" yMin="{y}" xMax="{x + w}" yMax="{y + h}">{text}</word>'
        bbox = '<page width="100.0" height="200.0">' + "".join((
            word(5, 20, 8, 2, "111"), word(35, 15, 10, 6, "369"), word(5, 60, 8, 2, "222"), word(35, 55, 10, 6, "485")))
        items = [dict(price=369, pos=[.05, .1]), dict(price=485, pos=[.05, .3]), dict(price=1, pos=None)]
        top, bottom, background = (.1, .24, .4, .5), (.1, .64, .4, .9), (0, 0, .7, .95)
        texts, height = text_boxes(items, bbox)
        self.assertFalse(photo_is_above([(texts, height, [top, bottom, background])]))
        boxes, cuts = photo_boxes(texts, height, [(*top, "a.webp"), (*bottom, None), background], False)
        self.assertEqual(boxes, [[.1, .12, .4, .25], [.1, .32, .4, .45], None])
        self.assertEqual(cuts, [[["a.webp", .1, .12, .4, .25]], [], []])

    def test_photo_above_with_price_beside_label(self):
        # Lidl 6. oldal: az alma ára a felirat mellett van, alatta a krumpli fotója.
        texts = [((.1, .5, .25, .57), (.3, .48, .5, .58)), ((.1, 1., .25, 1.07), (.3, 1.08, .5, 1.18))]
        apple, potato = (.1, .1, .5, .45), (.1, .62, .5, .98)
        self.assertTrue(photo_is_above([(texts, 2, [potato, apple])]))
        self.assertEqual(photo_boxes(texts, 2, [potato, apple], True)[0], [[.1, .05, .5, .225], [.1, .31, .5, .49]])

    def test_decorations(self):
        def page(*shades):
            return [(0, 0, 1, 1, bytes([s, 0] * 32).hex(), "x.webp") for s in shades]
        # Más méretben kicsit eltér, de ugyanaz a matrica; az alma csak két oldalon van.
        found = decorations([page(100, 100), page(102), page(101), page(100), page(200), page(200)])
        self.assertEqual(found, {bytes([s, 0] * 32).hex() for s in (100, 101, 102)})
        self.assertEqual(len(decorations([[(0, 0, 1, 1, bytes([90, 99] * 32).hex(), "x.webp")]])), 1)

    def test_tiles(self):
        # Két egymás melletti és egy alattuk lévő csempe egy fotó, a kissé átfedő szomszéd másik termék.
        self.assertEqual(tiles([(0, 0, .1, .1), (.1, 0, .2, .1), (0, .1, .1, .2), (.19, .02, .3, .1)]), [[0, 1, 2], [3]])

    def test_missing(self):
        text = "SAJT\n521498\n525410 / 525411  1299 Ft 13980 Ft/kg"
        self.assertEqual(missing([product(article="521498")], text), {"525410", "525411"})
        self.assertEqual(missing([product(article="521498"), product(article="525410 / 525411")], text), set())

    def test_locate(self):
        bbox = '<page width="200.0" height="400.0">\n<word xMin="50.0" yMin="100.0" xMax="60" yMax="110">5461</word>'
        self.assertEqual(locate(bbox, "5461 / 7"), [0.25, 0.25])
        self.assertIsNone(locate(bbox, "1"))
        self.assertIsNone(locate(bbox, None))
        self.assertEqual(locate(bbox.replace("5461", "Trappista"), None, "Trappista sajt", 999), [0.25, 0.275])


def offer(**kw):
    return dict(dict(store="Lidl", dir="aaa", until="2026-12-27", valid="12.21-től", name="Sajt", brand=None, size="1 kg",
                     article="5461", price=999, price_unit="db", unit_price=None, app_price=False, check=False,
                     **{"from": "2026-12-21", "to": "2026-12-27"}), **kw)


class History(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        patcher = patch.object(leaflet, "DATA", self.data)
        patcher.start()
        self.addCleanup(patcher.stop)

    def rows(self):
        with closing(sqlite3.connect(self.data / "history.db")) as db:
            return db.execute('SELECT store, price, start, "end" FROM prices ORDER BY store, start, price').fetchall()

    def test_same_data_twice(self):
        products = [offer(), offer(price=899, app_price=True), offer(article=None), offer(store="SPAR")]
        save_history(products)
        first = self.rows()
        save_history(products)
        self.assertEqual(len(first), 4)
        self.assertEqual(self.rows(), first)

    def test_correction_replaces_the_offer(self):
        save_history([offer()])
        save_history([offer(price=949, to="2026-12-26")])  # ugyanaz a PDF, javított ár és vég
        save_history([offer(price=929, dir="bbb")])  # kicserélt PDF, ugyanaz az időszak
        save_history([offer(price=919, dir="bbb", **{"from": "2026-12-22"})])  # javított kezdet
        self.assertEqual(self.rows(), [("Lidl", 919, "2026-12-22", "2026-12-27")])
        save_history([offer(price=799, dir="ccc", until="2027-01-03", **{"from": "2026-12-28", "to": "2027-01-03"})])
        self.assertEqual([r[1] for r in self.rows()], [919, 799])

    def test_undated_leaflet(self):
        undated = {"from": None, "to": None, "until": None}
        save_history([offer(**undated)])
        save_history([offer(price=888, dir="bbb", **undated)])  # egy másik hét: nem írja felül
        self.assertEqual(len(self.rows()), 2)
        save_history([offer(dir="ccc", until=None)])
        save_history([offer(dir="ccc", **undated)])  # idővel már nem olvasható ki a dátum
        self.assertEqual([r[2] for r in self.rows()], [None, None, "2026-12-21"])

    def publish(self, products):
        with patch.object(leaflet, "find_watched", return_value=[]), patch.object(leaflet, "find_pairs", return_value=[]), \
                patch("builtins.print"):
            publish(products, [], [])
        return json.loads((self.data / "products.json").read_text())

    def test_expired_leaflet_keeps_prices(self):
        self.publish([offer()])
        self.publish([])
        self.assertEqual(len(self.rows()), 1)

    def test_interrupted_write_keeps_old_data(self):
        save_history([offer()])
        before = self.rows()
        # A folyamat a törlés és az első új sor után, a tranzakció közepén hal meg.
        code = """if True:
            import os, sqlite3, sys, pathlib, leaflet, test_leaflet
            class Die: pass
            sqlite3.register_adapter(Die, lambda _: os._exit(7))
            leaflet.DATA = pathlib.Path(sys.argv[1])
            leaflet.save_history([test_leaflet.offer(price=1), test_leaflet.offer(price=Die())])"""
        run = subprocess.run([sys.executable, "-c", code, str(self.data)], cwd=Path(__file__).parent)
        self.assertEqual(run.returncode, 7)
        self.assertEqual(self.rows(), before)

    def test_bad_history_is_reported_not_replaced(self):
        file = self.data / "history.db"
        save_history([offer()])
        for broken in (b"nem adatbazis " * 100, b"", None):
            file.unlink() if broken is None else file.write_bytes(broken)
            for products in ([offer()], []):
                page = self.publish(products)
                self.assertEqual(len(page["products"]), len(products))
                self.assertIn("Ártörténet", page["errors"][0])
                self.assertEqual(file.read_bytes() if file.exists() else None, broken)


if __name__ == "__main__":
    unittest.main()
