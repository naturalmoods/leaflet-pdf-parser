"""Letölti a boltok most érvényes és következő akciós újságját a pdfs/ mappába, a lejártakat törli."""
import html, json, re, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from urllib.error import HTTPError
from pathlib import Path
from urllib.request import build_opener

LIDL = "https://endpoints.leaflets.schwarz/v4/overview?client_locale=lidl/hu-HU"
ALDI = "https://szorolap.aldi.hu/"
SPAR = "https://www.spar.hu"
PENNY = "https://www.penny.hu/reklamujsag"
PENNY_LEAFLET = "https://files.rewe.co.at/PennyIntLeaflet/HU/"
# A Tesco oldala nem enged gépi letöltést; az ilyen nevű, kézzel bemásolt PDF-jét ugyanúgy kezeljük.
STORES = {"lidl": "Lidl", "aldi": "ALDI", "spar": "SPAR", "interspar": "INTERSPAR", "penny": "Penny", "tesco": "Tesco"}
# utolsó nap _ bolt _ első nap _ azonosító
OWN_FILE = re.compile(rf"(\d{{4}}-\d\d-\d\d)_({'|'.join(STORES)})_(\d{{4}}-\d\d-\d\d)_.+\.pdf")
MONTHS = "január február március április május június július augusztus szeptember október november december".split()


opener = build_opener()
opener.addheaders = [("User-Agent", "leaflet-reader/1.0")]  # a SPAR a Python alapértelmezett nevét elutasítja
urlopen = opener.open


def read(url):
    with urlopen(url, timeout=60) as r:
        return r.read()


def near(today, month, day):
    """Az évszám nélküli dátum a mai naphoz legközelebbi évben."""
    return min((date(y, month, day) for y in (today.year - 1, today.year, today.year + 1)), key=lambda d: abs(d - today))


def lidl(today):
    """(első nap, utolsó nap, azonosító, pdf-url) négyesek."""
    with urlopen(LIDL, timeout=30) as r:
        data = json.load(r)
    flyers = [f for c in data["categories"] for s in c["subcategories"] for f in s["flyers"]]
    # A Nonfood-füzet tartalma a fő újságban is benne van.
    weekly = [f for f in flyers if f["title"].startswith("Akciós újság")]
    if not weekly:
        raise RuntimeError("nincs heti újság a listában")
    return [(date.fromisoformat(f["offerStartDate"]), date.fromisoformat(f["offerEndDate"]), f["id"], f["pdfUrl"]) for f in weekly]


def aldi_page(page):
    title = re.search(r"<title>.*?/ *(\d{4})\.(\d\d)\.(\d\d)\.? *- *(\d{4})\.(\d\d)\.(\d\d)", page, re.S)
    url = re.search(r'"downloadPdfUrl":("[^"]*")', page)
    if title and url:
        url = json.loads(url[1])
        n = [int(g) for g in title.groups()]
        return date(*n[:3]), date(*n[3:]), re.search(r"/([^/?]+)\.pdf", url)[1], url


def aldi(today):
    # Az újság csütörtöktől szerdáig él, ezért hét elején még az előző heti szám érvényes.
    weeks = [(today + timedelta(7 * n)).isocalendar() for n in (-1, 0, 1)]
    found = {}
    for path in [""] + [f"aldi_online_akcios_ujsag_{w.year}_kw{w.week:02d}/" for w in weeks]:
        try:
            with urlopen(ALDI + path, timeout=30) as r:
                leaflet = aldi_page(r.read().decode())
        except HTTPError as e:
            if e.code != 404:
                raise
            continue
        if leaflet:
            found[leaflet[2]] = leaflet
    if not found:
        raise RuntimeError("nem található letölthető újság")
    return list(found.values())


def spar_page(page, name, today):
    """A bolt saját heti szórólapjai; a SPAR market és a katalógusok nem."""
    found = re.findall(r'<a href="([^"]+/([^"/]+)\.pdf)"[^>]*>\s*<div class="downloads__filename strong">\s*'
                       + name + r' szórólap\s*\|\s*(\d+)\.\s*(\d+)\.?\s*-\s*(\d+)\.\s*(\d+)', html.unescape(page))
    if not found:
        raise RuntimeError("nem található letölthető újság")
    return [(near(today, int(a), int(b)), near(today, int(c), int(d)), key, SPAR + url) for url, key, a, b, c, d in found]


def penny_dates(page, today):
    text = re.search(r'<meta name="description" content="([^"]*)"', page)
    found = re.findall(rf"({'|'.join(MONTHS)}) (\d+)\.", html.unescape(text[1]).lower()) if text else []
    if len(found) != 2:
        raise RuntimeError("nem olvasható az újság érvényessége")
    return tuple(near(today, MONTHS.index(m) + 1, int(d)) for m, d in found)


