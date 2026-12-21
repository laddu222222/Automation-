# 03 · Database Schema

> Source of truth: `backend/app/db.py` (`SCHEMA_V1`, `SCHEMA_VERSION = 1`).
> Engine: SQLite in WAL mode, stdlib `sqlite3`, file `data/psycholic.db`
> (`settings.db_path`). Migrations are forward-only: `db.migrate()` applies
> `SCHEMA_V1` once and records it in `schema_version`.

## 1. Connection settings

| PRAGMA | Value | Why |
|---|---|---|
| `journal_mode` | `WAL` | readers never block the writer; crash-safe |
| `synchronous` | `NORMAL` | durability/perf balance appropriate for WAL |
| `foreign_keys` | `ON` | referential integrity (schema currently uses soft references) |
| `busy_timeout` | `30000` | API thread + orchestrator thread share one file safely |

Connections are **thread-local** (`threading.local()`); `check_same_thread=False`
with an explicit `tx()` commit/rollback context manager.

## 2. Entity relationship overview

```
users ──(auth only)──► API sessions (JWT, stateless)

settings_kv ◄── flags, schedule overrides, fired-markers, app_secret, feedback_weights

jobs ──(video_id)──► videos ◄──(topic_id)── topics
                     │  ▲
        parent_video_id │  │ (shorts derive from long-form)
                     shorts (videos rows with kind='short')

videos ◄── assets (voice|bgm|sfx|scene|broll|thumbnail|font|other + license_ref)
videos ◄── policy_checks (copyright|guidelines|reused_content|metadata|
                          disclosure|length|license|publish_approval|originality)
videos ◄── agent_runs (agent_id 1..50, status ok|failed|retry)

quota_events(provider, bucket: longform|shorts|reserve)
analytics_snapshots(scope: channel|video, metrics JSON)
feedback_events(signal: ctr|retention|views|subs)  ← Learning Feedback Loop
alerts(level: info|warning|critical, acknowledged flag)
```

## 3. Tables

### 3.1 `schema_version`

| Column | Type | Notes |
|---|---|---|
| version | INTEGER PK | current = 1 |
| applied_at | TEXT | ISO timestamp |

### 3.2 `users`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | |
| username | TEXT UNIQUE NOT NULL | bootstrapped from `ADMIN_USERNAME` |
| password_hash | TEXT NOT NULL | `pbkdf2$310000$salt$hash` (see `10-security-architecture.md`) |
| role | TEXT default `operator` | `admin` for the bootstrap user |
| created_at | TEXT | ISO timestamp |

### 3.3 `settings_kv`

Key/value store for durable flags and overrides.

| Key pattern | Meaning |
|---|---|
| `emergency_stop` | `1` = orchestrator claims nothing |
| `publish_paused` | `1` = publishing engine refuses |
| `require_manual_approval` | `1` = gate returns `pending_manual_approval` until `videos.approved=1` |
| `app_secret` | persisted random JWT secret (auto-generated on first boot) |
| `gemini_allowance_units` | operator-set monthly allowance for internal budget limits |
| `shorts_publish_times_env`, `research_time_env`, `publish_time_env` | schedule overrides restored at startup |
| `fired:{name}:{day}[:slot]` | scheduler firing markers (once per day/slot) |
| `feedback_weights` | JSON weights produced by agent 49 (Learning Feedback Loop) |

### 3.4 `jobs` — the persistent queue

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| type | TEXT | handler name, e.g. `produce_script` |
| payload | TEXT (JSON) | stage arguments |
| status | TEXT | `queued\|running\|done\|dead\|cancelled` |
| priority | INTEGER | lower runs first (publish=10 … quota_review=200) |
| run_after | REAL | unix ts; supports backoff scheduling |
| attempts | INTEGER | incremented on each failure |
| max_attempts | INTEGER | default `JOB_MAX_ATTEMPTS=5` |
| dedupe_key | TEXT UNIQUE | duplicate-execution prevention |
| video_id | INTEGER | index `idx_jobs_video` |
| last_error | TEXT | truncated to 2000 chars |
| worker | TEXT | claim owner (`orchestrator-1`) |
| heartbeat | REAL | set at claim; stale >10 min ⇒ reclaimed |
| created_at / updated_at / started_at / finished_at | REAL | |

