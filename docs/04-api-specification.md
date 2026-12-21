# 04 · API Specification

> Base URL: `http://127.0.0.1:8765` · Router: `backend/app/api/routes.py`
> All endpoints are prefixed `/api`. OpenAPI schema served by FastAPI at
> `/docs` and `/openapi.json` (dashboard SPA catch-all does not shadow `api/`).

## 1. Authentication

- `POST /api/auth/login` → `{ token, role, username }` (HS2DF JWT, 12 h expiry).
- Every other endpoint (except `/api/health`, `/api/auth/login`) requires
  `Authorization: Bearer <token>`; missing/invalid/expired → `401`.
- Errors use FastAPI's standard shape: `{"detail": "..."}`.

| Endpoint | Auth |
|---|---|
| `GET /api/health` | none |
| `POST /api/auth/login` | none |
| everything else | JWT required |

## 2. Endpoints

### 2.1 Health & auth

| Method | Path | Description | Response |
|---|---|---|---|
| GET | `/api/health` | Liveness probe | `{ok, service:"psycholic", agents:50, db}` |
| POST | `/api/auth/login` | Body `{username, password}` | `{token, role, username}` · 401 on bad credentials (audited) |
| GET | `/api/auth/me` | Current claims | `{sub, role, iat, exp}` |

### 2.2 Status

| Method | Path | Description |
|---|---|---|
| GET | `/api/status/overview` | Dashboard home: `videos_by_status`, `topics_by_status`, `jobs` counts, `open_alerts`, `emergency_stop`, `publish_paused`, `require_manual_approval`, `today` counts vs targets, `quota` breakdown, `latest_analytics`, `schedules`, registered `handlers` |

### 2.3 Jobs (task queue)

| Method | Path | Description |
|---|---|---|
| GET | `/api/jobs?status=&limit=` | List jobs (limit ≤ 500), payload parsed |
| POST | `/api/jobs/{id}/retry` | Re-queue a `dead`/`cancelled` job (attempts reset) · 400 if not retryable |
| POST | `/api/jobs/{id}/cancel` | Cancel `queued`/`running` job · 400 if not cancellable |

### 2.4 Videos

| Method | Path | Description |
|---|---|---|
| GET | `/api/videos?kind=&status=&limit=` | List (columns subset), newest first |
| GET | `/api/videos/{id}` | Full row + parsed `script`/`metadata`/`qc_report` + `checks` (policy), `assets`, derived `shorts` |
| POST | `/api/videos/{id}/approve` | Sets `approved=1` (manual approval gate) |
| POST | `/api/videos/{id}/publish-now` | Requires `status=ready_to_publish`; sets `scheduled_at=now` and enqueues `publish_long`/`publish_shorts` (priority 10, dedupe `manual-publish-{id}`) |
| POST | `/api/videos/{id}/retry` | Only for `status=failed`: maps the failed `stage` back to its job type (`script→produce_script`, `voice/audio→produce_audio`, `scenes/assembly/subtitles/qc→produce_video`, `thumbnail→produce_thumbnail`, `seo→produce_seo`, `gates/publish_blocked→final_gates`, `upload_failed→publish_long`, `shorts_gates→extract_shorts`, fallback `final_gates`), resets status to `pending`, enqueues that stage only — **completed work is not redone** |

### 2.5 Topics & research

| Method | Path | Description |
|---|---|---|
| GET | `/api/topics?status=&limit=` | Topics (score detail + sources parsed), `status` filter sorts by score |
| POST | `/api/topics/run-research` | Enqueue `research_cycle` (priority 90) → `{ok, job_id}` |

### 2.6 Agents

| Method | Path | Description |
|---|---|---|
| GET | `/api/agents` | `{count: 50, agents: [...]}` — registry + 24 h run stats (`runs_24h`, `ok_24h`, `failed_24h`, `last_run`) |
| GET | `/api/agents/runs?limit=` | Recent `agent_runs` rows with `agent_name` attached |

### 2.7 Analytics

| Method | Path | Description |
|---|---|---|
| GET | `/api/analytics?limit=` | Recent snapshots + `ypp_thresholds` (1000 subs / 4000 watch h / 10 M Shorts views/90 d) |
| POST | `/api/analytics/sync` | Enqueue `analytics_sync` → `{ok, job_id}` |

### 2.8 Quota

| Method | Path | Description |
|---|---|---|
| GET | `/api/quota` | `quota.breakdown()`: 24 h totals, allowance, per-bucket `units / share_percent / budget_percent / limit_units / exceeded / low` |
| POST | `/api/quota/allowance` | Body `{units}` — set internal monthly allowance; returns new breakdown (audited) |

### 2.9 Alerts

| Method | Path | Description |
|---|---|---|
| GET | `/api/alerts?open_only=&limit=` | Alert list (context parsed) |
| POST | `/api/alerts/{id}/ack` | Acknowledge → `{ok}` |

### 2.10 Settings

| Method | Path | Description |
|---|---|---|
| GET | `/api/settings` | KV map (excludes `fired:*` and `app_secret`) + `shorts_publish_times`, `research_time`, `publish_time`, `video_provider_order`, budget percents |
| PUT | `/api/settings` | Partial update: `emergency_stop`, `publish_paused`, `require_manual_approval`, `shorts_publish_times` (validated `HH:MM`), `research_time`, `publish_time`. Emits audit events + alerts on emergency stop/resume |

### 2.11 Manual control

| Method | Path | Description |
|---|---|---|
| POST | `/api/control/production-start` | Enqueue `select_and_start` (priority 85) |
| POST | `/api/control/emergency` | Alias of `PUT /api/settings` (emergency stop/resume etc.) |
| GET | `/api/providers` | Live health: `gemini`, `elevenlabs`, `youtube` probes, `video_chain` availability per configured provider, `ffmpeg` version string |

## 3. Common response conventions

- Timestamps: unix floats (`created_at`, `scheduled_at` …) in rows; ISO strings in `settings_kv`.
- JSON columns (`script`, `metadata`, `qc_report`, `score_detail`, `sources`, `context`, `details`) are parsed by the endpoint before returning.
- Pagination: `limit` query parameter, server-side capped (500 rows max).
- Mutations that matter write an audit record to `logs/audit.log` (`audit("event", **ctx)`).

## 4. Error catalogue

| Status | Where | Meaning |
|---|---|---|
| 401 | any protected route | missing/invalid/expired token, or failed login |
| 400 | job retry/cancel | job not in a state that allows the action |
| 400 | `publish-now` | video not `ready_to_publish` |
| 400 | `videos/{id}/retry` | video not `failed` |
| 404 | video detail/approve/publish/retry | unknown video id |
| 422 | malformed body | pydantic validation (FastAPI default) |

Job-level failures are **not** API errors: they are recorded on `jobs.last_error`,
`alerts`, and `audit.log`, and surface through `GET /api/jobs` and the Alerts page.

## 5. Example session

```bash
# login
TOKEN=$(curl -s -X POST http://127.0.0.1:8765/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"..."}' | python -c 'import sys,json;print(json.load(sys.stdin)["token"])')

# overview
curl -s http://127.0.0.1:8765/api/status/overview -H "Authorization: Bearer $TOKEN"

# manual research run
curl -s -X POST http://127.0.0.1:8765/api/topics/run-research -H "Authorization: Bearer $TOKEN"

# emergency stop
curl -s -X PUT http://127.0.0.1:8765/api/settings -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"emergency_stop":true}'
```
