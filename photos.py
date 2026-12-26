"""Melyik fotó tartozik a termékhez? A PDF-be ágyazott képek helye és a termék felirata, ára alapján."""
import hashlib, html, math, re, subprocess, tempfile
from collections import Counter
from pathlib import Path

# Minden téglalap (x0, y0, x1, y1), az oldal szélességének egységében, hogy a távolság mindkét irányban ugyanazt jelentse.


def words(bbox):
    """A `pdftotext -bbox` kimenete -> [(téglalap, szó)] és az oldal magassága."""
    w, h = map(float, re.search(r'<page width="([\d.]+)" height="([\d.]+)"', bbox).groups())
    found = re.findall(r'<word xMin="([-\d.]+)" yMin="([-\d.]+)" xMax="([-\d.]+)" yMax="([-\d.]+)">(.*?)</word>', bbox)
    return [(tuple(float(v) / w for v in m[:4]), html.unescape(m[4])) for m in found], h / w


def image_places(one, target):
    """Az oldal képeinek téglalapjai rajzolási sorrendben, és az oldal magassága."""
    subprocess.run(["pdftohtml", "-xml", "-q", *one, target], capture_output=True, check=True)
    xml = target.with_suffix(".xml").read_text(errors="replace")
    height, width = map(int, re.search(r'<page [^>]*height="(\d+)" width="(\d+)"', xml).groups())
    places = []
    for m in re.finditer(r'<image top="(-?\d+)" left="(-?\d+)" width="(-?\d+)" height="(-?\d+)"', xml):
        top, left, w, h = (int(v) / width for v in m.groups())
        places.append((min(left, left + w), min(top, top + h), max(left, left + w), max(top, top + h)))
    return places, height / width