Index: `idx_jobs_status_runafter (status, run_after, priority)` — serves the claim query.

### 3.5 `topics`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| topic_uid | TEXT UNIQUE | `sha256(normalized title|angle)[:24]` — duplicate prevention |
| title, angle, niche | TEXT | |
| sources | TEXT (JSON array) | provenance records; `[]` for internal ideas |
| score_detail | TEXT (JSON) | 7 rubric factors |
| total_score | INTEGER | 0–100 |
| confidence | REAL | model-reported 0–1 |
| status | TEXT | `researched\|queued\|producing\|produced\|published\|rejected\|reserve` |
| search_demand, audience_interest | INTEGER | denormalised factor copies |
| video_length_recommendation | INTEGER | seconds |
| created_at, updated_at | REAL | |
| published_youtube_id | TEXT | set on publish |

Index: `idx_topics_status`. Selection query: `status='queued' ORDER BY total_score DESC`.

### 3.6 `videos`

One row per long-form video **and** per Short (`kind`).

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| kind | TEXT | `longform` \| `short` |
| parent_video_id | INTEGER | Shorts reference their source long-form |
| topic_id | INTEGER | links back to `topics` |
| status | TEXT | pipeline label (spec §19): `pending → researching → script_ready → producing → rendering → quality_check → ready_to_publish → publishing → published` / `failed` |
| stage | TEXT | fine-grained stage (`script, voice, scenes, assembly, subtitles, qc, thumbnail, seo, gates, ready, upload, verifying, publish_blocked, upload_failed, shorts_gates, awaiting_approval, published`) — used by `POST /api/videos/{id}/retry` to resume **only the failed stage** |
| title | TEXT | |
| script | TEXT (JSON) | segments + scenes + measured `line_durations` |
| scenes | TEXT (JSON) | scene plan |
| transcript | TEXT | Shorts window transcript |
| duration_seconds | INTEGER | measured by ffprobe |
| file_path, thumbnail_path | TEXT | absolute paths under `data/storage/` |
| metadata | TEXT (JSON) | title/description/tags/hashtags + `seo_pass` |
| qc_report | TEXT (JSON) | QC measurements, thumbnail concepts, brand check |
| approved | INTEGER | manual approval flag (agent/switch driven) |
| scheduled_at, published_at | REAL | |
| youtube_id | TEXT UNIQUE | duplicate upload prevention |
| idempotency_key | TEXT UNIQUE | `{kind}-{video_id}` passed to the upload API |
| error | TEXT | last failure summary (≤900 chars written by handlers) |
| created_at, updated_at | REAL | |

Index: `idx_videos_status (status, kind)`.

### 3.7 `assets`

Provenance ledger for every non-original input.

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| video_id | INTEGER | |
| kind | TEXT | `voice\|bgm\|sfx\|scene\|broll\|thumbnail\|font\|other` |
| path | TEXT | |
| provider | TEXT | e.g. `local-licensed`, `imagen`, `gemini`, `pil` |
| license_ref | TEXT | **required** for `bgm/sfx/font/other` — enforced by `license_gate` |
| meta | TEXT (JSON) | e.g. why agent 19 picked this BGM |
| created_at | REAL | |

Index: `idx_assets_video`.

