# 11 · Error Recovery Strategy

> Source of truth: `backend/app/queue.py`, `backend/app/orchestrator.py`,
> `backend/app/scheduler.py`, `backend/app/alerts.py`.
> Spec §23: *"Do not lose production state after failures."*

## 1. Layered defence

```
Layer 1  Provider retry        httpx call fails → ProviderError(retryable) →
                               in-call backoff (gemini: 2^attempt × 2 s, ≤3)
Layer 2  Agent retry           run_agent(): per-agent attempts (1–4) with
                               2^attempt s sleep; each attempt logged to agent_runs
Layer 3  Job retry             queue: exponential backoff + jitter, ≤5 attempts
                               then status='dead' + critical alert
Layer 4  Stage resume          failed stage re-queued alone (API or next kick);
                               completed stages are never redone (dedupe keys)
Layer 5  Crash recovery        SQLite WAL + heartbeat reclaim + durable scheduler
                               markers → nothing lost across process restarts
Layer 6  Operator controls     dead-job requeue, video stage retry, emergency
                               stop/resume, manual approval — all via dashboard
```

## 2. Job queue semantics (`queue.py`)

### States

```
queued ──claim──► running ──complete──► done
   ▲                 │
   │                 ├─fail(retryable, attempts<max)──► queued (run_after = now + backoff)
   │                 └─fail(final)───────────────────► dead
   ├────────────── dead ──manual retry(/requeue)──────┤
   └────────────── cancelled ◄──cancel────────────────┘
```

### Backoff

```
delay = min(RETRY_BASE_SECONDS × 2^attempts, RETRY_MAX_SECONDS) + jitter(0..25%)
defaults: base 30 s → 60 → 120 → 240 → 480 … capped at 1800 s (30 min)
JOB_MAX_ATTEMPTS = 5
```

- `last_error` stores `ExceptionType: message` (2000 chars) for the dashboard.
- Non-retryable failures (unknown handler, `ProviderError(retryable=False)`)
  go straight to `dead`.
- Reaching `dead` raises a **critical alert** `JOB_DEAD` (dashboard + Telegram).

### Duplicate-execution prevention

- `dedupe_key` is `UNIQUE` in the schema; `enqueue()` swallows the
  `IntegrityError` and returns `None` (logged as "job deduped").
- Production chain keys: `select-topic`, `script-{id}`, `audio-{id}`,
  `video-{id}`, `thumb-{id}`, `seo-{id}`, `gates-{id}`, `shorts-{id}`,
  `manual-publish-{id}`, plus day-scoped keys for scheduled jobs
  (`research_cycle-2026-12-11`, `publish_shorts-{day}-{slot}`, `quota_review-{hour}`).

### Crash-safe claim + heartbeat reclaim

- `claim()` runs in one transaction: reclaims stale jobs, selects the next
  runnable row (`status='queued' AND run_after<=now ORDER BY priority, created_at`),
  flips it to `running` with `worker='orchestrator-1'` and a heartbeat timestamp.
- On every subsequent `claim()` (i.e. the next job), rows with
  `status='running' AND heartbeat < now-600 s` are reset to `queued` with
  `last_error='worker lost; reclaimed'` — a crashed worker's in-flight job
  resumes automatically. (Heartbeat is set at claim; it is not refreshed
  mid-job — safe with the current single-worker loop, noted in `16-status-matrix.md`.)

## 3. Orchestrator loop resilience

```python
while True:
    try: worked = await run_once(); sleep(2 s if idle)
    except CancelledError: raise
    except Exception: log.exception(); sleep(6 s)   # loop never dies
```

- Handler exceptions are caught per job: logged, audited, `JobQueue.fail()`,
  and if final → `JOB_DEAD` alert. The loop continues with the next job.
- Emergency stop is checked **before claiming** — a stopped system idles
  cleanly and resumes where it left off when lifted.

## 4. Stage-level recovery (no full restarts)

| Failure | Recovery path |
|---|---|
| Script/audio/video/thumbnail/SEO stage fails | job retries (backoff); on `dead` the operator requeues from Jobs page or runs `POST /api/videos/{id}/retry`, which maps `videos.stage` → the exact job type and resets **only** that stage (`status='pending'`) |
| Final QC fail | `status=failed, stage=qc` with measured issues in `error` → fix or retry via API |
| Gates fail | `status=failed, stage=gates` + `GATES_FAILED` alert; issues listed in alert context |
| Upload fail | `status=failed, stage=upload_failed` + `UPLOAD_FAILED` critical alert; queue retries the **publish job only** (files untouched) |
| Upload verification fail | `stage=verifying`, job retried later; idempotency key prevents double upload |
| Shorts gate fail | per-short `status=failed, stage=shorts_gates`; long-form unaffected |
| Voice line synthesis fail | file cache: existing `line_*.mp3` (>1 KB) reused — retry re-synthesizes only missing lines |
| Scene generation partial fail | nearest generated scene reused for failed ids (logged); total fail → job error listing first 3 causes |
| Analytics/Telegram/best-effort steps | wrapped in try/except — logged, never break the primary job (analytics failure still re-raises to alert, but the day's publishing continues) |

## 5. Scheduler durability

- Firing markers (`fired:{name}:{day}[:slot]`) live in `settings_kv` and are
  written **atomically with the enqueue** (dedupe key blocks double-enqueue).
- Restart **before** trigger time → fires later that day as normal.
- Restart **after** trigger time → marker already set; the job itself is durable
  in `jobs`, so nothing fires twice and nothing is lost.
- Scheduler exceptions are caught per tick (`scheduler tick error`) — the task
  never dies.

## 6. Persistence guarantees

| State | Where it survives |
|---|---|
| Jobs (queued/running/dead) | `jobs` table (WAL) |
| Pipeline position | `videos.status` + `videos.stage` + which dedupe keys already exist |
| Topic progress | `topics.status` (`queued → producing → published`) |
| Agent audit | `agent_runs` rows per attempt (`ok/retry/failed`) |
| Quota accounting | `quota_events` |
| Alerts | `alerts` table (acknowledgement separate) |
| Schedule progress | `settings_kv` firing markers |
| Files (audio/scenes/master/shorts) | `data/storage/...` — never deleted by retries |

## 7. Manual recovery tools

| Tool | Effect |
|---|---|
| `POST /api/jobs/{id}/retry` | dead/cancelled → queued, attempts=0 |
| `POST /api/jobs/{id}/cancel` | queued/running → cancelled |
| `JobQueue.requeue_stale_dead(types)` | bulk requeue dead jobs of selected types (code-level helper) |
| `POST /api/videos/{id}/retry` | resume failed video at its failed stage |
| `POST /api/videos/{id}/publish-now` | schedule an immediate publish attempt |
| `PUT /api/settings {emergency_stop}` | halt everything (orchestrator idles) |
| `PUT /api/settings {publish_paused}` | halt publishing only |
| `scripts/watchdog.sh` | restarts the backend process if it died (default every 120 s) |
| `scripts/stop.sh` / `start.sh` | graceful stop (SIGTERM → lifespan shutdown) / start with pid file |

## 8. What is NOT covered (honest)

- **No automated DB backup** — operator must copy `data/psycholic.db` (+ WAL) manually.
- **No multi-worker scaling** — single `orchestrator-1` worker; running two
  processes would need heartbeat refresh mid-job (see §2) before it is safe.
- **Dead jobs are not auto-requeued** — by design (operator decides), but means a
  permanently failing stage needs human action.
- Provider-side data loss (e.g. YouTube processing errors) is surfaced via
  `verify_upload` retries only — no custom re-encode pipeline.