def images(pdf, page, out):
    """Az oldal képei: [x0, y0, x1, y1, ujjlenyomat, kivágott fotó neve vagy None]. A kivágott fotókat az out mappába írja."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        one = ["-f", str(page), "-l", str(page), pdf]
        places, ratio = image_places(one, tmp / "p")
        listing = subprocess.run(["pdfimages", "-list", *one], capture_output=True, text=True, check=True).stdout
        rows = [r.split() for r in listing.splitlines()[2:]]
        layers = []  # (sorszám, maszk sorszáma, szürke-e)
        for n, r in enumerate(rows):
            if r[2] == "smask" and layers:
                layers[-1][1] = n
            elif r[2] != "smask":
                layers.append([n, None, r[5] in ("gray", "devn", "sep") or r[2] != "image", int(r[3]), int(r[4])])
        if len(layers) != len(places) or not any(area(r) < .45 * ratio for r in places):  # nem párosítható, vagy csak egész oldalas kép (Penny)
            return [(*r, "", None) for r in places]
        subprocess.run(["pdfimages", *one, tmp / "i"], capture_output=True, check=True)
        file = {int(f.stem[2:]): f for f in tmp.glob("i-*")}
        # A szürke és egyszínnyomású képek árnyékok és maszkok, az egyszínűek fehér fedőlapok.
        real = [(r, l) for r, l in zip(places, layers) if not l[2]]
        real = [x for x, plain in zip(real, plain_ones([file[l[0]] for _, l in real])) if not plain]
        found, cuts, marked = [], [], {}  # marked: a found sorszáma -> a fájl, amiből az ujjlenyomat készül
        for n, group in enumerate(tiles([r for r, _ in real])):
            parts = [real[i] for i in group]
            box = parts[0][0]
            for r, _ in parts:
                box = union(box, r)
            name = None
            if .003 < area(box) < .45 * ratio and all(upright(*p) for p in parts):
                name = f"{page}-{n}.webp"
                cuts += cut_out(box, [(r, file[l[0]], file.get(l[1])) for r, l in parts], out / name)
                marked[n] = out / name
            elif len(parts) == 1 and area(box) < .45 * ratio:
                marked[n] = file[parts[0][1][0]]  # az elforgatott matrica (MySPAR-telefon) is felismerhető legyen
            found.append((*box, name))
        if cuts:
            subprocess.run(["magick", *cuts, "null:"], capture_output=True, check=True)
        marks = dict(zip(marked, thumbs(marked.values())))
    return [(*box, marks.get(n, ""), name) for n, (*box, name) in enumerate(found)]


def plain_ones(files):
    """Fájlonként: egyszínű-e a kép."""
    if not files:
        return []
    size = 32 * 32 * 3
    raw = subprocess.run(["magick", *files, "-sample", "32x32!", "-depth", "8", "rgb:-"], capture_output=True, check=True).stdout
    return [max(raw[i:i + size]) - min(raw[i:i + size]) < 12 for i in range(0, len(raw), size)]


def tiles(boxes):
    """Egyes PDF-ekben (INTERSPAR) a fotó pontosan illeszkedő csempékre van vágva: ezek sorszámai egy csoportba."""
    group = list(range(len(boxes)))
    for i, a in enumerate(boxes):
        for j, b in enumerate(boxes[:i]):
            for k in (0, 1):  # egymás mellett, egymás alatt
                o = 1 - k
                shared = min(a[o + 2], b[o + 2]) - max(a[o], b[o])
                if min(abs(a[k] - b[k + 2]), abs(b[k] - a[k + 2])) < .0016 and shared > .5 * min(a[o + 2] - a[o], b[o + 2] - b[o]):
                    old, new = group[i], group[j]
                    group = [new if g == old else g for g in group]
    return [[i for i, g in enumerate(group) if g == k] for k in dict.fromkeys(group)]


def upright(place, layer):
    """Elforgatva elhelyezett képnél más az arány; azt nem lehet egyszerűen a helyére tenni."""
    w, h = place[2] - place[0], place[3] - place[1]
    return min(w, h) < .03 or (h and layer[4] and abs(w / h / (layer[3] / layer[4]) - 1) < .15)


def cut_out(box, parts, target):
    """A `magick` argumentumai, amelyek a fotó rétegeit egy átlátszó hátterű képre teszik: a PDF saját maszkjával, a széle felőli fehér nélkül."""
    scale = 420 / max(box[2] - box[0], box[3] - box[1])
    size = lambda a, b: max(1, math.ceil((b - a) * scale))
    command = ["(", "-size", f"{size(box[0], box[2])}x{size(box[1], box[3])}", "xc:none"]
    for r, image, mask in parts:
        fit = f"{size(r[0], r[2])}x{size(r[1], r[3])}!"
        command += ["(", image, "-resize", fit]
        if mask:
            command += ["(", mask, "-resize", fit, ")", "-alpha", "off", "-compose", "CopyOpacity", "-composite"]
        command += [")", "-compose", "Over", "-geometry", f"+{round((r[0] - box[0]) * scale)}+{round((r[1] - box[1]) * scale)}", "-composite"]
    command += ["-bordercolor", "white", "-border", "1", "-fuzz", "2%", "-fill", "none", "-draw", "alpha 0,0 floodfill",
                "-shave", "1x1", "-quality", "82", "-write", target, ")", "-delete", "0--1"]
    return command


def thumbs(files):
    """Fájlonként 8x8-as szürke kicsinyítés: ugyanaz a matrica más méretben is felismerhető róla."""
    if not files:
        return []
    flat = [a for f in files for a in ("(", f, "-background", "white", "-flatten", ")")]
    raw = subprocess.run(["magick", *flat, "-resize", "8x8!", "-colorspace", "gray", "-depth", "8", "gray:-"], capture_output=True, check=True).stdout
    return [raw[i:i + 64].hex() for i in range(0, len(raw), 64)]


def decorations(pages):
    """Konfetti, matrica, embléma: ugyanaz a kép több mint három oldalon; vagy szinte egyszínű, tehát háttér."""
    seen = sorted((sum(b), b, n) for n, mark in {(n, i[4]) for n, found in enumerate(pages) for i in found if i[4]}
                  for b in [bytes.fromhex(mark)])
    where = [{n} for _, _, n in seen]
    for i, (total, a, n) in enumerate(seen):
        for j in range(i + 1, len(seen)):
            if seen[j][0] - total > 6 * len(a):
                break
            if sum(abs(x - y) for x, y in zip(a, seen[j][1])) < 6 * len(a):
                where[i].add(seen[j][2])
                where[j].add(n)
    return {b.hex() for (_, b, _), on in zip(seen, where) if len(on) > 3 or max(b) - min(b) < 40}


def area(r):
    return max(0, r[2] - r[0]) * max(0, r[3] - r[1])


def overlap(a, b):
    return area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def union(a, b):
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def center(r):
    return (r[0] + r[2]) / 2, (r[1] + r[3]) / 2


def gap(a, b):
    return math.hypot(max(0, a[0] - b[2], b[0] - a[2]), max(0, a[1] - b[3], b[1] - a[3]))


def candidates(found, height):
    """Ami termékfotó lehet: se ikon, se háttér, se ismétlődő matrica."""
    clipped = [(max(0, r[0]), max(0, r[1]), min(1, r[2]), min(height, r[3]), *r[4:]) for r in found]
    sizes = Counter((round(r[2] - r[0], 2), round(r[3] - r[1], 2)) for r in set(clipped))
    return [r for r in set(clipped) if (.0035 if r[4:] and r[4] else .008) < area(r) < .45 * height
            and r[2] - r[0] < .8 and .3 < (r[2] - r[0]) / (r[3] - r[1]) < 4
            and sizes[round(r[2] - r[0], 2), round(r[3] - r[1], 2)] < 4]


def price_box(word_list, price, near):
    """A nagy ár helye: a számjegyei egy vagy két szomszédos szóban, a felirathoz legközelebb."""
    digits, hits = str(price), []
    for i, (r, w) in enumerate(word_list):
        if w == digits:
            hits.append(r)
        elif i + 1 < len(word_list) and w + word_list[i + 1][1] == digits:
            hits.append(union(r, word_list[i + 1][0]))
    big = max((r[3] - r[1] for r in hits), default=0)
    hits = [r for r in hits if r[3] - r[1] > .7 * big]
    return min(hits, key=lambda r: gap(r, near), default=None)


def text_boxes(products, bbox):
    """Termékenként (felirat, ár) téglalapok, vagy None, ha a cikkszám nincs meg az oldalon."""
    word_list, height = words(bbox)
    texts = []
    for p in products:
        if not p["pos"]:
            texts.append(None)
            continue
        x, y = p["pos"][0], p["pos"][1] * height
        label = (x, y - .06, x + .15, y + .01)  # a név a cikkszám fölött áll
        texts.append((label, price_box(word_list, p["price"], label) or label))
    return texts, height


def usable(texts, height, found):
    """Termékfotó-jelöltek a több termék alatt átnyúló hátterek nélkül."""
    return [r for r in candidates(found, height)
            if sum(t is not None and r[0] < t[0][0] < r[2] and r[1] < t[0][3] < r[3] for t in texts) < 2]


def cost(image, text, above):
    label, price = text
    c = center(image)
    wrong_side = c[1] > max(price[3], label[3]) if above else c[1] < label[1] + .03
    return gap(label, image) + gap(price, image) + .3 * math.dist(c, center(union(label, price))) + .3 * wrong_side


def photo_is_above(pages):
    """A fotó a felirat fölött (Lidl) vagy alatt (ALDI) áll? Az az irány nyer, amelyikkel az egész újságban közelebb vannak a fotók.
    pages: (texts, height, found) oldalanként."""
    totals = {True: 0, False: 0}
    for texts, height, found in pages:
        photos = usable(texts, height, found)
        for text in filter(None, texts):
            for above in totals:
                totals[above] += min([.35, *(cost(r, text, above) for r in photos)])
    return totals[True] < totals[False]


RADIUS = .08  # a Penny árbuborékának sugara


def cell(text, texts, height):
    """Külön termékképek nélküli oldalon (Penny) a termék helye: az árbuborék és a tőle balra, fölötte lévő rész a szomszéd árakig."""
    x, y = center(text[1])
    others = [center(t[1]) for t in texts if t and t is not text]
    right, bottom = min(1, x + RADIUS + .005), min(height, y + RADIUS + .03)
    left = max([0, x - .36] + [a + RADIUS for a, b in others if abs(b - y) < .1 and a < x - .1])
    top = max([0, bottom - .5] + [b + RADIUS for a, b in others if b < y - .12 and left - RADIUS < a < right + RADIUS / 2])
    return left, top, right, bottom


def photo_boxes(texts, height, found, above):
    """Termékenként a fotó téglalapja (ha nincs, a felirat és az ár környéke) 0..1 arányban; hely nélkül None,
    és a hozzá tartozó kivágott fotók: [fájlnév, x0, y0, x1, y1] ugyanígy arányban."""
    owned = [[] for _ in texts]
    photos = usable(texts, height, found)
    for image in photos:
        ranked = sorted((cost(image, t, above), i) for i, t in enumerate(texts) if t)
        if ranked and ranked[0][0] < .35:
            owned[ranked[0][1]].append(image)
    boxes, cuts = [], []
    for mine, text in zip(owned, texts):
        if not text:
            boxes.append(None)
            cuts.append([])
            continue
        if not photos:
            mine = [cell(text, texts, height)]
        elif not mine:
            x0, y0, x1, y1 = union(*text) if gap(*text) < .3 else text[0]
            mine = [(max(0, x0 - .08), max(0, y0 - .08), min(1, x1 + .08), min(height, y1 + .08))]
        box = main = max(mine, key=area)
        cut = []
        for r in mine:
            if overlap(r, main) > .1 * area(r):
                box = union(box, r)
                cut.append(r)
        boxes.append([round(box[0], 4), round(box[1] / height, 4), round(box[2], 4), round(box[3] / height, 4)])
        # Egy ki nem vágható réteg nélkül hiányos lenne a kép, akkor marad az oldal kivágata.
        whole = all(len(r) > 4 and r[4] for r in cut)
        cuts.append([[r[4], *(round(v, 4) for v in (r[0], r[1] / height, r[2], r[3] / height))] for r in cut] if whole else [])
    return boxes, cuts
