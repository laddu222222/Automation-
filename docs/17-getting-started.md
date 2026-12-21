# 17 · Getting Started

> Zero-to-dashboard in about 15 minutes. Full detail in `13-deployment.md`;
> day-2 operations in `14-operations-guide.md`.

## 0. What you need

- This device (AntiGem Linux / Android, unprivileged user — **no sudo required**)
- Python 3.14, `pkg` available
- Optional keys (the system boots and is usable **without** them):

  | Key | Unlocks |
  |---|---|
  | `GEMINI_API_KEY` (+ `_2`/`_3` or `GEMINI_API_KEYS`) | research, scripts, all LLM agents, thumbnails (Imagen), Veo; keys rotate automatically |
  | `ELEVENLABS_API_KEY` + 2 voice IDs | voice synthesis |
  | `YOUTUBE_CLIENT_ID/SECRET/REFRESH_TOKEN` | publishing + analytics |
  | `RUNWAY_API_KEY` / `KLING_ACCESS_KEY+SECRET` | extra video providers |
  | `PEXELS_API_KEY` / `PIXABAY_API_KEY` | optional stock media (add `stock` to `VIDEO_PROVIDER_ORDER`) |
  | `TELEGRAM_BOT_TOKEN/CHAT_ID` | alert push (optional) |
  | `POLLINATIONS_*` | free image generation (on by default; no key required) |
  | `YOUTUBE_SEO_PLUGIN_ENABLED/JS` | local AntiGem youtube-automation SEO enrichment (on when the extension exists) |
  | `BLENDER_FORGE_ENABLED/JS` + `THUMBNAIL_3D_ENABLED` | local 3D accent words on thumbnails (pure JS/CPU, no Blender binary) |
  | `TWO_D_STUDIO_ENABLED/DIR` + `SHORTS_2D_INTRO/STYLE` | branded 9:16 kinetic intro cards for Shorts (FFmpeg) |

## 1. Install system bits

```bash
pkg install ffmpeg                # 9.1 — required (rendering, QC, Shorts)
pkg install python-pillow         # optional — thumbnail fallback/artwork
```

## 2. Install Python deps

```bash
cd backend
pip install -r requirements.txt
# fastapi==0.115.14  pydantic==1.10.27  starlette  uvicorn  httpx  python-dotenv  pytest
```

> The FastAPI/pydantic pins are **intentional**: pydantic v2 has no wheel for
> `aarch64-linux-android` and cannot compile here (`02-technology-stack.md`).

## 3. Configure

```bash
cp .env.example backend/.env
$EDITOR backend/.env
```

Must change before first boot:

```ini
ADMIN_PASSWORD=your-strong-password      # default fallback is weak — override it
```

Fill keys as you get them; leave blanks if you don't — everything degrades to
"honest idle" (jobs return `skipped: ... not configured`, providers page shows
`not configured`).

## 4. Build the dashboard

```bash
scripts/build_frontend.sh        # pnpm install (first time) + pnpm build → frontend/dist
```

## 5. Run tests (recommended)

```bash
cd backend && python -m pytest -q      # 68 tests, ~2 min, no keys needed
```

## 6. Start

```bash
scripts/start.sh
curl http://127.0.0.1:8765/api/health
# {"ok":true,"service":"psycholic","agents":50,"db":".../data/psycholic.db"}
```

Open **http://127.0.0.1:8765** → log in with `ADMIN_USERNAME` / `ADMIN_PASSWORD`.

What just started: API + static dashboard, the Master Orchestrator (queue
worker), and the IST scheduler — all inside one process
(`127.0.0.1:8765`, loopback only).

```bash
scripts/stop.sh                  # graceful stop
scripts/watchdog.sh              # optional auto-restart loop (120 s default)
```

## 7. First things to do in the dashboard

1. **Settings** — confirm schedules (research 03:00, publish 03:00,
   analytics 06:00 IST). Leave **Shorts times empty** until you deliberately
   choose them — the system will never assume times for you.
2. **Providers** — check `ffmpeg` version is reported and each provider shows
   configured/not-configured.
3. **Agents (50)** — browse the fixed registry by category (this is the
   responsibility matrix from spec §7).
4. **Gemini Quota** — set an allowance if you want internal 80/15/5 limits
   enforced; otherwise usage is tracked but unlimited internally.

## 8. Add keys (when you have them)

```bash
$EDITOR backend/.env             # add GEMINI_API_KEY=..., etc.
scripts/stop.sh && scripts/start.sh
```

Verify: `GET /api/providers` → each probe flips to `ok: true`.

YouTube OAuth helper:

```bash
python scripts/get_youtube_token.py
# → prints consent URL → approve → paste the localhost redirect URL back
#   (writes YOUTUBE_REFRESH_TOKEN into backend/.env automatically)
```

## 9. First real run (with Gemini key)

```
Research → "Run research now"
   → job research_cycle completes → topics appear with scores
   → (⚠ known defect: only <70 topics persist today — see 16-status-matrix.md)
Production → "Start production" (POST /api/control/production-start)
   → select_and_start picks the best queued topic (1/day capacity)
   → script → audio → video → thumbnail → SEO → gates → ready_to_publish
   → 03:00 IST publish_long uploads it (requires YouTube OAuth)
   → extract_shorts creates 2–3 vertical clips from the same video
   → 06:00 IST analytics_sync records real metrics
```

Watch progress: **Jobs** (queue), **Production** (per-video stage), **Alerts**
(any failure, with stage and context).

## 10. Troubleshooting first run

| Symptom | Fix |
|---|---|
| "Frontend not built yet" at `/` | `scripts/build_frontend.sh`, restart |
| research job `skipped: GEMINI_API_KEY not configured` | add key, restart |
| scene generation fails: `No module named 'app.providers.veo'` | **known defect** — see `16-status-matrix.md` §3 |
| topics < 70 only, DB error `13 values for 12 columns` | **known defect** — see `16-status-matrix.md` §3 |
| `skipped: YouTube OAuth not configured` | run `scripts/get_youtube_token.py` |
| Shorts never publish | set Shorts times in Settings (intentional) |
| 401 everywhere | token expired (12 h) — log in again |

## 11. Where to go next

| Doc | Read when |
|---|---|
| `01-architecture.md` | you want the big picture |
| `07-workflows.md` | you want to follow a video through every stage |
| `14-operations-guide.md` | running it day to day |
| `16-status-matrix.md` | you need the honest implemented/tested/partial list |
| `15-testing.md` | you want to run or extend the test suite |
