# 01 · System Architecture

> I'M PSYCHOLIC — AI-powered YouTube automation system
> Niche: Dark Psychology + Self-Improvement · Language: English · Audience: USA-first

## 1. Design goals

| Goal | How the architecture achieves it |
|---|---|
| Run on a constrained Android/AntiGem host | Single Python process: FastAPI + asyncio background tasks, SQLite (stdlib), no Redis/Postgres/Docker |
| Never lose production state | All state (jobs, videos, topics, audit) lives in SQLite with WAL; the job queue is a database table, not in-memory |
| Exactly 50 agents, never more | Fixed registry in `backend/app/agents.py`; new features assign capabilities to existing agents |
| Fail soft, never fabricate | Every external source failure yields "unavailable", never invented data; every error is recorded in `alerts` / `agent_runs` / `audit.log` |
| Publish only approved content | Multi-layer gates: QC → policy → license → manual approval switch → emergency stop |
| Quota-safe | All Gemini usage flows through `quota.record_usage()`; internal 80/15/5 budget buckets |

## 2. High-level component diagram

```
                         ┌─────────────────────────────────────────────┐
                         │  Browser (operator)                          │
                         │  React SPA  →  http://127.0.0.1:8765        │
                         └───────────────────────┬─────────────────────┘
                                                 │ HTTPS-less LAN/localhost, JWT bearer
 ┌───────────────────────────────────────────────▼───────────────────────────────────┐
 │  FastAPI process (uvicorn, 127.0.0.1:8765)        backend/app/main.py             │
 │                                                                                   │
 │  ┌──────────────────┐   ┌───────────────────────┐   ┌──────────────────────────┐  │
 │  │ REST API         │   │ Static SPA server     │   │ Lifespan startup         │  │
 │  │ app/api/routes.py│   │ frontend/dist (built) │   │ migrate / bootstrap /    │  │
 │  └────────┬─────────┘   └───────────────────────┘   │ restore schedule overrides│  │
 │           │                                          └────────────┬─────────────┘  │
 │           │ read/write                                             │ spawns         │
 │  ┌────────▼─────────────────────────────┐  ┌──────────────▼─────────────────────┐ │
 │  │ SQLite (WAL)  data/psycholic.db      │  │ asyncio background tasks           │ │
 │  │  12 business tables                  │  │  • MasterOrchestrator.loop()       │ │
 │  │  jobs · topics · videos · assets     │  │  • scheduler.run_forever() (30s)   │ │
 │  │  agent_runs · quota_events · alerts  │  └──────────────┬─────────────────────┘ │
 │  │  policy_checks · analytics_snapshots │                 │ claims jobs           │
 │  │  feedback_events · settings_kv · users                 ▼                       │ │
 │  └──────────────────────────────────────┘  ┌──────────────────────────────────────┐│
 │                                            │ Stage handlers (orchestrator.py)    ││
 │                                            │ research · select · script · audio  ││
 │                                            │ video · thumb · seo · gates ·       ││
 │                                            │ shorts · publish · analytics · quota││
 │                                            └──────────────┬───────────────────────┘│
 └───────────────────────────────────────────────────────────┼────────────────────────┘
                                                             │
        ┌────────────────────────────┬───────────────────────┼──────────────────────┐
        ▼                            ▼                       ▼                      ▼
 ┌──────────────┐         ┌──────────────────┐    ┌──────────────────┐   ┌─────────────────┐
 │ Engines      │         │ Providers        │    │ Media            │   │ Alerts          │
 │ research     │         │ gemini (text/    │    │ media/ffmpeg.py  │   │ alerts.py       │
 │ script       │         │  image/video)    │    │ render, assemble │   │ dashboard rows  │
 │ voice        │         │ elevenlabs (TTS) │    │ subtitles, shorts│   │ + Telegram push │
 │ video        │         │ youtube (upload, │    └──────────────────┘   └─────────────────┘
 │ shorts       │         │  analytics, OAuth│
 │ thumbnail    │         │ runway / kling / │
 │ seo          │         │ veo / local      │
 │ policy       │         │ research_sources │
 │ publish      │         │  (reddit/trends) │
 │ analytics    │         └──────────────────┘
 └──────────────┘
```

## 3. Process model

One OS process serves everything (`backend/app/main.py`):

1. **FastAPI / uvicorn** — REST API + built React dashboard (static files from `frontend/dist`).
2. **Master Orchestrator task** (`queue.py::MasterOrchestrator.loop`) — claims one job at a time from the `jobs` table, dispatches to the registered stage handler, records result/failure. Idle sleep 2 s.
3. **Scheduler task** (`scheduler.py::run_forever`) — every 30 s evaluates IST-based triggers and enqueues durable jobs with per-day firing markers in `settings_kv`.

