# I'M PSYCHOLIC — AI-Powered YouTube Automation System

Automated production pipeline for a **Dark Psychology + Self-Improvement**
YouTube channel: research → script → voice → video → Shorts → policy gates →
publish → analytics feedback loop — orchestrated by **exactly 50 AI agents**
running on a single Python process with SQLite persistence.

> **Environment:** AntiGem Linux on Android (Termux-style) — no sudo, no Docker,
> no Redis/Postgres. Everything runs unprivileged on `127.0.0.1:8765`.

---

## Status at a glance

| Layer | Status |
|---|---|
| Platform (queue, scheduler, API, security, policy gates, media pipeline, Shorts, dashboard) | ✅ **Implemented + tested — 80 pytest tests passing**, including an end-to-end render with real ffmpeg |
| Provider integrations (Gemini, ElevenLabs, YouTube OAuth, Runway/Kling/Veo, Telegram) | 🟡 **Code complete, integration-untested until API keys are supplied** |
| Known defects (2) + partial features | 🟠 Listed honestly in [`docs/16-status-matrix.md`](docs/16-status-matrix.md) §3 |

**Nothing here claims features it does not have.** The status matrix
(`docs/16-status-matrix.md`) labels every feature Implemented+Tested /
Implemented (pending keys) / Partial / Planned, per the master prompt's strict
engineering rules.

---

## Quick start

```bash
pkg install ffmpeg python-pillow          # media + thumbnails
cd backend && pip install -r requirements.txt
cp ../.env.example .env && $EDITOR .env   # change ADMIN_PASSWORD; add keys later
cd .. && scripts/build_frontend.sh        # build the dashboard once
cd backend && python -m pytest -q         # 80 tests, no keys needed
cd .. && scripts/start.sh                 # → http://127.0.0.1:8765
```

Full walkthrough: [`docs/17-getting-started.md`](docs/17-getting-started.md).

---

## How it works

```
03:00 IST  research_cycle ─► 100-point topic scoring (≥80 queued, 70-79 reserve, <70 reject)
           select_and_start ─► 1 video/day capacity + quota guards
           produce_script   ─► agents 11-15 (dialogue, hook, scenes, QC)
           produce_audio    ─► agents 18/16/19/20 (pronunciation, TTS, licensed BGM, QC)
           produce_video    ─► agents 24/25/22/23/21/26/27/28 + ffmpeg (render, subtitles, QC)
           produce_thumbnail─► agents 29/30/32 + Blender Forge 3D accent word
           produce_seo      ─► agents 33-37
           final_gates      ─► deterministic gates + agent 41/42 policy review
                               → ready_to_publish
03:00 IST  publish_long     ─► fresh gate → resumable YouTube upload → verify → published
           extract_shorts   ─► 2-3 vertical clips from THIS video (own gates)
                                + optional 2D Studio kinetic intro card
cfg times  publish_shorts   ─► only at explicitly configured times (never assumed)
06:00 IST  analytics_sync   ─► real YouTube metrics → YPP tracking → agents 44/45/46/49
                               → Learning Feedback Loop (topic weight adjustments)
hourly     quota_review     ─► internal Gemini budgets 80 / 15 / 5 %
```

Every stage enqueues the next only on success and persists its state in SQLite,
so a crash resumes mid-pipeline — no stage is ever restarted unnecessarily, and
nothing unapproved or policy-blocked ever publishes.

## Key design decisions

| Decision | Why |
|---|---|
| SQLite + custom persistent job queue | survives restarts, atomic claims, dedupe keys, heartbeat reclaim — without Redis the Android host can't run |
| FastAPI 0.115.14 + pydantic 1.10.27 | pydantic v2 has no aarch64-android wheel and can't compile (no Rust) |
| Direct REST providers (httpx) | no SDK dependency chains on a constrained runtime |
| Stdlib crypto (PBKDF2 310k + HS256 JWT) | no native builds; tested in `test_security.py` |
| Exactly 50 agents, fixed registry | spec §7: new features assign capabilities to existing agents, never new ones |
| Fail soft, never fabricate | unavailable sources contribute nothing; every failure lands in `alerts` + `audit.log` |
| ffmpeg for all media | real renders only — even tests render real mp4s |

