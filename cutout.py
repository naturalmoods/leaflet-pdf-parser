"""Termékek kivágása a lapos oldalképekből (Penny). A .venv Pythonjával fut: cutout.py <pdf> <adatmappa> <oldal>...
Az árbuborékot és a matricákat átfesti, a háttér leválasztása helyi modell (IS-Net). Argumentum nélkül önellenőrzés."""
import hashlib, json, os, subprocess, sys, tempfile
from pathlib import Path
from urllib.request import urlopen

import numpy as np
from PIL import Image
from scipy import ndimage as nd

from photos import RADIUS, cell, center, text_boxes, words

MODEL = Path(__file__).parent / ".venv/model/models/isnet-general-use/isnet-general-use.onnx"
MODEL_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx"
MODEL_MD5 = "fc16ebd8b0c10d971d3513d564d01e29"


def overlay(word_list, prices, page):
    """Buborék és matrica: a szöveg alatti színnel összefüggő folt a szöveg környékén (a szöveg maga nincs a képen)."""
    width = page.shape[1]
    zones = [(r, (r[0] - .045, r[1] - .02, r[2] + .045, r[3] + .02)) for r, _ in word_list]
    zones += [((x - .03, y - .02, x + .03, y + .02), (x - RADIUS, y - RADIUS, x + RADIUS, y + RADIUS)) for x, y in map(center, prices)]
    mask = np.zeros(page.shape[:2], bool)
    for core, zone in zones:
        a, b, c, d = (max(0, int(v * width)) for v in core)
        x0, y0, x1, y1 = (max(0, int(v * width)) for v in zone)
        under, part = page[b:d, a:c].reshape(-1, 3), page[y0:y1, x0:x1].astype(int)
        if len(under) and part.size:
            spots, _ = nd.label(np.abs(part - np.median(under, axis=0)).max(axis=2) < 40)
            touched = np.unique(spots[b - y0:d - y0, a - x0:c - x0])
            mask[y0:y1, x0:x1] |= nd.binary_fill_holes(np.isin(spots, touched[touched > 0]))
    return nd.binary_dilation(mask, iterations=5)


def background(image, mask):
    """A kivágat leggyakoribb színe a matricák nélkül."""
    seen = image[~mask].astype(int)
    rough = (seen >> 4) @ (256, 16, 1)
    return np.median(seen[rough == np.bincount(rough).argmax()], axis=0)


def pieces(mask):
    spots, count = nd.label(mask)
    return spots, nd.sum(mask, spots, range(1, count + 1))


def clean(image, mask, alpha):
    """A termék átlátszósága, vagy None, ha a modell láthatóan nem a terméket találta meg."""
    found = (alpha > 100) & ~mask
    spots, sizes = pieces(found)
    if not len(sizes):
        return None
    keep = sizes > .2 * sizes.max()  # az apró ikonok és díszek nélkül
    keep[[n - 1 for n in np.unique(spots[0]) if n and sizes[n - 1] < sizes.max()]] = False  # a fentebbi termék alja
    found = np.isin(spots, 1 + np.flatnonzero(keep))
    plain = np.abs(image - background(image, mask)).max(axis=2) < 30
    if plain.sum() > .25 * (~mask).sum():  # egyszínű háttér: a modell által kihagyott részek a szín alapján pótolhatók
        if (found & plain).sum() > .5 * found.sum():
            return None
        spots, sizes = pieces(nd.binary_opening(~plain & ~mask, iterations=2))
        for n in np.unique(spots[found]):
            spot = spots == n
            if n and not spot[0].any() and (spot & found).sum() > .05 * sizes[n - 1]:
                found |= spot
    if not .08 * found.size < found.sum() < .8 * found.size:
        return None
    soft = nd.gaussian_filter(found.astype(float), .8) * 255
    return np.where(mask, 0, np.where(found & (alpha > 100), np.maximum(alpha, soft), soft)).astype(np.uint8)


