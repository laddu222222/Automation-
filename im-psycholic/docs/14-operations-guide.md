# 14 · Operations & Maintenance Guide

> Day-2 operations for the I'M PSYCHOLIC system. Companion to
> `13-deployment.md` (install) and `11-error-recovery.md` (failures).

## 1. Daily rhythm (what runs when, IST)

| Time | What happens | Where to look |
|---|---|---|
| 03:00 | `research_cycle` → topics scored & queued; `select_and_start` may start today's video | Research page, Jobs page |
| 03:00 | `publish_long` publishes the oldest ready long-form | Production page → status `published` |
| every 6 h | `select_and_start` kick (capacity-checked) | Jobs page |
| hourly | `quota_review` → QUOTA_LOW / QUOTA_EXCEEDED alerts | Gemini Quota page, Alerts |
| 06:00 | `analytics_sync` → snapshots, YPP block, agent 44/45/46/49 findings | Analytics page |
| configured times | `publish_shorts` (one short per firing) | Settings → Shorts times |
| continuously | orchestrator drains the queue (2 s idle poll) | Jobs page |

Operator touch-points that are **not** automatic: approving videos when
`require_manual_approval` is on, setting Shorts publish times, supplying keys,
acknowledging alerts, requeueing dead jobs.

## 2. Dashboard pages

| Page | Use it for |
|---|---|
| **Overview** | health snapshot: videos/topics by status, job counts, open alerts, emergency/pause/manual switches, today's output vs targets, quota bars, latest analytics, schedule summary, handler list |
| **Production** | long-form pipeline rows with status/stage; approve / publish-now / retry-failed-stage actions; Shorts list |
| **Research** | topic library with scores & decisions; "Run research now" |
| **Agents (50)** | the fixed registry (filter by category) + 24 h run stats; recent `agent_runs` audit |
| **Jobs** | queue browser (filter by status); manual retry/cancel of dead or stuck jobs |
| **Analytics** | snapshots, YPP eligibility (both paths), "Sync now" |
| **Gemini Quota** | per-bucket 24 h usage bars vs internal limits; set allowance |
| **Alerts** | every failure with stage + context; ack switch; Telegram note |
| **Settings** | emergency stop / resume, publish pause, manual approval, Shorts times, research/publish times, provider chain order, budgets |

Auth: login once; token stored in `localStorage` (`psycholic_token`), 12 h
expiry, auto-logout on 401.

## 3. Common runbook tasks

### Emergency stop everything
Settings → **Emergency stop** (or `PUT /api/settings {"emergency_stop":true}`).
The orchestrator stops claiming jobs; publishing also blocked. Critical alert
`EMERGENCY_STOP` is recorded (+ Telegram). Resume with the same toggle
(`EMERGENCY_RESUME` alert).

### Pause publishing only (production continues)
Settings → **Publish paused**. `publish_next()` returns
`"skipped: publishing paused (emergency stop or policy pause)"` until cleared.

### A video failed — resume just that stage
Production → failed row → **Retry** (or `POST /api/videos/{id}/retry`).
The API maps `videos.stage` back to its job type (`script→produce_script`,
`voice/audio→produce_audio`, `scenes/assembly/subtitles/qc→produce_video`,
`thumbnail→produce_thumbnail`, `seo→produce_seo`, `gates→final_gates`,
`upload_failed→publish_long`, `shorts_gates→extract_shorts`) and resets only
that stage. Completed work (files, earlier stages) is untouched.

### A job died after 5 attempts
Jobs page → filter `dead` → read `last_error` → **Retry** (attempts reset to 0),
or fix the underlying cause first. Critical alert `JOB_DEAD` marks these.

### Release a video for publishing
If `require_manual_approval` is on, videos sit at `awaiting_approval`:
Production → **Approve** → then it publishes at the next slot (or **Publish now**).

### Set Shorts publish times
Settings → `shorts_publish_times` as comma-separated `HH:MM` (IST), e.g.
`12:30, 19:45`. **Empty means Shorts never publish** — by design the system
never assumes times. Stored in env + `settings_kv`, restored on restart.

### Manual research / production kick
Research → "Run research now" (`POST /api/topics/run-research`),
or `POST /api/control/production-start` to enqueue selection immediately.

### Change Gemini internal budget
Gemini Quota page → set allowance units (80/15/5 percents are env-driven
`BUDGET_LONGFORM/SHORTS/RESERVE`).

## 4. Monitoring

