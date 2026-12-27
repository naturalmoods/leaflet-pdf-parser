#!/usr/bin/env python3
"""Friss újságok letöltése -> termékek árral -> figyelt és összehasonlított termékek -> böngészhető oldal.
Használat: ./leaflet.py [--no-serve]   (--no-serve: egyszer frissít, aztán kilép)"""
import hashlib, html, json, os, re, shutil, subprocess, sys, threading, time, unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fetch import MONTHS, OWN_FILE, STORES, fetch
from photos import decorations, gap, images, photo_boxes, photo_is_above, price_box, text_boxes, words

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
PORT = 8123
MODEL = "haiku"
SMART_MODEL = "sonnet"  # hibásnak jelzett oldalak, figyelt termékek, összehasonlítás
REFRESH_HOURS = 6
OTHER = "Egyéb"

STR, INT = {"type": ["string", "null"]}, {"type": ["integer", "null"]}


def list_schema(props):
    item = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return {"type": "object", "properties": {"items": {"type": "array", "items": item}},
            "required": ["items"], "additionalProperties": False}


PRODUCTS = list_schema(dict(
    article=STR, brand=STR, name={"type": "string"}, size=STR, price={"type": "integer"}, price_unit=STR,
    old_price=INT, app_price={"type": "boolean"}, unit_price=STR, valid=STR))

EXTRACT = """You extract products from one page of a Hungarian supermarket leaflet. The input is `pdftotext -layout` output: columns are side by side, so use horizontal position to match each price to its product. Large prices may be split over lines.
One entry per offered product with a price; skip slogans and legal text. No products on the page = empty list.
Copy Hungarian text exactly, but undo line-break hyphenation and letter-spacing.
price = the big current price in Ft. old_price = struck-through or "Normál ár" price. app_price = true only if the price needs a loyalty app or card (Lidl Plus, MYSPAR ÁR, PENNY Kártya, Clubcard); then price is that lower price. If a lower price needs buying several pieces, price is the price of a single piece.
price_unit = what the price is for: db, kg, csomag, ... unit_price = printed price per kg/l/db for the current price, e.g. "2 745 Ft/kg" for a printed "2.745 Ft/1 kg".
article = article number(s) as printed. valid = the validity text that applies to this product, dates included; if the page has several periods, only the one printed above the product's column or section. Unknown = null."""

CLASSIFY = """You sort Hungarian supermarket products into the user's product groups. Each input line is `id<TAB>product`. Return every id once, with the exact group name that fits best, or "%s" if none fits.
Also return generic: the short Hungarian word or phrase a shopper would write on a shopping list for this kind of product. Lowercase, no brand or product line name, no size or pack, no flavour list, no "többféle" ("Milka tejcsokoládé" -> "tejcsokoládé", "KÁVÉ classic" -> "kávé").
Groups (name: what belongs there):
%s"""

WATCH = """Match supermarket products to a shopper's watch list. Each input line is `id<TAB>product<TAB>size<TAB>price Ft`. For every watch entry return the ids of the products the shopper would want to see for it: the thing itself in any brand or pack, respecting every condition in the entry. Not products that only contain it, go with it, or share a word with it (for "kávé": coffee, not coffee cups or coffee-flavoured dessert). A product may match several entries; an entry with no match gets an empty list.
Watch list (number: entry):
%s"""

PAIRS = """You compare Hungarian supermarkets' offers. Each line is `id<TAB>store<TAB>product<TAB>size`. Find sets of products a shopper would treat as the same item: same kind, same variety and same form, where only the brand or pack size may differ (e.g. two store-brand trappista cheeses; two klementin offers; the same branded beer). Not enough: merely the same category (two different cheeses, two different chocolates, minced pork and pork chop). If the very same branded product is offered by several stores, make a set of only that product. Each set must contain products from at least two stores. Most products have no pair; leave them out. No sets = empty list. name = short Hungarian name of the shared item."""

IDS = {"type": "array", "items": {"type": "integer"}}


