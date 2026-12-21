# 02 · Technology Stack (and why)

> Every choice below is constrained by the actual runtime: **AntiGem Linux on Android
> (Termux-style), no root/sudo, no Docker, no system services, aarch64**.

## 1. Runtime constraints that shaped the stack

| Constraint | Consequence |
|---|---|
| No sudo / no system packages beyond `pkg` | Everything must run as an unprivileged user process |
| No Redis / no Postgres / no Docker | SQLite + an application-level job queue instead of external middleware |
| Python 3.14 on `aarch64-linux-android` | **pydantic v2 cannot be installed** (no `pydantic-core` wheel for this platform; Rust build fails) → FastAPI pinned to the pydantic-v1-compatible line |
| ffmpeg needed for all media work | ffmpeg 9.1 installed via `pkg install ffmpeg`; invoked through subprocess wrappers |
| Pillow needed for thumbnails | installed via `pkg install python-pillow` (optional — PIL fallback degrades gracefully) |
| Single CPU/limited RAM | one worker process, `asyncio` concurrency, ffmpeg runs in threads with generous timeouts |

## 2. Backend

| Layer | Technology | Version / pin | Justification |
|---|---|---|---|
| Web framework | **FastAPI** | `==0.115.14` | Async-native, OpenAPI docs, tight Starlette integration; the 0.115.x line is the last one fully compatible with pydantic v1 |
| Validation | **pydantic** | `==1.10.27` | v2 is uninstallable on this platform (see above). v1 models power request bodies (`LoginIn`, `SettingsIn`, `AllowanceIn`) |
| ASGI server | **uvicorn** | `>=0.30` | Production-grade asyncio server; binds `127.0.0.1:8765` |
| HTTP client | **httpx** | `>=0.27` | Async REST calls to Gemini, ElevenLabs, YouTube, Reddit, Google Trends; timeouts + retries under our control |
| Config | **python-dotenv** | `>=1.0` | Loads `backend/.env`; optional at runtime (code degrades if missing) |
| Database | **SQLite** (stdlib `sqlite3`) | built-in | Zero-dependency persistence; WAL journal + `busy_timeout=30000` for concurrent reader/writer safety |
| Job queue | **custom, SQLite-backed** (`app/queue.py`) | in-repo | Jobs survive restarts, dedupe keys prevent double execution, heartbeat reclaim recovers crashed workers — all without Redis |
| Scheduler | **custom, IST-cron-like** (`app/scheduler.py`) | in-repo | Durable per-day firing markers in `settings_kv`; restart-safe (fires later the same day if missed) |
| Auth crypto | **stdlib** (`hashlib.pbkdf2_hmac`, `hmac`) | built-in | PBKDF2-HMAC-SHA256 @ 310 000 iterations + minimal HS256 JWT — no `bcrypt`/`PyJWT` build risk on Android |
| Media | **ffmpeg / ffprobe** | 9.1 via `pkg` | Rendering, concat, loudnorm, subtitle burn, vertical crop, segment extraction |
| Images | **Pillow** | via `pkg install python-pillow` | Thumbnail text overlay + procedural fallback artwork; optional |
| Tests | **pytest** | `>=8.0` | Full suite: 68 tests including an end-to-end pipeline test with real ffmpeg rendering |
| LLM access | **Gemini REST** direct (`generativelanguage.googleapis.com`) | — | No official SDK dependency → fewer version conflicts; every call records quota usage and retries with backoff |

### Why no message broker?

The master prompt forbids losing production state. A SQLite `jobs` table with
`status`, `attempts`, `run_after`, `dedupe_key`, `worker`, `heartbeat` columns
provides durable enqueue, atomic claim (`UPDATE ... WHERE status='queued'` inside a
transaction), exponential backoff, and crash reclaim — verified by
`backend/tests/test_queue.py` (8 tests). A broker like Redis would add an external
service the Android host cannot reliably run.

## 3. Frontend

| Layer | Technology | Justification |
|---|---|---|
| UI framework | **React 18** (Vite build) | Component model fits the dashboard's 9 pages; fast HMR during development |
| Build | **Vite + pnpm** | `frontend/dist` is produced by `scripts/build_frontend.sh` and served **statically by FastAPI** — no separate web server needed |
| API client | plain `fetch` wrapper (`src/api.js`) | Bearer token in `localStorage`; 401 → forced logout event |
| Styling | hand-written `src/styles.css` (CSS variables, dark theme) | zero CSS-framework weight on a mobile host |

