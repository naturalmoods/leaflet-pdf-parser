# leaflet-pdf-parser

Letölti a Lidl, az ALDI, a SPAR, az INTERSPAR és a Penny friss akciós újságját, kiszedi a termékeket és az árakat, és megmutatja, mi van benne abból, amit figyelsz.

## Telepítés AI-jal

Másold be ezt a Claude Code-ba:

```text
Telepítsd a gépemre ezt a programot: https://github.com/naturalmoods/leaflet-pdf-parser
Klónozd le, olvasd el a .claude/skills/leaflet-setup/SKILL.md fájlt, és menj végig a lépésein.
A végén ellenőrizd, hogy tényleg működik, és add meg a címet, ahol megnyithatom.
```

Ha már klónoztad, a mappájában elég ennyi: `/leaflet-setup`.

## Telepítés kézzel, Dockerrel (Linux, macOS, Windows)

Kell hozzá Docker, és Claude-előfizetés: az újságokat a Claude Code olvassa ki, a te keretedből. API kulcs nem kell.

    git clone https://github.com/naturalmoods/leaflet-pdf-parser && cd leaflet-pdf-parser
    cp .env.example .env      # írd bele a tokent, amit a `claude setup-token` ad
    docker compose up -d --build

Utána: http://localhost:8123/. Az első feldolgozás géptől függően fél óránál is tovább tarthat, és a termékek csak a végén jelennek meg. A `docker compose logs -f` mutatja, hol jár.

A SPAR oldala néha elutasítja a gépi letöltést (403-as hiba). A program 6 óránként újrapróbálja, és az oldalon csak akkor jelez hibát, ha a boltnak nincs ma érvényes újságja.

A felületen nincs belépés, ezért alapból csak a saját gépedről érhető el. Más gépről a `.env` `BIND` sorával nyithatod meg, csak megbízható hálózaton.

## Használat

Docker nélkül:

    ./leaflet.py              # felület, közben 6 óránként friss újságot keres
    ./leaflet.py --no-serve   # egyszeri frissítés

- **Figyelt**: szabad szavas lista, a felületen szerkeszted (`watch.txt`). A kártyák alján lévő csillag az általános terméknevet (pl. „tejcsokoládé”) veszi fel a listára, újabb koppintásra leveszi.
- **Több boltban**: azonos jellegű termékek egységár szerint összehasonlítva.
- **Minden termék**: csoportonként; a csoportok a `groups.txt`-ben vannak.
- **Elrejtés**: ami nem érdekel, azt a kártyájáról vagy a teljes csoportot a fejlécéből elrejtheted; minden eszközödön rejtve marad (`data/hidden.json`), az **Elrejtettek** gombbal hozható vissza.
- **Ma akciós** gomb: bármelyik nézetben csak az marad, aminek az akciója ma érvényes. Munkaszüneti napon a következő nyitvatartási napra vált, és ki is írja.
- **Máshol is kapható**: a kártya alján a többi bolt ára; rákattintva az összes ajánlat egymás mellett.

A Tesco oldala nem enged gépi letöltést: az onnan mentett PDF-et `utolsónap_tesco_elsőnap_név.pdf` néven másold a `pdfs/` mappába (pl. `2026-12-31_tesco_2026-12-24_ujsag.pdf`; Dockernél: `docker compose cp <fájl> leaflet:/app/pdfs/`), és ugyanúgy működik, mint a többi. Más nevű PDF is mehet oda, de azt neked kell törölni. A letöltött újságok lejárat után maguktól törlődnek.

## Futtatás Docker nélkül

Kell hozzá: Python 3.11+, poppler (`pdftotext`, `pdftoppm`, `pdfimages`, `pdftohtml`), ImageMagick 7 (`magick`), bejelentkezett `claude` CLI, a Penny-újsághoz Chromium. A feldolgozott oldalakat a `data/` tárolja; az újság lejárta után ezek is törlődnek.

A Penny újságja oldalanként egyetlen kép; onnan helyi AI-modell (IS-Net) vágja ki a termékeket, a háttérben, újságonként kb. negyed óra alatt. Telepítése (kb. 430 MB, nélküle az újság részlete látszik): `uv venv .venv && uv pip install --python .venv/bin/python onnxruntime pillow scipy`; a modellt az első futás tölti le.

A felület Tailwind v4. Ha az `index.html` osztályain vagy a `style.css`-en módosítasz: `npm install && npm run css`. A futtatáshoz ez nem kell, a kész CSS a `static/` mappában van.

Teszt: `python3 -m unittest` és `.venv/bin/python cutout.py`

## Licenc

[MIT](LICENSE). A Geist betűkészletre a [saját licence](static/geist-LICENSE.txt) vonatkozik. A boltok neve és logója a tulajdonosaik védjegye; a projekt egyik áruházlánccal sem áll kapcsolatban. A letöltött újságok a boltok szerzői művei, saját használatra valók.