def penny(today):
    # Csak a számmal azonosított heti újságok, a katalógusok nem.
    keys = sorted(set(re.findall(re.escape(PENNY_LEAFLET) + r"(\d+)/", read(PENNY).decode())))
    if not keys:
        raise RuntimeError("nem található heti újság")
    return [(*penny_dates(read(f"{PENNY_LEAFLET}{k}/").decode("utf-8-sig"), today), k, f"{PENNY_LEAFLET}{k}/") for k in keys]


def penny_pdf(url, part):
    """A Penny csak lapozhatót ad: oldalanként egy háttérkép és egy szövegréteg. Ezekből nyomtat szöveges PDF-et a Chromium."""
    chrome = shutil.which("chromium") or shutil.which("google-chrome")
    if not chrome:
        raise RuntimeError("a Penny-újsághoz Chromium kell")
    assets = url + "files/assets/"
    pager = json.loads(read(assets + "pager.js").decode("utf-8-sig"))
    size = pager["bookSize"]
    pages = sorted(int(n) for n in pager["pages"] if n.isdigit())
    with tempfile.TemporaryDirectory() as tmp:
        def layer(n):
            (Path(tmp) / f"{n}.jpg").write_bytes(read(f"{assets}common/page-html5-substrates/page{n:04}_4.jpg"))
            try:
                svg = read(f"{assets}common/page-vectorlayers/{n:04}.svg").decode("utf-8-sig")
            except HTTPError as e:
                if e.code != 404:
                    raise
                return f'<div><img src="{n}.jpg"></div>'
            # A kötőjel a betűkészletük saját kódján jön.
            (Path(tmp) / f"{n}.svg").write_text(svg.replace("\ue000", "-"))
            return f'<div><img src="{n}.jpg"><img src="{n}.svg"></div>'

        with ThreadPoolExecutor(4) as ex:
            body = "".join(ex.map(layer, pages))
        w, h = size["width"], size["height"]
        source = Path(tmp) / "ujsag.html"
        source.write_text(f"<!doctype html><meta charset=utf-8><style>@page{{size:{w}px {h}px;margin:0}}body{{margin:0}}"
                          f"div{{position:relative;width:{w}px;height:{h}px;overflow:hidden;break-after:page}}div:last-child{{break-after:auto}}"
                          "img{position:absolute;inset:0;width:100%;height:100%}</style>" + body)
        subprocess.run([chrome, "--headless", f"--user-data-dir={tmp}/profil", "--no-pdf-header-footer",
                        f"--print-to-pdf={part}", source.as_uri()], check=True, capture_output=True, timeout=180)


def download(url, part):
    with urlopen(url, timeout=60) as r, part.open("wb") as out:
        shutil.copyfileobj(r, out)


def fetch(folder):
    """Visszaadja a hibaüzeneteket; az egyik bolt hibája nem akasztja meg a többit.

    Amíg a boltnak van ma érvényes újságja, a hibája csak a naplóba kerül."""
    today, errors = date.today(), []
    for f in folder.glob("*.pdf"):
        own = OWN_FILE.fullmatch(f.name)
        if own and date.fromisoformat(own[1]) < today:
            f.unlink()
    # A SPAR és az INTERSPAR oldala közös: egy kérés, és ha az hibázik, mindkettőnek az a hibája.
    with ThreadPoolExecutor(1) as pool:
        page = pool.submit(read, SPAR + "/ajanlatok")
    stores = {"lidl": lidl, "aldi": aldi, "penny": penny,
              "spar": lambda today: spar_page(page.result().decode(), "SPAR", today),
              "interspar": lambda today: spar_page(page.result().decode(), "INTERSPAR", today)}
    for name, store in stores.items():
        try:
            listed = store(today)
            for start, end, key, url in listed:
                target = folder / f"{end}_{name}_{start}_{key}.pdf"
                if end < today or target.exists():
                    continue
                print("Letöltés:", target.name, flush=True)
                part = target.with_suffix(".part")
                (penny_pdf if store is penny else download)(url, part)
                with part.open("rb") as f:
                    if f.read(5) != b"%PDF-":
                        raise RuntimeError(f"nem PDF jött: {url}")
                part.rename(target)
                # Az előzetes helyére feltett végleges újság mellé nem kell a régi.
                for old in folder.glob(f"{end}_{name}_{start}_*.pdf"):
                    if old != target and not any(old.stem.endswith(f"_{k}") for _, _, k, _ in listed):
                        old.unlink()
        except Exception as e:
            error = f"{STORES[name]} letöltés: {e}"
            owns = [own for f in folder.glob("*.pdf") if (own := OWN_FILE.fullmatch(f.name)) and own[2] == name]
            if any(own[3] <= today.isoformat() <= own[1] for own in owns):
                print("HIBA", error, "(van érvényes újság)", file=sys.stderr, flush=True)
            else:
                errors.append(error)
    return errors