### 3.8 `agent_runs` — audit trail of all 50 agents

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| agent_id | INTEGER NOT NULL | 1..50 fixed registry |
| job_id | INTEGER | *reserved — not written by current code* |
| video_id | INTEGER | |
| status | TEXT | `ok\|failed\|retry` |
| model | TEXT | model name or `tool-call` for tool-driven runs |
| tokens_in / tokens_out | INTEGER | *reserved — not written by current code* |
| attempts | INTEGER | |
| input_summary / output_summary / error | TEXT | truncated to 1500 chars |
| started_at / finished_at | REAL | |

Index: `idx_agent_runs_agent (agent_id, started_at)` — feeds `GET /api/agents`
(24 h counts) and `GET /api/agents/runs`.

> Honest note: `job_id`, `tokens_in`, `tokens_out` exist in the schema but no
> current code path populates them (see `16-status-matrix.md`).

### 3.9 `quota_events`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| provider | TEXT | `gemini\|elevenlabs\|runway\|kling\|youtube` |
| bucket | TEXT | `longform\|shorts\|reserve` (budget attribution) |
| stage | TEXT | e.g. `script_draft`, `scene_gen`, `voice` |
| video_id, model | | |
| units | INTEGER | tokens (or provider-reported units) |
| created_at | REAL | 24 h rolling window sums power `quota.breakdown()` |

Index: `idx_quota_bucket (provider, bucket, created_at)`.

### 3.10 `analytics_snapshots`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| captured_at | REAL | |
| scope | TEXT | `channel` \| `video` |
| youtube_video_id | TEXT nullable | |
| metrics | TEXT (JSON) | subs, views, watch hours, YPP block, per-video CTR/retention, agent findings |

UNIQUE `(scope, youtube_video_id, captured_at)`.

### 3.11 `alerts`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| level | TEXT | `info\|warning\|critical` |
| code | TEXT | e.g. `JOB_DEAD`, `UPLOAD_FAILED`, `QUOTA_EXCEEDED`, `GATES_FAILED` |
| message, context (JSON) | TEXT | |
| acknowledged | INTEGER | dashboard ack switch |
| created_at | REAL | |

Index: `idx_alerts_ack (acknowledged, created_at)`.

### 3.12 `policy_checks`

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| video_id | INTEGER NOT NULL | |
| check_name | TEXT | `copyright\|guidelines\|reused_content\|metadata\|disclosure\|length\|license\|originality\|publish_approval` |
| result | TEXT | `pass\|fail\|review` |
| details | TEXT (JSON) | evidence (e.g. unlicensed asset rows) |
| created_at | REAL | |

Index: `idx_policy_video`.

### 3.13 `feedback_events`

Durable history for the Learning Feedback Loop (agent 49):

| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| youtube_video_id | TEXT | |
| topic_id | INTEGER nullable | |
| signal | TEXT | `ctr\|retention\|views\|subs` |
| value | REAL | |
| note | TEXT | |
| created_at | REAL | |

## 4. Query patterns worth knowing

```sql
-- next job to run (claim)
SELECT * FROM jobs WHERE status='queued' AND run_after <= ?
ORDER BY priority ASC, created_at ASC LIMIT 1;

-- topic selection (select_and_start)
SELECT * FROM topics WHERE status='queued'
ORDER BY total_score DESC, created_at ASC LIMIT 1;

-- publish queue: long-form ignores schedule, Shorts require one
SELECT * FROM videos WHERE kind='longform' AND status='ready_to_publish'
  AND (scheduled_at IS NULL OR scheduled_at <= ?)
ORDER BY created_at ASC LIMIT 1;

-- 24h Gemini usage by bucket (quota breakdown)
SELECT bucket, SUM(units) FROM quota_events
WHERE provider='gemini' AND created_at > ? GROUP BY bucket;
```

## 5. Backup

No automated backup job exists yet (see `16-status-matrix.md`). Because SQLite
runs in WAL, a safe backup is:

```bash
sqlite3 data/psycholic.db ".backup data/psycholic-backup-$(date +%F).db"
```

while the service is running (or copy `psycholic.db` + `-wal` + `-shm` while stopped).
