import json, tempfile, threading, time, unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import fetch
import leaflet

from fetch import OWN_FILE, aldi_page, penny_dates, spar_page
from leaflet import tidy, locate, missing, per_unit, period, suspicious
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

    def test_fetch_error_shown_only_without_valid_leaflet(self):
        today, urls = date.today(), []

        def refuse(url):
            urls.append(url)
            raise OSError("403")
        with tempfile.TemporaryDirectory() as tmp, patch.object(fetch, "read", refuse), redirect_stderr(StringIO()) as log, \
                patch.multiple(fetch, lidl=lambda t: [], aldi=lambda t: [], penny=lambda t: []):
            (Path(tmp) / f"{today}_spar_{today}_x.pdf").touch()
            (Path(tmp) / f"{today + timedelta(9)}_interspar_{today + timedelta(3)}_x.pdf").touch()  # még nem érvényes
            self.assertEqual(fetch.fetch(Path(tmp)), ["INTERSPAR letöltés: 403"])
        self.assertIn("SPAR letöltés: 403 (van érvényes újság)", log.getvalue())
        self.assertEqual(len(urls), 1)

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

    def test_drop_expired(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(leaflet, "ROOT", Path(tmp)), patch.object(leaflet, "DATA", Path(tmp) / "data"):
            pdf = Path(tmp) / "pdfs/a.pdf"
            pdf.parent.mkdir()
            pdf.write_bytes(b"%PDF-")
            live, old = leaflet.data_dir(pdf), leaflet.DATA / "0123456789ab"
            for folder in (live, old):
                folder.mkdir(parents=True)
                (folder / "1.json").write_text("[]")
            (leaflet.DATA / "products.json").write_text("{}")
            leaflet.drop_expired()
            self.assertEqual({f.name for f in leaflet.DATA.iterdir()}, {live.name, "products.json"})
            self.assertTrue((live / "1.json").exists())

    def test_classify_rebuilds_old_cache(self):
        def ask(system, text, schema, model=None):
            return [{"id": 0, "group": "Édesség", "generic": " Tejcsokoládé "}]
        with tempfile.TemporaryDirectory() as tmp, patch.object(leaflet, "ROOT", Path(tmp)), patch.object(leaflet, "DATA", Path(tmp)), \
                patch.object(leaflet, "ask", ask), redirect_stdout(StringIO()):
            (Path(tmp) / "groups.txt").write_text("Édesség: csoki\n")
            (Path(tmp) / "groups.json").write_text(json.dumps({"lines": ["Édesség: csoki"], "map": {"Milka tejcsokoládé": "Egyéb"}}))
            products = [dict(brand="Milka", name="tejcsokoládé")]
            leaflet.classify(products)
            self.assertEqual((products[0]["group"], products[0]["generic"]), ("Édesség", "tejcsokoládé"))
            cache = json.loads((Path(tmp) / "groups.json").read_text())
            self.assertEqual(cache["generic"], {"Milka tejcsokoládé": "tejcsokoládé"})


class Watch(unittest.TestCase):
    """POST /watch valódi kiszolgálón, AI-hívás nélkül."""
    start = "Kávé\r\n  pezsgő 1500 Ft alatt  \nsör"  # CRLF, szóközök, záró sortörés nélkül

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.file = root / "watch.txt"
        self.file.write_bytes(self.start.encode())
        product = dict(brand=None, name="tej", size=None, price=1, store="Lidl", check=False)
        (root / "products.json").write_text(json.dumps({"products": [product], "groups": [], "load_errors": []}))
        self.ask = lambda *a: time.sleep(.05) or []
        for p in (patch.object(leaflet, "ROOT", root), patch.object(leaflet, "DATA", root),
                  patch.object(leaflet, "ask", lambda *a: self.ask(*a)), redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)
        server = ThreadingHTTPServer(("127.0.0.1", 0), leaflet.Handler)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port, self.data = server.server_port, root / "products.json"

    def post(self, body):
        c = HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", "/watch", body if isinstance(body, str) else json.dumps(body), {"Content-Type": "application/json"})
        status = c.getresponse().status
        c.close()
        return status

    def names(self):
        return [w["name"] for w in json.loads(self.data.read_text())["watch"]]

    def test_add_then_remove(self):
        self.assertEqual(self.post({"add": "tej"}), 204)
        self.assertEqual(self.file.read_bytes(), (self.start + "\ntej").encode())
        self.assertEqual(self.post({"add": "Tej"}), 204)
        self.assertEqual(self.file.read_bytes(), (self.start + "\ntej").encode())
        self.assertEqual(self.post({"remove": "tej"}), 204)
        self.assertEqual(self.file.read_bytes(), self.start.encode())
        self.assertEqual(self.post({"remove": "kávé"}), 204)
        self.assertEqual(self.file.read_bytes(), "  pezsgő 1500 Ft alatt  \nsör".encode())
        self.file.write_bytes(b"a\n")
        self.post({"add": "tej"})
        self.assertEqual(self.file.read_bytes(), b"a\ntej\n")
        self.post({"remove": "tej"})
        self.assertEqual(self.file.read_bytes(), b"a\n")

    def test_parallel_adds(self):
        threads = [threading.Thread(target=self.post, args=({"add": n},)) for n in ("tej", "vaj")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(set(self.file.read_text().splitlines()[3:]), {"tej", "vaj"})
        self.assertEqual(set(self.names()[3:]), {"tej", "vaj"})

    def test_failed_save_rolls_back(self):
        with patch.object(leaflet, "publish", side_effect=OSError("tele a lemez")):
            for body in ({"add": "tej"}, {"remove": "sör"}, {"text": "más"}):
                self.assertEqual(self.post(body), 500, body)
                self.assertEqual(self.file.read_bytes(), self.start.encode(), body)

    def test_failed_match_keeps_entries(self):
        def fail(*a):
            raise RuntimeError("elfogyott a keret")
        self.ask = fail
        self.assertEqual(self.post({"add": "tej"}), 204)
        self.assertEqual(self.names(), ["Kávé", "pezsgő 1500 Ft alatt", "sör", "tej"])

    def test_invalid_input(self):
        for body in ({"add": ""}, {"add": "  "}, {"add": "a\nb"}, {"add": "a\u2028b"}, {"add": "x" * 101}, {"add": 5},
                     {"add": None}, {"remove": ["sör"]}, {"add": "a", "remove": "b"}, {"other": "a"}, {}, [1], "nem json",
                     {"add": "a", "base": ""}, {"text": "a", "base": 5}):
            self.assertEqual(self.post(body), 400, body)
            self.assertEqual(self.file.read_bytes(), self.start.encode(), body)

    def test_stale_text_save_conflicts(self):
        base = "\n".join(leaflet.watch_lines())
        self.assertEqual(self.post({"add": "tej"}), 204)
        after = self.file.read_bytes()
        self.assertEqual(self.post({"text": "kávé", "base": base}), 409)
        self.assertEqual(self.file.read_bytes(), after)
        self.assertEqual(self.post({"text": "kávé", "base": base + "\ntej"}), 204)
        self.assertEqual(self.file.read_bytes(), "kávé\n".encode())

    def test_symlinked_file_is_replaced_at_its_target(self):
        target = self.file.parent / "volume" / "watch.txt"
        target.parent.mkdir()
        self.file.rename(target)
        self.file.symlink_to(target)
        inode = target.stat().st_ino
        self.assertEqual(self.post({"add": "tej"}), 204)
        self.assertTrue(self.file.is_symlink())
        self.assertEqual(target.read_bytes(), (self.start + "\ntej").encode())
        # Új fájl került a helyére, nem helyben íródott felül.
        self.assertNotEqual(target.stat().st_ino, inode)

    def test_failing_print_leaves_no_phantom_entry(self):
        def fail_summary(*a, **kw):
            if "termék" in str(a[0]):
                raise OSError("eltört a kimenet")
        before = self.data.read_bytes()
        with patch.object(leaflet, "print", fail_summary, create=True):
            self.assertEqual(self.post({"add": "tej"}), 500)
        self.assertEqual(self.file.read_bytes(), self.start.encode())
        self.assertEqual(self.data.read_bytes(), before)

    def test_rollback_needs_no_disk_space(self):
        def publish_on_full_disk(*a):
            full = patch.object(Path, "write_bytes", side_effect=OSError(28, "nincs hely"))
            full.start()
            self.addCleanup(full.stop)
            raise OSError(28, "nincs hely")
        with patch.object(leaflet, "publish", publish_on_full_disk):
            self.assertEqual(self.post({"remove": "sör"}), 500)
        self.assertEqual(self.file.read_bytes(), self.start.encode())
        self.assertEqual({f.name for f in self.file.parent.iterdir()}, {"watch.txt", "products.json"})

    def test_failed_rollback_keeps_backup(self):
        def publish(*a):
            broken = patch.object(Path, "replace", side_effect=OSError(5, "lemezhiba"))
            broken.start()
            self.addCleanup(broken.stop)
            raise OSError(5, "lemezhiba")
        with patch.object(leaflet, "publish", publish):
            self.assertEqual(self.post({"remove": "sör"}), 500)
        self.assertEqual((self.file.parent / "watch.txt.bak").read_bytes(), self.start.encode())

    def test_first_save_without_watch_file(self):
        self.file.unlink()
        self.assertEqual(self.post({"add": "tej"}), 204)
        self.assertEqual(self.file.read_bytes(), b"tej\n")
        self.assertEqual({f.name for f in self.file.parent.iterdir()} - {"watch.json"}, {"watch.txt", "products.json"})

    def test_blank_lines_survive(self):
        for start in ("sör\n\n", "sör\n\nbor", "sör\n  ", "\n"):
            added = leaflet.edit_watch(start, True, "tej")
            self.assertEqual(leaflet.edit_watch(added, False, "tej"), start, repr(start))
        self.assertEqual(leaflet.edit_watch("sör\n\ntej", False, "tej"), "sör\n\n")

    def test_text_save(self):
        self.assertEqual(self.post({"text": " a\nb \n\n"}), 204)
        self.assertEqual(self.file.read_bytes(), b"a\nb\n")


class Hidden(unittest.TestCase):
    """POST /hidden valódi kiszolgálón, AI-hívás nélkül."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "hidden.json"
        for p in (patch.object(leaflet, "ROOT", self.root), patch.object(leaflet, "DATA", self.root),
                  patch.object(leaflet, "ask", side_effect=AssertionError("AI-hívás")), redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)
        server = ThreadingHTTPServer(("127.0.0.1", 0), leaflet.Handler)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def post(self, body, content_type="application/json"):
        c = HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", "/hidden", body if isinstance(body, str) else json.dumps(body), {"Content-Type": content_type})
        status = c.getresponse().status
        c.close()
        return status

    def hidden(self):
        state = leaflet.read_hidden()
        return state["groups"], [p["key"] for p in state["products"]]

    def test_hide_then_restore(self):
        self.assertEqual(self.post({"group": "Édesség", "hidden": True}), 200)
        self.assertEqual(self.post({"product": "milka tejcsokoládé", "name": "Milka tejcsokoládé", "hidden": True}), 200)
        self.assertEqual(self.post({"group": "Édesség", "hidden": True}), 200)
        self.assertEqual(self.hidden(), (["Édesség"], ["milka tejcsokoládé"]))
        self.assertEqual(self.post({"product": "MILKA  Tejcsokoládé *", "name": "x", "hidden": False}), 200)
        self.assertEqual(self.post({"group": "Édesség", "hidden": False}), 200)
        self.assertEqual(self.hidden(), ([], []))

    def test_stays_hidden_after_new_data(self):
        def published(*products):
            leaflet.publish([dict(p, check=False) for p in products], [], [])
            return json.loads((self.root / "products.json").read_text())["products"]
        (self.root / "watch.txt").write_text("")
        with patch.object(leaflet, "find_pairs", return_value=[]):
            first, = published(dict(brand="Milka", name="tejcsokoládé", store="Lidl"))
            self.assertEqual(self.post({"product": first["key"], "name": "Milka tejcsokoládé", "hidden": True}), 200)
            later = published(dict(brand=None, name="tej", store="Lidl"),
                              dict(brand="MILKA", name="Milka  TEJCSOKOLÁDÉ*", store="ALDI"))
        self.assertEqual([p["key"] in self.hidden()[1] for p in later], [False, True])

    def test_old_products_get_keys(self):
        (self.root / "products.json").write_text(json.dumps({"products": [dict(brand="Milka", name="Tej *")]}))
        leaflet.add_keys()
        self.assertEqual(json.loads((self.root / "products.json").read_text())["products"][0]["key"], "milka tej")

    def test_parallel_hides(self):
        write = leaflet.write_atomic

        def slow(*a):
            time.sleep(.05)
            write(*a)
        with patch.object(leaflet, "write_atomic", slow), leaflet.LOCK:  # a figyelőlista mentése közben is megy
            threads = [threading.Thread(target=self.post, args=({"group": g, "hidden": True},)) for g in "abcd"]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(sorted(self.hidden()[0]), list("abcd"))

    def test_failed_write_keeps_file(self):
        self.post({"group": "a", "hidden": True})
        before = self.file.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError(28, "nincs hely")):
            self.assertEqual(self.post({"group": "b", "hidden": True}), 500)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual([f.name for f in self.root.iterdir()], ["hidden.json"])

    def test_invalid_input(self):
        ok = {"product": "tej", "name": "Tej", "hidden": True}
        for body in ({}, [1], 5, "nem json", {"group": "a"}, {"group": "", "hidden": True}, {"group": "a\nb", "hidden": True},
                     {"group": "a", "hidden": 1}, {"group": 5, "hidden": True}, {"group": "a", "product": "b", "hidden": True},
                     {"product": "tej", "hidden": True}, dict(ok, product="*"), dict(ok, name="x" * 301), dict(ok, name=None),
                     dict(ok, extra=1), dict(ok, product="\ud800")):
            self.assertEqual(self.post(body), 400, body)
        self.assertEqual(self.post(ok, "text/plain"), 400)
        self.assertFalse(self.file.exists())
        self.assertEqual(self.post(ok), 200)

    def test_corrupt_file_is_not_overwritten(self):
        for broken in (b"{nem json", b"[]", b'{"groups": "a", "products": []}', b'{"groups": [], "products": ["a"]}'):
            self.file.write_bytes(broken)
            self.assertEqual(self.post({"group": "a", "hidden": True}), 500, broken)
            self.assertEqual(self.file.read_bytes(), broken)

    def test_survives_drop_expired(self):
        self.post({"group": "a", "hidden": True})
        (self.root / "pdfs").mkdir()
        (self.root / "0123456789ab").mkdir()
        leaflet.drop_expired()
        self.assertEqual(self.hidden(), (["a"], []))
        self.assertFalse((self.root / "0123456789ab").exists())


if __name__ == "__main__":
    unittest.main()