def ask(system, text, schema, model=MODEL):
    r = subprocess.run(
        ["claude", "-p", "--model", model, "--tools", "", "--strict-mcp-config", "--setting-sources", "",
         "--no-session-persistence", "--output-format", "json", "--system-prompt", system,
         "--json-schema", json.dumps(schema)],
        input=text, capture_output=True, text=True, timeout=900)
    try:
        out = json.loads(r.stdout)
        out = out[-1] if isinstance(out, list) else out
        return out["structured_output"]["items"]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError(f"claude: {(r.stdout or r.stderr)[-300:]}") from None


def pdftotext(pdf, page, mode):
    return subprocess.run(["pdftotext", mode, "-f", str(page), "-l", str(page), pdf, "-"],
                          capture_output=True, text=True, check=True).stdout


def digits(s):
    return re.sub(r"\D", "", str(s))


def number(s):
    return float(re.sub(r"\s", "", s).replace(",", "."))


def amount(size):
    """"4 x 100 g" -> (0.4, "kg"). Összetett kiszerelésnél None."""
    m = re.match(r"(?:(\d+)\s*x\s*)?(\d+(?:,\d+)?)\s*(kg|g|ml|cl|l)\b(?!.*(?:\d|töltőtömeg))", size or "")
    if m:
        factor, unit = {"kg": (1, "kg"), "g": (.001, "kg"), "l": (1, "l"), "cl": (.01, "l"), "ml": (.001, "l")}[m[3]]
        return int(m[1] or 1) * number(m[2]) * factor, unit


def unit_price_differs(p):
    """Igaz, ha az ár / kiszerelés nem adja ki a nyomtatott Ft/kg vagy Ft/l árat."""
    size = amount(p["size"])
    unit = re.fullmatch(r"([\d\s]+(?:,\d+)?)\s*Ft/(?:kg|l)", p["unit_price"] or "")
    return bool(size and unit and abs(p["price"] - size[0] * number(unit[1])) > .02 * p["price"])


def per_unit(p):
    """Összehasonlítható ár: (Ft, "kg" | "l" | "db") vagy None."""
    m = re.fullmatch(r"([\d\s,/]+?)\s*Ft\s*/\s*(kg|l|db|darab)", p["unit_price"] or "")
    unit = "db" if m and m[2] == "darab" else m and m[2]
    size = amount(p["size"])
    if m and not (unit == "db" and size):
        return min(number(n) for n in m[1].split("/") if n.strip()), unit
    if size and size[0]:
        return round(p["price"] / size[0], 2), size[1]
    unit = (p["price_unit"] or "").strip("/ ")
    if unit in ("kg", "l", "db", "darab"):
        return p["price"], "db" if unit == "darab" else unit


def period(valid, today):
    """"12. 27. vasárnaptól 01. 03-ig" -> (kezdet, vég) ISO-dátumként; ami nem olvasható ki, None."""
    text = re.sub(r"20\d\d[./]", "", valid or "").lower()
    for n, month in enumerate(MONTHS, 1):
        text = re.sub(rf"\b{month} (?=\d)", f"{n}.", text)
    # "12. 18–20." -> "12.18. - 12.20."
    text = re.sub(r"(?<![\d.])(\d{1,2})\.\s?(\d{1,2})\s?[-–]\s?(\d{1,2})\.(?!\s?\d)", r"\1.\2. - \1.\3.", text)
    found = []
    for m in re.finditer(r"(?<!\d)(\d{1,2})\.\s?(\d{1,2})(?!\d)", text):
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                day = date(year, int(m[1]), int(m[2]))
            except ValueError:
                continue
            if abs(day - today) <= timedelta(60):
                found.append((day, m))
    if not found or len(found) > 2:
        return None, None
    first, last = found[0], found[-1]
    until = re.match(r"\.?\s*[-–]?\s*\w*ig\b", text[last[1].end():], re.I)
    if len(found) == 2:
        # Két kezdőnap: a korábbi az előző újságból bennmaradt rejtett szöveg.
        if re.match(r"\.?\s*\w*t[óő]l\b", text[last[1].end():], re.I):
            return max(first[0], last[0]).isoformat(), None
        until = until or re.match(r"\.?\s*között", text[last[1].end():]) or re.fullmatch(r"\.?,?\s*(?:\w+\s*)?[-–]\s*", text[first[1].end():last[1].start()])
        return first[0].isoformat(), last[0].isoformat() if until and last[0] >= first[0] else None
    return (None, first[0].isoformat()) if until else (first[0].isoformat(), None)