| Signal | Source |
|---|---|
| Process up? | `curl /api/health`, pid file, `scripts/watchdog.sh` |
| Job health | Jobs page counts (queued/running/dead); `overview.jobs` |
| Failures | Alerts page (levels info/warning/critical); Telegram push for critical |
| Audit trail | `data/logs/audit.log` — JSON lines, append-only |
| App errors | `data/logs/app.log` (rotating); `backend/data/logs/server.out` (uvicorn) |
| Quota | Gemini Quota page; hourly `quota_review` alerts |
| Agent behaviour | Agents page 24 h ok/failed counts; `/api/agents/runs` |
| Provider status | Providers page / `GET /api/providers` (gemini, elevenlabs, youtube, video chain, ffmpeg version) |

Alert codes you may see: `JOB_DEAD`, `UPLOAD_FAILED`, `PUBLISH_BLOCKED`,
`GATES_FAILED`, `READY_TO_PUBLISH`, `PUBLISHED`, `QUOTA_LOW`, `QUOTA_EXCEEDED`,
`ANALYTICS_FAILED`, `EMERGENCY_STOP/RESUME`, `POLICY_*`, `YPP_ELIGIBLE`.

## 5. Routine maintenance

| Cadence | Task |
|---|---|
| Weekly | review Alerts (ack resolved), check dead jobs, confirm yesterday's videos published |
| Weekly | `sqlite3 data/psycholic.db ".backup data/backups/..."` — **no automatic backup exists** |
| Weekly | rotate/clean `data/storage` for old intermediates if disk is tight (published masters can be archived) |
| Monthly | review Gemini allowance vs actual usage; adjust budgets if needed |
| Monthly | check `assets/bgm/licenses.json` remains valid for any tracks in use |
| On key expiry | YouTube refresh token: rerun `scripts/get_youtube_token.py`; ElevenLabs/Gemini: update `.env` and restart |
| After UI change | `scripts/build_frontend.sh` then restart (static files are mounted at boot) |
| After schema change | add `SCHEMA_V2` + migration step in `db.migrate()` before starting new code |

## 6. Log & data locations

```
data/logs/app.log          rotating application log (5 MB × 5)
data/logs/audit.log        append-only JSON audit events
backend/data/logs/server.out  uvicorn stdout (start.sh redirects)
backend/data/server.pid    process id
data/psycholic.db(-wal,-shm)  all state
data/storage/{longform,shorts,thumbnails,audio,scenes,broll,subtitles}
assets/{bgm,sfx}/licenses.json  license provenance (required for music use)
```

## 7. Troubleshooting matrix

| Symptom | Likely cause | Action |
|---|---|---|
| Dashboard shows "Frontend not built yet" | `frontend/dist` missing | `scripts/build_frontend.sh`, restart |
| 401 on every call | token expired (12 h) | log in again |
| Jobs stuck `queued`, nothing runs | emergency stop on / orchestrator crashed | check Settings toggle; check `server.out`; `scripts/start.sh` |
| Job `dead` with `ModuleNotFoundError: app.providers.veo` | known video-chain import defect | see `16-status-matrix.md` (documented gap) |
| Research job returns "skipped: GEMINI_API_KEY not configured" | no key | add key, restart |
| Topics never appear ≥ 70 | free-tier Gemini quota (20 req/day/model) or exhausted budget | check `/api/providers` cooldowns; enable billing or wait for reset |
| Video failed at `upload_failed` | OAuth expired/invalid | rerun `get_youtube_token.py`, retry video |
| No BGM in output | `assets/bgm` empty / no `licenses.json` | add licensed tracks + record, else dialogue-only is correct |
| Shorts never publish | no `SHORTS_PUBLISH_TIMES` | set times in Settings (intentional default) |
| "worker lost; reclaimed" in `last_error` | process died mid-job | expected self-healing; verify jobs continue |
| ffmpeg errors in alert | binary missing / corrupt render | `pkg install ffmpeg`; retry stage |
| Telegram alerts missing | token/chat id unset or network | optional — dashboard alerts still work |

## 8. Safety rules for operators

1. Never bypass gates (no direct DB edits to `status='published'`).
2. Never upload content that did not pass `publish_gate`.
3. Keep `assets/*/licenses.json` accurate — the license gate depends on it.
4. Do not run two backend processes against the same `data/` directory.
5. Treat `audit.log` as immutable evidence; do not edit it.
6. After any manual DB intervention, note it in the audit log context of the
   next operation you perform.
