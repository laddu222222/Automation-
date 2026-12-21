# 18 · Project Structure

> Repository layout of `im-psycholic/` with the responsibility of each file.
> Generated from the actual tree at documentation time.

```
im-psycholic/
│
├── README.md                     ← project overview (start here)
├── .env.example                  ← annotated environment template (never commit real .env)
│
├── docs/                         ← this documentation set (18 files)
│   ├── 01-architecture.md
│   ├── 02-technology-stack.md
│   ├── 03-database-schema.md
│   ├── 04-api-specification.md
│   ├── 05-agent-matrix.md        ← generated from agents.py (exactly 50 agents)
│   ├── 06-agent-dependency-graph.md
│   ├── 07-workflows.md
│   ├── 08-topic-scoring.md
│   ├── 09-quota-management.md
│   ├── 10-security-architecture.md
│   ├── 11-error-recovery.md
│   ├── 12-copyright-policy.md
│   ├── 13-deployment.md
│   ├── 14-operations-guide.md
│   ├── 15-testing.md
│   ├── 16-status-matrix.md       ← honest implemented/tested/partial/planned status
│   ├── 17-getting-started.md
│   └── 18-project-structure.md   ← this file
│
├── backend/
│   ├── requirements.txt          ← pinned deps (fastapi 0.115.14 / pydantic 1.10.27)
│   ├── .env                      ← operator secrets (runtime; git-ignored)
│   │
│   ├── app/                      ← the Python package
│   │   ├── main.py               ← FastAPI entrypoint: lifespan, CORS, SPA mount, run()
│   │   ├── config.py             ← Settings dataclass (env-driven) + CHANNEL_IDENTITY
│   │   ├── db.py                 ← SQLite layer: SCHEMA_V1, migrate(), tx(), queries
│   │   ├── agents.py             ← THE 50-AGENT registry + run_agent()/log_direct()
│   │   ├── queue.py              ← JobQueue (persistent queue) + MasterOrchestrator
│   │   ├── orchestrator.py       ← 13 stage handlers (the production DAG)
│   │   ├── scheduler.py          ← IST cron-like triggers + durable firing markers
│   │   ├── quota.py              ← 24h usage, 80/15/5 budgets, protection review
│   │   ├── security.py           ← PBKDF2, JWT (HS256), admin bootstrap, app secret
│   │   ├── alerts.py             ← notify()/list/ack (+ optional Telegram)
│   │   ├── logging_setup.py      ← rotating app.log + audit.log JSON lines
│   │   │
│   │   ├── api/
│   │   │   └── routes.py         ← all 28 REST endpoints (auth/status/jobs/videos/
│   │   │                            topics/agents/analytics/quota/alerts/settings/
│   │   │                            control/providers)
│   │   │
│   │   ├── engines/              ← business logic per domain
│   │   │   ├── research.py       ← research cycle, rubric, dedupe, selection
│   │   │   ├── script.py         ← agents 11-15 dialogue script pipeline
│   │   │   ├── voice.py          ← pronunciation, TTS, licensed BGM mix, audio QC
│   │   │   ├── video.py          ← agents 24/25/22/23/21/26/27/28 render pipeline
│   │   │   ├── shorts.py         ← moment selection, extraction, 9:16, captions
│   │   │   ├── thumbnail.py      ← concepts, ranking, Imagen/PIL render, brand check
│   │   │   ├── seo.py            ← agents 33-37 metadata bundle + validation
│   │   │   ├── policy.py         ← license/originality gates, agent 41/42, stop logic
│   │   │   ├── publish.py        ← gates → upload → verify → record; Shorts schedule
│   │   │   └── analytics.py      ← real YouTube sync, YPP block, agents 44/45/46/49
│   │   │
│   │   ├── providers/            ← external integrations (all fail soft)
│   │   │   ├── gemini.py         ← REST text/JSON/image/video + quota recording
│   │   │   ├── elevenlabs.py     ← per-line TTS, voice mapping, health probe
│   │   │   ├── youtube.py        ← OAuth, resumable upload, playlists, analytics
│   │   │   ├── research_sources.py ← reddit / youtube search / google trends (provenance)
│   │   │   ├── video_base.py     ← provider chain dispatcher (⚠ known import defect)
│   │   │   ├── video_veo.py      ← Google Veo adapter
│   │   │   ├── video_runway.py   ← Runway adapter
│   │   │   ├── video_kling.py    ← Kling adapter (JWT-signed requests)
│   │   │   └── video_local.py    ← guaranteed fallback: still → ffmpeg camera move
│   │   │
│   │   └── media/
│   │       └── ffmpeg.py         ← all ffmpeg/ffprobe wrappers (thread-safe, timeouts)
│   │
│   ├── tests/                    ← pytest suite (68 tests)
│   │   ├── conftest.py           ← isolated DATA_DIR env, migrated DB, test admin
│   │   ├── test_agents.py        ← 9  (registry invariants)
│   │   ├── test_api.py           ← 10 (auth + endpoints)
│   │   ├── test_ffmpeg.py        ← 6  (real media operations)
│   │   ├── test_pipeline_integration.py ← 2 (end-to-end + restart safety)
│   │   ├── test_policy.py        ← 7  (gates + stop/pause)
│   │   ├── test_queue.py         ← 8  (queue semantics + reclaim)
│   │   ├── test_research_script.py ← 10 (rubric, dedupe, script parsing)
│   │   ├── test_scheduler.py     ← 4  (IST triggers + markers)
│   │   ├── test_security.py      ← 6  (PBKDF2 + JWT + bootstrap)
│   │   └── test_shorts.py        ← 6  (timeline + moment parsing)
│   │
│   └── data/                     ← runtime state when started via scripts/
│       ├── server.pid
│       └── logs/server.out
│
├── frontend/                     ← React dashboard (Vite + pnpm)
│   ├── package.json  vite.config.js  index.html  pnpm-lock.yaml
│   ├── dist/                     ← BUILD OUTPUT served statically by FastAPI
│   └── src/
│       ├── main.jsx              ← React root
│       ├── App.jsx               ← login flow + 9-page navigation shell
│       ├── api.js                ← fetch wrapper, JWT storage, 401 logout event
│       ├── components.jsx        ← Card/Stat/Chip/Toast/useData helpers
│       ├── styles.css            ← dark theme (CSS variables)
│       └── pages/
│           ├── Overview.jsx      ← health snapshot + quota bars + switches
│           ├── Production.jsx    ← video pipeline + approve/publish/retry
│           ├── Research.jsx      ← topic library + run-research
│           ├── Agents.jsx        ← 50-agent matrix + run audit
│           ├── Jobs.jsx          ← queue browser + retry/cancel
│           ├── Analytics.jsx     ← snapshots + YPP + sync
│           ├── Quota.jsx         ← Gemini bucket bars + allowance
│           ├── Alerts.jsx        ← failure feed + ack
│           └── Settings.jsx      ← stops/pauses/schedules/provider order
│
├── scripts/                      ← operator shell tools (bash, no sudo)
│   ├── start.sh                  ← build-if-needed + uvicorn 127.0.0.1:8765 + pid file
│   ├── stop.sh                   ← graceful SIGTERM + pid cleanup
│   ├── watchdog.sh               ← restart loop if the backend died (default 120 s)
│   ├── build_frontend.sh         ← pnpm install (if needed) + pnpm build → dist
│   └── get_youtube_token.py      ← OAuth flow → writes YOUTUBE_REFRESH_TOKEN to .env
│
├── assets/                       ← licensed media library (provenance required)
│   ├── bgm/                      ← (empty today) + licenses.json required
│   └── sfx/                      ← (empty today) + licenses.json required
│
└── data/                         ← DATA_DIR default (created at first boot)
    ├── psycholic.db(-wal,-shm)   ← all persistent state
    ├── logs/app.log              ← rotating application log
    ├── logs/audit.log            ← append-only JSON audit trail
    └── storage/
        ├── longform/             ← master_*.mp4, final_*.mp4
        ├── audio/                ← line_*.mp3, voice_*.mp3 per video
        ├── scenes/               ← scene clips + graded clips per video
        ├── thumbnails/           ← thumb_*.png
        ├── subtitles/            ← subs_*.srt
        ├── shorts/               ← short_*_{raw,916,final}.mp4 + srt + thumb
        └── broll/                ← b-roll assets
```

## Conventions

| Convention | Detail |
|---|---|
| One handler per job type | `@handler("name")` in `orchestrator.py`; handlers enqueue the next stage |
| Engines are pure logic | no FastAPI imports in `engines/`; they take/return dicts and DB rows |
| Providers fail soft | return `None`/`[]` or raise `ProviderError(retryable=...)`; never fabricate |
| Every agent run is audited | `run_agent()` (LLM) or `log_direct()` (tool) → `agent_runs` row |
| All secrets from env | `config._env()` only; no credentials in code |
| Docs mirror code | docs reference real paths; `05-agent-matrix.md` is generated from `agents.py` |

## Size snapshot (documentation time)

| Area | Files |
|---|---|
| Backend package (`app/`) | 24 Python modules |
| Tests | 10 files, 68 tests, all passing |
| Frontend | 9 pages + shell (15 source files) + built `dist/` |
| Scripts | 5 |
| Docs | 18 + `README.md` |