def load_model():
    """Az első futás letölti a modellt (179 MB)."""
    import onnxruntime
    if not MODEL.exists():
        print("Modell letöltése", flush=True)
        with urlopen(MODEL_URL, timeout=60) as r:
            data = r.read()
        if hashlib.md5(data).hexdigest() != MODEL_MD5:
            raise RuntimeError("hibásan jött le a modell")
        MODEL.parent.mkdir(parents=True, exist_ok=True)
        part = MODEL.with_suffix(".part")
        part.write_bytes(data)
        part.replace(MODEL)
    return onnxruntime.InferenceSession(MODEL, providers=["CPUExecutionProvider"])


def predict(session, image):
    """A modell szerinti átlátszóság, 0..255, a kép méretében."""
    small = np.asarray(Image.fromarray(image).resize((1024, 1024), Image.Resampling.LANCZOS))
    pixels = (small / max(small.max(), 1e-6) - .5).astype(np.float32).transpose(2, 0, 1)[None]
    found = session.run(None, {session.get_inputs()[0].name: pixels})[0][0, 0]
    found = (found - found.min()) / (found.max() - found.min())
    return np.array(Image.fromarray((found * 255).astype(np.uint8)).resize(image.shape[1::-1], Image.Resampling.LANCZOS))


def page_image(pdf, page):
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["pdfimages", "-j", "-f", page, "-l", page, pdf, f"{tmp}/i"], check=True)
        return np.array(Image.open(min(Path(tmp).iterdir())).convert("RGB"))


def cut_page(pdf, out, page, session):
    bbox = json.loads((out / f"{page}.photos").read_text())["bbox"]
    texts, height = text_boxes(json.loads((out / f"{page}.json").read_text()), bbox)
    image = page_image(pdf, page)
    mask = overlay(words(bbox)[0], [t[1] for t in texts if t], image)
    h, w = mask.shape
    cuts = []
    for n, text in enumerate(texts):
        cuts.append(None)
        if not text:
            continue
        x0, y0, x1, y1 = (int(v * w) for v in cell(text, texts, height))
        part, hidden = image[y0:y1, x0:x1], mask[y0:y1, x0:x1]
        if min(hidden.shape) < 40 or hidden.all():
            continue
        painted = part.copy()
        painted[hidden] = background(part, hidden)
        alpha = clean(part.astype(int), hidden, predict(session, painted))
        if alpha is None:
            continue
        rows, columns = np.flatnonzero((alpha > 30).any(axis=1)), np.flatnonzero((alpha > 30).any(axis=0))
        top, bottom, left, right = rows[0], rows[-1] + 1, columns[0], columns[-1] + 1
        name = f"{page}-c{n}.webp"
        Image.fromarray(np.dstack([part, alpha])[top:bottom, left:right]).save(out / name, quality=82)
        cuts[-1] = [name, *(round(float(v), 4) for v in ((x0 + left) / w, (y0 + top) / h, (x0 + right) / w, (y0 + bottom) / h))]
    (out / f"{page}.cells").write_text(json.dumps(cuts))


def check():
    image = np.full((100, 100, 3), 200)
    image[20:80, 20:60] = 10
    mask = np.zeros((100, 100), bool)
    mask[60:, 50:] = True
    half = np.zeros((100, 100), np.uint8)
    half[20:50, 20:60] = 255
    alpha = clean(image, mask, half)
    assert alpha[70, 30] > 200 and not alpha[70, 55] and not alpha[5, 5]  # a kihagyott fele megvan, a matrica és a háttér nincs
    assert clean(image, mask, 255 - half) is None  # a hátteret találta meg


if __name__ == "__main__":
    if len(sys.argv) == 1:
        check()
        sys.exit()
    os.nice(10)
    session = load_model()
    failed = 0
    for number in sys.argv[3:]:
        try:
            cut_page(sys.argv[1], Path(sys.argv[2]), number, session)
            print(f"Kivágás: {number}. oldal", flush=True)
        except Exception as e:
            failed = 1
            print(f"HIBA kivágás, {number}. oldal: {e!r}", file=sys.stderr, flush=True)
    sys.exit(failed)