def suspicious(p, text):
    """Az ár vagy cikkszám nincs az oldal szövegében, a régi ár nem magasabb, vagy az egységár nem jön ki."""
    flat = re.sub(r"(?<=\d)[ \u00a0\u202f.](?=\d{3}(?!\d))", "", text)
    numbers = set(re.findall(r"\d+", flat)) | set(re.findall(r"\d+", text))
    wanted = [str(p["price"])] + ([str(p["old_price"])] if p["old_price"] else []) + re.findall(r"\d+", p["article"] or "")
    return unit_price_differs(p) or any(n not in numbers for n in wanted) or bool(p["old_price"] and p["old_price"] <= p["price"])


def missing(items, text):
    """Önálló 5-7 jegyű számok (cikkszámok) az oldalon, amelyekhez nincs termék."""
    known = {n for p in items for n in re.findall(r"\d+", f"{p['article']} {p['price']} {p['old_price']}")}
    return set(re.findall(r"(?<!\S)\d{5,7}(?!\S)(?!\s*Ft)", text)) - known


def tidy(items):
    """"(3.998,86 Ft/1 kg)" -> "3998,86 Ft/kg"."""
    for p in items:
        for key in ("size", "unit_price"):
            p[key] = p[key] and re.sub(r"\bliter\b", "l", p[key])
        if p["unit_price"]:
            p["unit_price"] = re.sub(r"/\s*1\s*(?=[a-z])", "/", re.sub(r"(?<=\d)\.(?=\d{3})", "", p["unit_price"])).strip("()")
    return items


def problems(items, text):
    return len(missing(items, text)) + sum(suspicious(p, text) for p in items)


def locate(bbox, article, name="", price=None):
    """A cikkszám, ennek híján a név alatti sor helye az oldalon 0..1 arányban, vagy None."""
    w, h = map(float, re.search(r'<page width="([\d.]+)" height="([\d.]+)"', bbox).groups())
    first = re.search(r"\d+", article or "")
    for x, y, word in re.findall(r'<word xMin="([-\d.]+)" yMin="([-\d.]+)"[^>]*>(.*?)</word>', bbox):
        if first and digits(html.unescape(word)) == first[0]:
            return [round(float(x) / w, 4), round(float(y) / h, 4)]
    word_list, height = words(bbox)
    plain = [re.sub(r"\W", "", t).lower() for _, t in word_list]
    wanted = [t for t in (re.sub(r"\W", "", t).lower() for t in name.split()) if t]
    best = None
    for i, t in enumerate(plain):
        if first or not wanted or t not in wanted[:3]:
            continue
        r = word_list[i][0]
        close = {plain[j] for j, (q, _) in enumerate(word_list) if gap(q, r) < .12}
        cost = price_box(word_list, price, r)
        score = (len(close & set(wanted)), -gap(cost, r) if cost else -1, -r[1])
        if best is None or score > best[0]:
            best = score, r
    if best:
        x, y = best[1][:2]
        # A cikkszám a név alatt szokott állni, a fotókeresés is onnan számol.
        return [round(x, 4), round(min(y + .05, height) / height, 4)]


