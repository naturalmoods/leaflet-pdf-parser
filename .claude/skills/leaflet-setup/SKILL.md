---
name: leaflet-setup
description: Install, start, update or repair leaflet-pdf-parser (Hungarian supermarket leaflet watcher) on the user's own machine with Docker. Use for "telepítsd", "állítsd be", "indítsd el", "nem indul", "frissítsd", "set this up", "install this".
---

# Set up leaflet-pdf-parser

Goal: the user opens the page in a browser and sees products from this week's leaflets. Answer in the user's language and assume they may not know Docker. Run the steps yourself; hand over only what needs their password, their account or a graphical installer.

## 1. Check the machine

- Work in the repo root (the folder with `compose.yaml`). If it is not cloned yet: `git clone https://github.com/naturalmoods/leaflet-pdf-parser`.
- `docker compose version` and `docker info` must both work. If Docker is missing, point the user to Docker Desktop (Windows, macOS) or to Docker Engine for their distribution (Linux), and wait. If it is installed but `docker info` fails, it is usually not started.
- Tell the user before building: the image needs a few GB of disk, and the first build takes a while.

## 2. Sign in to Claude

The program reads the leaflets with Claude Code, so the user needs a Claude subscription. New leaflets use up its quota. Do not set up an API key.

1. If there is no `.env`, copy `.env.example` to `.env`. Never overwrite an existing one.
2. The user runs `claude setup-token` and puts the token it prints after `CLAUDE_CODE_OAUTH_TOKEN=` in `.env`, in their own editor.

The token is a password. Ask the user to run `claude setup-token` in a separate terminal, not through you, and not to paste the token into the chat. Do not print `.env` or run `docker compose config`, which shows its values. To check that a line is filled in without showing it:

    grep -cE '^CLAUDE_CODE_OAUTH_TOKEN=.+' .env

If `claude` is not installed on the machine, the image has it: after the build, the user runs `docker compose run --rm leaflet claude setup-token`.

## 3. Start

    docker compose up -d --build

If port 8123 is taken, set another `PORT=` in `.env`. Do not stop the other program.

Check the sign-in with a tiny request:

    docker compose exec -T leaflet claude -p --model haiku "Reply with: ok" < /dev/null

After changing `.env`, run `docker compose up -d` again; `restart` does not reload it.

## 4. Verify

- `docker compose logs --tail 50 leaflet` shows downloads (`Letöltés:`) and then page progress. `HIBA` marks an error.
- The first run can take more than half an hour, depending on the machine, and the page shows no products until it ends. Tell the user this up front. It is ready when the log has a line like `812 termék, ellenőrizendő: ...`.
- Then `http://localhost:8123/products.json` answers 200. Give the user `http://localhost:8123/` (with their own port).
- Penny photos are cut out in the background afterwards, roughly a quarter of an hour per leaflet. The page is usable meanwhile.

Finish by telling the user: the watch list is edited on the page, new leaflets are looked for every 6 hours while the container runs, and `docker compose stop` stops it.

## Optional

- **Phone or another computer:** set `BIND=` in `.env` to this machine's LAN or Tailscale address, then `docker compose up -d`. The page has no login: anyone who can reach that address can read it and edit the watch list. Never expose it to the internet.
- **Tesco:** its site blocks automated downloads. The user saves the PDF, then: `docker compose cp <file>.pdf leaflet:/app/pdfs/<lastday>_tesco_<firstday>_ujsag.pdf` (dates as `2026-12-31`). It is read at the next refresh, or at once after `docker compose restart`.
- **Product groups:** edit `groups.txt`, then `docker compose restart`.
- **Update:** `git pull && docker compose up -d --build`. Data stays.

## Problems

- `HIBA ... claude:` in the log: sign-in or quota. Run the tiny request from step 3 and read its message.
- SPAR or INTERSPAR fails with `403`: their site sometimes refuses automated downloads. The program tries again every 6 hours. While the store still has a leaflet valid today, the error is only in the log, not on the page. Do not try to get around the block.
- One store fails and the others work: that store probably changed its site. Report it to the user; it does not affect the rest.
- Never run `docker compose down -v` or delete the volumes without the user's explicit yes: that erases the watch list and the processed leaflets.
