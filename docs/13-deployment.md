# 13 · Deployment

> Target host: AntiGem Linux on Android (Termux-style), unprivileged user,
> `pkg` package manager, no sudo/systemd/Docker. All paths relative to the
> project root `im-psycholic/`.

## 1. Prerequisites

```bash
# Python 3.14 (already present on the host)
python --version

# ffmpeg 9.1 + ffprobe
pkg install ffmpeg

# Pillow (optional but recommended for thumbnails)
pkg install python-pillow

# Node/pnpm for building the dashboard (only needed once, or when UI changes)
pkg install nodejs-lts pnpm   # or use the preinstalled pnpm
```

Python dependencies:

```bash
cd backend
pip install -r requirements.txt
# fastapi==0.115.14  pydantic==1.10.27  starlette  uvicorn  httpx  python-dotenv  pytest
```

> **Why these pins:** pydantic v2 needs `pydantic-core` (Rust) which has no
> `aarch64-linux-android` wheel and cannot be built here — see `02-technology-stack.md`.

## 2. Configuration

```bash
cp .env.example backend/.env
$EDITOR backend/.env
```

Minimum to become fully operational:

| Key | Purpose |
|---|---|
| `APP_SECRET` | leave blank/default → auto-generated random secret on first boot |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | dashboard login — **change the password** |
| `GEMINI_API_KEY` | unlocks research, scripts, agents, thumbnails, Veo |
| `ELEVENLABS_API_KEY` + `ELEVEN_VOICE_MALE/FEMALE` | unlocks voice synthesis |
| `YOUTUBE_CLIENT_ID/SECRET/REFRESH_TOKEN` | unlocks publishing + analytics |

Without keys the system still boots, serves the dashboard, runs the queue and
scheduler, and reports each integration as "not configured" (see
`17-getting-started.md`).

### YouTube OAuth token

```bash
python scripts/get_youtube_token.py
# prints a consent URL → approve → paste the localhost redirect URL back
# writes YOUTUBE_REFRESH_TOKEN into backend/.env automatically
# NOTE: an OAuth app in "Testing" status issues 7-day tokens; set it to
# "In production" in Google Cloud Console for long-lived tokens.
```

## 3. Build the dashboard (once)

```bash
scripts/build_frontend.sh
# → frontend/dist/index.html (+ assets) — served directly by FastAPI
```

`scripts/start.sh` runs this automatically if `frontend/dist/index.html` is
missing (a failed build only warns — the API still runs).

## 4. Start / stop / monitor

```bash
scripts/start.sh      # builds frontend if needed, starts uvicorn (127.0.0.1:8765)
                      # writes backend/data/server.pid, logs → backend/data/logs/server.out
scripts/stop.sh       # graceful SIGTERM + removes pid file
scripts/watchdog.sh   # optional: loop that restarts the backend if it died
                      # usage: watchdog.sh [interval_seconds]  (default 120)
```

Verify:

```bash
curl http://127.0.0.1:8765/api/health
# {"ok":true,"service":"psycholic","agents":50,"db":".../data/psycholic.db"}
```

Dashboard: open `http://127.0.0.1:8765` in a browser on the device.

### Run in foreground (development)

```bash
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload
```

## 5. What starts with the process

1. `settings.ensure_dirs()` — creates `data/`, `storage/{longform,shorts,
   thumbnails,audio,scenes,broll,subtitles}`, `logs/`.
2. `db.migrate()` — applies `SCHEMA_V1` on first run (12 business tables).
3. `security.bootstrap_app_secret()` — random JWT secret persisted if default.
4. `security.ensure_admin_user()` — creates the admin from env (first run only).
5. Restores persisted schedule overrides from `settings_kv`.
6. Spawns **orchestrator** and **scheduler** asyncio tasks.

On shutdown: tasks cancelled, DB connections closed, audit `backend_stop`.

## 6. Ports, files, processes

| Item | Value |
|---|---|
| Listen address | `127.0.0.1:8765` (loopback only — not LAN-exposed) |
| PID file | `backend/data/server.pid` |
| Server log | `backend/data/logs/server.out` (stdout) |
| App log | `data/logs/app.log` (rotating 5 MB × 5) |
| Audit log | `data/logs/audit.log` (append-only JSON lines) |
| Database | `data/psycholic.db` (+ `-wal`, `-shm`) |
| Media | `data/storage/...` |
| Env file | `backend/.env` |

## 7. First production boot checklist

```
[ ] ffmpeg -version works
[ ] backend/.env filled (admin password changed!)
[ ] scripts/build_frontend.sh produced frontend/dist
[ ] scripts/start.sh → /api/health returns ok
[ ] login at http://127.0.0.1:8765 works
[ ] Settings page: schedules look right (research 03:00, publish 03:00, analytics 06:00 IST)
[ ] Settings page: SHORTS times left empty until you decide them
[ ] Providers page: ffmpeg detected; each provider shows configured/not-configured
[ ] (after keys) Providers page: gemini/elevenlabs/youtube probes return ok
[ ] (after keys) POST /api/topics/run-research → job completes, topics appear
[ ] watchdog.sh running if unattended operation is required
```

## 8. Upgrades

```bash
scripts/stop.sh
cp -r data data-backup-$(date +%F)        # manual backup (no auto-backup yet)
git pull / copy new files                 # docs-only changes need no restart of deps
pip install -r backend/requirements.txt   # only if requirements changed
cd frontend && pnpm install && pnpm build # only if frontend changed
scripts/start.sh
```

Schema changes: add `SCHEMA_V2` block + version step in `db.migrate()`
(forward-only; current schema version = 1).

## 9. Uninstall / reset

```bash
scripts/stop.sh
rm -rf data backend/data frontend/dist    # database, logs, media, built UI
rm -f backend/.env                        # secrets
```

## 10. Environment configuration template

The full annotated template is `.env.example` (2809 bytes) covering: Core,
Gemini (+ budgets 80/15/5), ElevenLabs, Video providers (chain
`veo,runway,kling,local`), YouTube, Schedules (IST), Production targets
(1 long-form/day, 2–3 Shorts, 480/600 s), Notifications (Telegram),
Security (JWT 12 h, retries 30 s/1800 s, 5 attempts). Never commit real `.env`.