def do_page(pdf, out, page):
    target = out / f"{page}.json"
    if target.exists():
        return
    subprocess.run(["pdftoppm", "-jpeg", "-singlefile", "-scale-to", "1600", "-f", str(page), "-l", str(page),
                    pdf, out / str(page)], check=True, capture_output=True)
    text = pdftotext(pdf, page, "-layout")
    items = tidy(ask(EXTRACT, text, PRODUCTS)) if re.search(r"\d", text) else []
    if problems(items, text):
        items = min(items, tidy(ask(EXTRACT, text, PRODUCTS, SMART_MODEL)), key=lambda i: problems(i, text))
    if lost := missing(items, text):
        print(f"\n{pdf.name} {page}. oldal: termék nélküli cikkszám: {', '.join(sorted(lost))}", file=sys.stderr)
    bbox = pdftotext(pdf, page, "-bbox")
    for p in items:
        p.update(page=page, pos=locate(bbox, p["article"], label(p), p["price"]), check=suspicious(p, text))
    target.write_text(json.dumps(items, ensure_ascii=False, indent=1))


def do_images(pdf, out, page):
    data = {"bbox": pdftotext(pdf, page, "-bbox"), "images": images(pdf, page, out)}
    (out / f"{page}.photos").write_text(json.dumps(data))


def add_photos(out, pages):
    """Oldalanként a termékek a fotójuk helyével."""
    layouts = {n: json.loads((out / f"{n}.photos").read_text()) for n in pages if (out / f"{n}.photos").exists()}
    decor = decorations([l["images"] for l in layouts.values()])
    items_of = {n: json.loads((out / f"{n}.json").read_text()) for n in pages if (out / f"{n}.json").exists()}
    layout_of = {n: (*text_boxes(items, layouts[n]["bbox"]), [(*i[:4], i[5]) for i in layouts[n]["images"] if i[4] not in decor])
                 for n, items in items_of.items() if n in layouts}
    above = photo_is_above(layout_of.values())
    for n, items in items_of.items():
        boxes, cuts = photo_boxes(*layout_of[n], above) if n in layout_of else ([None] * len(items), [[]] * len(items))
        cells = out / f"{n}.cells"
        for i, cell in enumerate(json.loads(cells.read_text()) if cells.exists() else []):
            if cell:
                boxes[i], cuts[i] = cell[1:], [cell]
        yield from (dict(p, photo=box, cut=cut) for p, box, cut in zip(items, boxes, cuts))


def cut_flat_pages():
    """A lapos oldalképekből (Penny) helyi modell vágja ki a termékeket, oldalanként kb. fél perc. Igaz, ha lett új kivágás."""
    python, done = ROOT / ".venv/bin/python", False
    for pdf in sorted((ROOT / "pdfs").glob("*_penny_*.pdf")) if python.exists() else []:
        out = data_dir(pdf)
        todo = sorted((int(f.stem) for f in out.glob("*.photos") if f.with_suffix(".json").exists() and not f.with_suffix(".cells").exists()))
        if todo:
            print(f"{pdf.name}: termékek kivágása, {len(todo)} oldal", flush=True)
            done = True
            if subprocess.run([python, ROOT / "cutout.py", pdf, out, *map(str, todo)]).returncode:
                print(f"HIBA {pdf.name}: nem minden oldal kivágása sikerült, a következő frissítés újrapróbálja", file=sys.stderr, flush=True)
    return done


def run_all(label, jobs):
    """jobs: (név, függvény) párok. A hibás feladat nem állítja meg a többit; visszaadja a hibák számát."""
    failed = 0
    with ThreadPoolExecutor(6) as ex:
        futures = {ex.submit(fn): name for name, fn in jobs}
        for n, f in enumerate(as_completed(futures), 1):
            try:
                f.result()
            except Exception as e:
                failed += 1
                print(f"\nHIBA {futures[f]}: {e}", file=sys.stderr)
            print(f"\r{label}: {n}/{len(futures)}", end="", flush=True)
    if jobs:
        print()
    return failed


def data_dir(pdf):
    with pdf.open("rb") as f:
        return DATA / hashlib.file_digest(f, "sha256").hexdigest()[:12]