Dashboard pages: Overview, Production, Research, Agents (50), Jobs, Analytics,
Gemini Quota, Alerts, Settings.

## 4. External providers

| Provider | Purpose | Config keys | Status |
|---|---|---|---|
| **Google Gemini** | Text/JSON generation for agents, Imagen thumbnails, Veo video | `GEMINI_API_KEY`, `GEMINI_API_KEY_2/3` (or `GEMINI_API_KEYS`), model names | implemented; live text/JSON verified; free tier rotates across keys |
| **Pollinations.ai** | Free image generation for thumbnails and scene stills | none (optional `POLLINATIONS_API_KEY`) | implemented; tried before Gemini/PIL |
| **ElevenLabs** | Two permanent podcast voices (male/female), per-line TTS | `ELEVENLABS_API_KEY`, `ELEVEN_VOICE_MALE/FEMALE` | implemented; live TTS verified |
| **YouTube Data API v3 + Analytics API** | Uploads (resumable), playlists, thumbnails, channel/video statistics, CTR & retention | `YOUTUBE_CLIENT_ID/SECRET/REFRESH_TOKEN`, `YOUTUBE_API_KEY` | implemented; OAuth live (`connected: XXX. LADDU`) |
| **Runway / Kling** | Alternative video-generation providers in the fallback chain | `RUNWAY_API_KEY`, `KLING_ACCESS_KEY/SECRET` | adapters implemented; Kling live, Runway optional |
| **Pexels / Pixabay** (optional) | Stock video/photo lookup (opt-in only) | `PEXELS_API_KEY`, `PIXABAY_API_KEY` | implemented but dormant; add `stock` to `VIDEO_PROVIDER_ORDER` to use |
| **AntiGem youtube-automation SEO plugin** | Live YouTube Suggest keywords, competitor gaps, title matrix, 15s hook, JSON-LD key moments, SEO audit | `YOUTUBE_SEO_PLUGIN_ENABLED`, `YOUTUBE_SEO_PLUGIN_JS` | integrated as fail-soft enrichment for SEO agents 33–37 |
| **AntiGem Blender Forge** (local) | Real 3D word meshes + transparent CPU-rendered PNG accents for thumbnails; optional turntable b-roll | `BLENDER_FORGE_ENABLED`, `BLENDER_FORGE_JS`, `BLENDER_FORGE_TIMEOUT`, `THUMBNAIL_3D_ENABLED` | integrated; pure JS/CPU (Node + Pillow composite), no Blender binary required |
| **AntiGem 2D Video Editing Studio** (local) | Branded 9:16 kinetic intro cards + cover stills for Shorts (6 styles) | `TWO_D_STUDIO_ENABLED`, `TWO_D_STUDIO_DIR`, `SHORTS_2D_INTRO`, `SHORTS_2D_STYLE` | integrated; real FFmpeg render, prepended only when the Short still fits 20–30 s |
| **Reddit / Google Trends** | Key-less research sources (fail soft) | none | implemented; network-dependent, fails soft to "unavailable" |
| **Telegram** (optional) | Alert push notifications | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | implemented; test notification verified |

All provider calls follow the same contract: record quota usage, retry
retryable errors with backoff, raise `ProviderError` otherwise — **never fabricate a
result**. Health probes are exposed at `GET /api/providers`.

## 5. What was deliberately NOT used

- **Redis / RabbitMQ** — unavailable on host; queue lives in SQLite.
- **Postgres / MySQL** — same reason; SQLite WAL is sufficient for a single writer.
- **Docker / systemd** — no container or service manager on Android; process managed by `scripts/start.sh` / `stop.sh` / `watchdog.sh`.
- **pydantic v2 / FastAPI ≥ 0.116** — uninstallable on `aarch64-linux-android`.
- **Official Google/YouTube SDKs** — direct REST via httpx avoids SDK dependency chains and version drift.
- **ORM (SQLAlchemy)** — explicit SQL keeps the schema document (`03-database-schema.md`) the single source of truth and keeps startup instant.

## 6. Pinned requirements (verbatim)

`backend/requirements.txt`:

```
# Pinned for this Android/Termux runtime (Python 3.14, aarch64-android):
# pydantic v2 requires pydantic-core (Rust) which has NO wheel for this
# platform, so we pin FastAPI's pydantic-v1 compatible line.
fastapi==0.115.14
pydantic==1.10.27
starlette>=0.40,<0.47
uvicorn>=0.30
httpx>=0.27
python-dotenv>=1.0
pytest>=8.0
# Pillow is optional (pkg install python-pillow); thumbnail fallback works without it.
```
