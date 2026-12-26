# Trixie kell: a bookwormban még ImageMagick 6 van, `magick` parancs nélkül.
FROM debian:trixie-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl tzdata python3 python3-venv \
      poppler-utils imagemagick chromium \
 && curl -fsSL https://downloads.claude.ai/keys/claude-code.asc -o /etc/apt/keyrings/claude-code.asc \
 && echo "deb [signed-by=/etc/apt/keyrings/claude-code.asc] https://downloads.claude.ai/claude-code/apt/stable stable main" \
      > /etc/apt/sources.list.d/claude-code.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends claude-code \
 && rm -rf /var/lib/apt/lists/* \
 # A Chromium saját homokozója konténerben nem indul el; csak a Penny oldalképeit nyomtatja PDF-be.
 && echo 'export CHROMIUM_FLAGS="$CHROMIUM_FLAGS --no-sandbox"' > /etc/chromium.d/no-sandbox \
 && useradd --create-home app \
 && install -d -o app /app /app/data /app/pdfs

ENV LANG=C.UTF-8 TZ=Europe/Budapest PYTHONUNBUFFERED=1 DISABLE_AUTOUPDATER=1 LEAFLET_HOST=0.0.0.0
USER app
WORKDIR /app

RUN python3 -m venv .venv && .venv/bin/pip install --no-cache-dir onnxruntime pillow scipy
# A kivágó modell (179 MB) az image-be kerül, így nem kell neki külön kötet.
COPY cutout.py photos.py ./
RUN .venv/bin/python -c "import cutout; cutout.load_model()"

COPY . .
# A figyelőlista a data kötetben él, hogy az image cseréje után is megmaradjon.
RUN ln -s data/watch.txt watch.txt

EXPOSE 8123
CMD ["python3", "leaflet.py"]