def extract(pdf):
    out = data_dir(pdf)
    out.mkdir(parents=True, exist_ok=True)
    info = subprocess.run(["pdfinfo", pdf], capture_output=True, text=True, check=True).stdout
    pages = range(1, int(re.search(r"Pages:\s+(\d+)", info)[1]) + 1)
    failed = run_all(pdf.name, [(f"{pdf.name} {p}. oldal", lambda p=p: do_page(pdf, out, p))
                                for p in pages if not (out / f"{p}.json").exists()])
    failed += run_all("Fotók", [(f"{pdf.name} {p}. oldal fotói", lambda p=p: do_images(pdf, out, p))
                                for p in pages if not (out / f"{p}.photos").exists()])
    if own := OWN_FILE.fullmatch(pdf.name):
        store = STORES[own[2]]
    else:
        text = subprocess.run(["pdftotext", pdf, "-"], capture_output=True, text=True).stdout.lower()
        seen = {name: len(re.findall(rf"\b{key}\b", text)) for key, name in STORES.items()}
        store = max(seen, key=seen.get) if any(seen.values()) else pdf.stem
    products = [dict(p, store=store, dir=out.name) for p in add_photos(out, pages)]
    return products, failed


def label(p):
    brand = p["brand"] or ""
    return " ".join((p["name"] if p["name"].lower().startswith(brand.lower()) else f"{brand} {p['name']}").split())


def product_key(name):
    """Elrejtéskor ez azonosítja a terméket: bolttól, kiszereléstől, kis- és nagybetűtől és záró csillagtól függetlenül."""
    return " ".join(name.split()).rstrip("* ").casefold()


def add_keys():
    """A régebbi products.json termékein még nincs kulcs, a lapnak pedig az első frissítés előtt is kell."""
    file = DATA / "products.json"
    if not file.exists():
        return
    data = json.loads(file.read_bytes())
    for p in data["products"]:
        p["key"] = product_key(label(p))
    write_atomic(file, json.dumps(data, ensure_ascii=False, indent=1).encode())


def read_hidden():
    """Hibás fájlnál kivételt dob, hogy a következő elrejtés ne írja felül."""
    file = DATA / "hidden.json"
    if not file.exists():
        return {"groups": [], "products": []}
    state = json.loads(file.read_bytes())
    if not (isinstance(state, dict) and isinstance(state.get("groups"), list) and isinstance(state.get("products"), list)
            and all(isinstance(g, str) for g in state["groups"])
            and all(isinstance(p, dict) and isinstance(p.get("key"), str) and isinstance(p.get("name"), str) for p in state["products"])):
        raise ValueError("hibás hidden.json")
    return state


def edit_hidden(body):
    """Egy csoport vagy termék elrejtése, illetve visszahozása a lemezen lévő aktuális listában."""
    with HIDDEN_LOCK:
        state = read_hidden()
        if "group" in body:
            kind, item = "groups", body["group"]
            rest = [g for g in state[kind] if g != item]
        else:
            kind, item = "products", {"key": product_key(body["product"]), "name": body["name"]}
            rest = [p for p in state[kind] if p["key"] != item["key"]]
        state[kind] = rest + [item] if body["hidden"] else rest
        write_atomic(DATA / "hidden.json", json.dumps(state, ensure_ascii=False, indent=1).encode())
    return state


def classify(products):
    lines = [l.strip() for l in (ROOT / "groups.txt").read_text().splitlines()]
    lines = [l for l in lines if l and not l.startswith("#")]
    names = [l.split(":")[0].strip() for l in lines] + [OTHER]
    cache_file = DATA / "groups.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    if cache.get("lines") != lines or "generic" not in cache:
        cache = {"lines": lines, "map": {}, "generic": {}}
    todo = sorted({label(p) for p in products} - cache["map"].keys())
    schema = list_schema({"id": {"type": "integer"}, "group": {"type": "string", "enum": names},
                          "generic": {"type": "string"}})

    def batch(chunk):
        text = "\n".join(f"{i}\t{t}" for i, t in enumerate(chunk))
        for a in ask(CLASSIFY % (OTHER, "\n".join(lines)), text, schema):
            if 0 <= a["id"] < len(chunk):
                cache["map"][chunk[a["id"]]] = a["group"]
                cache["generic"][chunk[a["id"]]] = " ".join(a["generic"].split()).lower()

    chunks = [todo[i:i + 60] for i in range(0, len(todo), 60)]
    failed = run_all("Csoportosítás", [(f"csoportosítás {i}", lambda c=c: batch(c)) for i, c in enumerate(chunks, 1)])
    cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
    for p in products:
        p["group"] = cache["map"].get(label(p), OTHER)
        p["generic"] = cache["generic"].get(label(p), "")
    return names, failed