## Repository map

```
im-psycholic/
├── README.md            ← you are here
├── .env.example         ← environment template (copy to backend/.env)
├── docs/                ← 18 documents: architecture → status matrix
├── backend/             ← FastAPI app (app/), tests/ (80 tests), requirements.txt
├── frontend/            ← React dashboard → built to frontend/dist (served by API)
├── scripts/             ← start / stop / watchdog / build_frontend / get_youtube_token
├── assets/              ← licensed BGM/SFX + licenses.json provenance (empty today)
└── data/                ← SQLite DB, logs (app + audit), media storage
```

## Documentation

| Doc | Contents |
|---|---|
| [01-architecture](docs/01-architecture.md) | components, process model, production DAG, data flow |
| [02-technology-stack](docs/02-technology-stack.md) | every technology + Android constraints that forced it |
| [03-database-schema](docs/03-database-schema.md) | all 12 tables, indexes, query patterns |
| [04-api-specification](docs/04-api-specification.md) | 28 REST endpoints, auth, errors, examples |
| [05-agent-matrix](docs/05-agent-matrix.md) | **exactly 50 agents** — responsibility/inputs/outputs/tools/model/retries/quality |
| [06-agent-dependency-graph](docs/06-agent-dependency-graph.md) | full dependency edges + execution chains |
| [07-workflows](docs/07-workflows.md) | research, script, voice, video, Shorts, publishing, analytics |
| [08-topic-scoring](docs/08-topic-scoring.md) | 100-point rubric, thresholds, dedupe, selection |
| [09-quota-management](docs/09-quota-management.md) | Gemini 80/15/5 internal budgets + protection |
| [10-security-architecture](docs/10-security-architecture.md) | PBKDF2, JWT, secrets, audit, safety limits |
| [11-error-recovery](docs/11-error-recovery.md) | 6-layer retry/backoff/reclaim strategy |
| [12-copyright-policy](docs/12-copyright-policy.md) | license/originality gates, agent 41/42, disclosure |
| [13-deployment](docs/13-deployment.md) | install, config, start/stop, upgrade |
| [14-operations-guide](docs/14-operations-guide.md) | daily runbook, monitoring, troubleshooting |
| [15-testing](docs/15-testing.md) | 80-test inventory, isolation, what's uncovered |
| [16-status-matrix](docs/16-status-matrix.md) | **honest status of every feature + known defects** |
| [17-getting-started](docs/17-getting-started.md) | 15-minute first run |
| [18-project-structure](docs/18-project-structure.md) | full file tree with responsibilities |

## Honest limitations (summary)

1. **Two known defects in untested paths** — the eligible-topic INSERT in
   `research.py` (13 placeholders / 12 columns) and the video provider-chain
   import (`app.providers.{name}` vs `video_{name}`); both documented in
   `16-status-matrix.md` §3 with reproduction detail.
2. **All external integrations await real API keys** — implemented, health-checked,
   but not yet executed against live services.
3. **9 of 50 agents are registered but not yet wired** into a workflow
   (1, 2, 7, 17, 31, 42, 47, 48, 50 — details in `06`/`16`).
4. **`assets/bgm` and `assets/sfx` are empty** — output is dialogue-only until
   licensed tracks + `licenses.json` are added (by design: no unlicensed music).
5. **No automated database backup, no login rate limiting, CORS `*`** —
   mitigated today by loopback-only binding; listed in the status matrix.
6. **Shorts never publish until you configure times** — intentional: the system
   refuses to assume schedules.

## License & content policy

Original content only: all scenes/thumbnails are generated (3D cinematic
stickman universe), every non-original asset must carry a `license_ref`, AI
content is self-disclosed on upload, and dark-psychology material is bounded to
awareness/protection/self-improvement — never teaching manipulation. Nothing
publishes without passing every gate. See [`docs/12-copyright-policy.md`](docs/12-copyright-policy.md).