Startup sequence (`lifespan`): `settings.ensure_dirs()` → `db.migrate()` → `security.bootstrap_app_secret()` → `security.ensure_admin_user()` → restore persisted schedule overrides → spawn the two background tasks. Shutdown cancels tasks and closes DB connections cleanly.

## 4. The production DAG

Physical execution order is enforced by the job chain — each stage handler enqueues the next stage only after it succeeds, so a restart resumes exactly where it stopped:

```
research_cycle ──► select_and_start ──► produce_script ──► produce_audio
                                                              │
                                                              ▼
extract_shorts ◄── final_gates ◄── produce_seo ◄── produce_thumbnail ◄── produce_video

Scheduled separately (never delay each other):
  publish_long   (03:00 IST, priority 10)   ← consumes ready_to_publish long-form queue
  publish_shorts (only explicitly configured times)
  analytics_sync (06:00 IST)
  quota_review   (hourly, priority 200)
  select_and_start kick (every 6 h, capacity-checked inside)
```

Key invariants:

- **Research never delays publishing.** `research_cycle` runs on its own schedule; `publish_long` picks from the ready queue regardless.
- **Shorts come only from completed long-form** (`parent_video_id` set; no independent topic research for Shorts).
- **Dedupe keys** (`script-{video_id}`, `audio-{video_id}`, …) guarantee a stage runs at most once per video even if enqueued twice.
- **Emergency stop** (`settings_kv.emergency_stop=1`) makes the orchestrator claim nothing until lifted.

## 5. Data flow for one video

```
topic (100-pt score ≥ 80 → 'queued')
  → select_and_start        creates videos row (status=pending, stage=script)
  → produce_script          agents 11-15  → script JSON stored on videos.script
  → produce_audio           agents 18/16/19/20 + ElevenLabs → data/storage/audio/{id}/line_*.mp3
  → produce_video           agents 24/25/22/23/21/26/27/28 + ffmpeg → data/storage/longform/final_{id}.mp4
  → produce_thumbnail       agents 29/30 (+32 brand check) → data/storage/thumbnails/
  → produce_seo             agents 33-37 → videos.metadata (title/desc/tags/hashtags)
  → final_gates             policy engine (deterministic gates + agent 41 review + manual-approval switch)
                             → status=ready_to_publish, then enqueues extract_shorts
  → extract_shorts          agent 13 picks moments → 2-3 vertical clips → own gates → scheduled
  → publish_long (03:00)    fresh agent-42 gate → YouTube resumable upload → verify read-back → status=published
  → analytics_sync (06:00)  real YouTube metrics → snapshots → agents 44/45/46/49 feedback loop
```

## 6. Storage layout

```
im-psycholic/
├── backend/
│   ├── app/                 Python package (API, engines, providers, queue, scheduler)
│   ├── tests/               pytest suite (68 tests)
│   ├── .env                 secrets (operator-provided; never committed)
│   └── data/                runtime state (when DATA_DIR defaults resolve here)
│       ├── logs/server.out  uvicorn stdout
│       └── server.pid
├── data/                    project-level DATA_DIR default (backend/.env sets ../data)
│   ├── psycholic.db         SQLite database (WAL)
│   ├── logs/app.log         rotating app log (5 MB × 5)
│   ├── logs/audit.log       append-only JSON audit trail
│   └── storage/{longform,shorts,thumbnails,audio,scenes,broll,subtitles}
├── assets/{bgm,sfx}         licensed media + licenses.json provenance (currently empty)
├── frontend/                React + Vite SPA → built to frontend/dist
├── scripts/                 start / stop / watchdog / build_frontend / get_youtube_token
└── docs/                    this documentation set
```

## 7. Extension points

| Need | Where to extend (no new agents) |
|---|---|
| New video provider | Add `backend/app/providers/video_<name>.py` with `generate_clip()`, register in `_ADAPTERS` + `VIDEO_PROVIDER_ORDER` (see `16-status-matrix.md` for a known defect in this path) |
| New research source | `backend/app/providers/research_sources.py` — must fail soft and carry provenance |
| New scheduled job | `scheduler.py::tick()` schedules list + a `@handler("...")` in `orchestrator.py` |
| New dashboard page | `frontend/src/pages/*.jsx` + nav entry in `App.jsx` |
| New capability | Assign to an **existing** agent in `agents.py` (registry is fixed at 50) |

## 8. Related documents

- `02-technology-stack.md` — why each technology was chosen (and the Android constraints that forced the pins)
- `06-agent-dependency-graph.md` — logical dependencies between the 50 agents
- `07-workflows.md` — step-by-step workflows for every pipeline
- `11-error-recovery.md` — retry/backoff/reclaim semantics of the queue