def cached_ask(kind, system, text, schema):
    """Egy teljes lista egy hívásban; csak akkor fut újra, ha a bemenet változott."""
    file = DATA / f"{kind}.json"
    key = hashlib.sha256(f"{SMART_MODEL}\n{system}\n{text}".encode()).hexdigest()
    if file.exists() and (old := json.loads(file.read_text()))["key"] == key:
        return old["items"]
    print(f"Egyeztetés: {kind}", flush=True)
    items = ask(system, text, schema, SMART_MODEL)
    file.write_text(json.dumps({"key": key, "items": items}, ensure_ascii=False))
    return items


def entries(text):
    return [l.strip() for l in text.splitlines() if l.strip()]


def watch_lines():
    return entries((ROOT / "watch.txt").read_text())


def write_atomic(file, data):
    # Dockerben a watch.txt a data kötetre mutató link: a célfájlt kell cserélni, nem a linket.
    real = file.resolve()
    part = real.with_name(real.name + ".part")
    try:
        part.write_bytes(data)
        if real.exists():
            shutil.copymode(real, part)
        part.replace(real)
    finally:
        part.unlink(missing_ok=True)


def edit_watch(text, add, name):
    """Egy tétel felvétele vagy törlése; a többi sor bájtra pontosan marad."""
    rows = text.splitlines(keepends=True)
    kept = [r for r in rows if r.strip().casefold() != name.casefold()]
    # Ha az utolsó sor végén nem volt sortörés, felvétel és törlés után se legyen.
    open_end = bool(rows) and not rows[-1].endswith(("\n", "\r"))
    if add:
        if len(kept) < len(rows):
            return text
        return f"{text}\n{name}" if open_end else f"{text}{name}\n"
    # Üres sorról nem vesszük le a sortörést, mert azzal maga a sor tűnne el.
    if open_end and kept and kept[-1] != rows[-1] and kept[-1].rstrip("\r\n"):
        kept[-1] = kept[-1].rstrip("\r\n")
    return "".join(kept)


def find_watched(products):
    lines = watch_lines()
    if not lines or not products:
        return [{"name": l, "ids": []} for l in lines]
    text = "\n".join(f"{i}\t{label(p)}\t{p['size'] or ''}\t{p['price']}" for i, p in enumerate(products))
    items = cached_ask("watch", WATCH % "\n".join(f"{i}: {l}" for i, l in enumerate(lines)), text,
                       list_schema({"entry": {"type": "integer"}, "ids": IDS}))
    return [{"name": l, "ids": sorted({n for x in items if x["entry"] == i for n in x["ids"] if 0 <= n < len(products)})}
            for i, l in enumerate(lines)]


def chain(p):
    """A SPAR és az INTERSPAR újságja nagyrészt ugyanaz, egymással nem érdemes párba állítani."""
    return "SPAR" if p["store"] == "INTERSPAR" else p["store"]


def find_pairs(products):
    if len({chain(p) for p in products}) < 2:
        return []
    lines = {}
    for n, p in enumerate(products):
        lines.setdefault(f"{chain(p)}\t{label(p)}\t{p['size'] or ''}".lower(), []).append(n)
    same = list(lines.values())
    text = "\n".join(f"{i}\t{t}" for i, t in enumerate(lines))
    pairs = [{"name": x["name"], "ids": sorted({n for i in x["ids"] if 0 <= i < len(same) for n in same[i]})}
             for x in cached_ask("pairs", PAIRS, text, list_schema({"name": {"type": "string"}, "ids": IDS}))]
    return [x for x in pairs if len({chain(products[n]) for n in x["ids"]}) > 1]


STATIC = {"/": "index.html", **{f"/static/{n}": f"static/{n}" for n in (
    "app.css", *(f"{s}.png" for s in STORES), "geist-latin-wght-normal.woff2", "geist-latin-ext-wght-normal.woff2")}}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a):
        super().__init__(*a, directory=DATA)

    def translate_path(self, path):
        own = STATIC.get(path.split("?")[0])
        return str(ROOT / own) if own else super().translate_path(path)

    def do_POST(self):
        # A JSON-típus megkövetelése kizárja, hogy idegen weboldal küldjön ide kérést.
        size = int(self.headers.get("Content-Length") or 0)
        if self.path not in ("/watch", "/hidden") or self.headers.get_content_type() != "application/json" or not 0 < size < 20000:
            return self.send_error(400)
        if self.path == "/hidden":
            return self.post_hidden(self.rfile.read(size))
        try:
            body = json.loads(self.rfile.read(size))
            # base: az a lista, amelyből a teljes mentés szövege készült.
            base = body.pop("base", None)
            (key, value), = body.items()
            value = value.strip()
            if base is not None and not (key == "text" and isinstance(base, str)):
                raise ValueError("base")
            if key != "text" and not (key in ("add", "remove") and 0 < len(value) <= 100 and value.isprintable()):
                raise ValueError(key)
        except (ValueError, AttributeError, TypeError):
            return self.send_error(400)
        try:
            with LOCK:
                file = ROOT / "watch.txt"
                old = file.read_bytes() if file.exists() else b""
                current = entries(old.decode())
                conflict = base is not None and entries(base) != current
                if not conflict:
                    new = value + "\n" if key == "text" else edit_watch(old.decode(), key == "add", value)
                    last = json.loads((DATA / "products.json").read_text())
                    # A régi tartalom előre lemezre kerül: tele lemeznél a visszaállítás csak átnevezés lehet.
                    real = file.resolve()
                    backup = real.with_name(real.name + ".bak")
                    write_atomic(backup, old)
                    if real.exists():
                        shutil.copymode(real, backup)
                    try:
                        write_atomic(file, new.encode())
                        publish(last["products"], last["groups"], last["load_errors"])
                    except Exception:
                        # Ha ez sem sikerül, a .bak megmarad, benne a régi lista.
                        backup.replace(real)
                        raise
                    backup.unlink()
        except Exception as e:
            print(f"HIBA figyelőlista: {e}", file=sys.stderr)
            return self.send_error(500)
        if not conflict:
            self.send_response(204)
            return self.end_headers()
        self.send_json(409, {"lines": current})

    def post_hidden(self, raw):
        try:
            body = json.loads(raw)
            names = {"group"} if "group" in body else {"product", "name"}
            if set(body) != names | {"hidden"} or not isinstance(body["hidden"], bool):
                raise ValueError("mezők")
            for value in (body[n] for n in names):
                if not (isinstance(value, str) and product_key(value) and len(value) <= 300
                        and not any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in value)):
                    raise ValueError("érték")
        except (ValueError, KeyError, TypeError):
            return self.send_error(400)
        try:
            state = edit_hidden(body)
        except Exception as e:
            print(f"HIBA elrejtés: {e}", file=sys.stderr)
            return self.send_error(500)
        self.send_json(200, state)

    def send_json(self, status, data):
        reply = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, *a):
        pass


def serve():
    host = name = "127.0.0.1"
    try:
        status = json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True).stdout)
        host, name = status["Self"]["TailscaleIPs"][0], status["Self"]["DNSName"].rstrip(".")
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        pass
    # Konténerben minden címen figyelni kell; hogy honnan érhető el, azt a compose.yaml dönti el.
    host = os.environ.get("LEAFLET_HOST") or host
    try:
        add_keys()
    except Exception as e:
        print(f"HIBA products.json: {e}", file=sys.stderr, flush=True)
    server = ThreadingHTTPServer((host, PORT), Handler)
    threading.Thread(target=refresh_forever, daemon=True).start()
    print(f"http://{name}:{PORT}/  (Ctrl+C: leállítás)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def load(errors):
    """Az élő újságok termékei és a csoportnevek; ez a lassú rész, új oldalaknál percekig fut."""
    products, seen, failed = [], set(), 0
    today = date.today()
    for pdf in sorted((ROOT / "pdfs").glob("*.[pP][dD][fF]")):
        found, bad = extract(pdf)
        failed += bad
        own = OWN_FILE.fullmatch(pdf.name)
        for p in found:
            p["from"], p["to"] = period(p["valid"], today)
            # A termék addig él, amíg az újság; a kézzel bemásolt PDF-nek nincs ismert vége.
            p["until"] = own and own[1]
            p["from"] = p["from"] or (own and own[3])
            # Ugyanaz a cikk több oldalon vagy több füzetben is szerepelhet.
            key = (p["store"], p["article"] or label(p), p["price"])
            if key in seen:
                continue
            seen.add(key)
            p["per"] = per_unit(p)
            products.append(p)
    names, bad = classify(products)
    failed += bad
    if failed:
        errors.append(f"{failed} oldal vagy csoportosítás hibázott, a következő frissítés újrapróbálja")
    return products, names


def publish(products, names, load_errors):
    """Figyelt termékek és összehasonlítás, majd a felület adatfájlja. LOCK alatt hívandó."""
    errors = list(load_errors)
    for p in products:
        p["key"] = product_key(label(p))
    # Hibás párosításnál is látszanak a tételek, különben a felület üres listát mutatna és menthetne vissza.
    result = {"watch": [{"name": l, "ids": []} for l in watch_lines()], "pairs": []}
    for kind, find in (("watch", find_watched), ("pairs", find_pairs)):
        try:
            result[kind] = find(products)
        except Exception as e:
            errors.append(f"{'Figyelt termékek' if kind == 'watch' else 'Összehasonlítás'}: {e}")
    result.update(groups=names, products=products, errors=errors, load_errors=load_errors, updated=time.strftime("%Y-%m-%d %H:%M"))
    print(f"{len(products)} termék, ellenőrizendő: {sum(p['check'] for p in products)}, "
          f"mindkét boltban: {len(result['pairs'])}", flush=True)
    for e in errors:
        print("HIBA", e, file=sys.stderr, flush=True)
    # A csere az utolsó lépés: ha bármi előtte hibázik, a products.json a régi marad.
    part = DATA / "products.part"
    part.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    part.replace(DATA / "products.json")


LOCK = threading.Lock()
# Külön zár: az elrejtés ne várjon a figyelőlista mentésének fél perces AI-hívására.
HIDDEN_LOCK = threading.Lock()


def drop_expired():
    """Törli azoknak az újságoknak a feldolgozott oldalait, amelyeknek már nincs meg a PDF-je."""
    live = {data_dir(pdf) for pdf in (ROOT / "pdfs").glob("*.[pP][dD][fF]")}
    for old in DATA.iterdir():
        if old.is_dir() and old not in live:
            shutil.rmtree(old)


def refresh():
    fetched = fetch(ROOT / "pdfs")
    products, names = load(errors := [*fetched])
    with LOCK:
        publish(products, names, errors)
    drop_expired()
    if cut_flat_pages():
        products, names = load(errors := [*fetched])
        with LOCK:
            publish(products, names, errors)


def refresh_forever():
    while True:
        try:
            refresh()
        except Exception as e:
            print(f"HIBA frissítés: {e}", file=sys.stderr, flush=True)
        time.sleep(REFRESH_HOURS * 3600)


def main():
    DATA.mkdir(exist_ok=True)
    (ROOT / "watch.txt").touch()
    if "--no-serve" in sys.argv:
        refresh()
    else:
        serve()


if __name__ == "__main__":
    main()
