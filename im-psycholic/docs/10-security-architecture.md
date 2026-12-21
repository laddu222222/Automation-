# 10 · Security Architecture

> Source of truth: `backend/app/security.py`, `backend/app/main.py`,
> `backend/app/api/routes.py`, `backend/app/config.py`.
> Design rule: **stdlib crypto only** — no external auth libraries to build on Android.

## 1. Authentication

### Passwords — PBKDF2-HMAC-SHA256

```
stored format:  pbkdf2$<iterations>$<base64 salt>$<base64 derived key>
iterations:     310 000  (PBKDF2_ITERATIONS)
salt:           16 random bytes per user (secrets.token_bytes)
verification:   hmac.compare_digest (constant time)
```

- The admin user is bootstrapped once on first boot from `ADMIN_USERNAME` /
  `ADMIN_PASSWORD` (`ensure_admin_user()` — only if the username does not exist).
- Malformed stored hashes are rejected (`verify_password` returns False).

### Sessions — minimal HS256 JWT

- Implemented directly with `hmac` + `hashlib.sha256` (no PyJWT).
- Claims: `sub` (username), `role`, `iat`, `exp` (default `JWT_EXPIRE_HOURS=12`).
- Signed with `APP_SECRET`. **If the operator leaves the default secret, the app
  generates a random 48-byte URL-safe secret on first boot and persists it in
  `settings_kv.app_secret`** (`bootstrap_app_secret()`), so tokens stay signed
  across restarts without a hardcoded secret in the repo.
- `decode_token()` re-computes the signature with `hmac.compare_digest` and
  rejects expired tokens; tampered tokens fail closed (tested in
  `test_security.py::test_jwt_tamper_rejected`).

### Request flow

```
POST /api/auth/login ──► authenticate() ──► PBKDF2 verify ──► JWT issued
                                                                   │
GET /api/*  ──► HTTPBearer ──► decode_token ──► 401 if missing/invalid/expired
                              └─ claims injected as `user` (audited on mutations)
```

Login failures are audited (`login_failed` with username) — see `audit.log`.

## 2. Authorization

- Single-role model today: bootstrap user has `role=admin`; JWT carries the role.
  All protected endpoints require a valid token; there is no finer-grained RBAC
  (documented as future work in `16-status-matrix.md`).
- Sensitive reads are excluded from the API: `GET /api/settings` strips
  `app_secret` and `fired:*` keys (tested: `test_settings_get_has_no_secret`).

## 3. Secrets management

| Rule | Implementation |
|---|---|
| No credentials in code | all secrets via env / `backend/.env` (`config._env()`); `.env.example` ships empty placeholders |
| `.env` never committed | git-ignored by convention; template documents "NEVER commit .env" |
| Default admin password | no default: `ADMIN_PASSWORD` recommended; if unset a random one-time password is generated and logged |
| Runtime secret hygiene | JWT secret auto-generated and persisted if left at default |

Config keys involved: `APP_SECRET`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`,
`GEMINI_API_KEY`, `ELEVENLABS_API_KEY`, `RUNWAY_API_KEY`, `KLING_ACCESS_KEY`/
`KLING_SECRET_KEY`, `YOUTUBE_CLIENT_ID`/`SECRET`/`REFRESH_TOKEN`/`API_KEY`,
`TELEGRAM_BOT_TOKEN`/`CHAT_ID`.

## 4. Network exposure

```python
uvicorn.run(app, host="127.0.0.1", port=8765)   # loopback only
CORSMiddleware: allow_origins=[loopback] + regex    # token-protected; no wildcard
```

- The server binds **loopback only** — not reachable from the LAN unless the
  operator deliberately proxies it.
- CORS is wide open (`*`): acceptable because every non-health route requires a
  bearer token, but noted in `16-status-matrix.md` as a hardening item.
- `/api/health` intentionally unauthenticated (liveness only: service name,
  agent count, DB path — no secrets).

## 5. Audit trail

`logging_setup.audit(event, **ctx)` appends JSON lines to `data/logs/audit.log`:

```
backend_start · job_start · job_done · job_fail · login_success · login_failed
video_approved · publish_now · video_retry · job_manual_retry · job_cancel
emergency_stop / emergency_resume · publish_paused_toggle · manual_approval_toggle
shorts_times_set · quota_allowance_set · research_manual · production_started
published · upload_deduped · upload_complete · schedule_fire · research_cycle
shorts_extracted · analytics_sync · publish_approved · publish_paused_policy
```

Rotating app log: `data/logs/app.log` (5 MB × 5 backups).

## 6. Content & platform safety

- **Nothing publishes without gates** — `publish_gate` runs before upload *and*
  before `final_gates` marks a video ready (see `12-copyright-policy.md`).
- **Emergency stop** (`settings_kv.emergency_stop=1`) halts the orchestrator
  before claiming any job; **publish pause** blocks only publishing.
- **No irreversible account actions**: `on_policy_threat` pauses publishing and
  alerts a human — it never disputes, deletes, or modifies channel state
  automatically (spec §14/§23).
- **AI disclosure** on every upload: `status.containsSyntheticMedia = true`
  (`self_disclosed_ai=True`) plus an AI-disclosure line in descriptions.
- **No fake engagement**: analytics uses real API numbers only; comments/community
  agents (47/48) are explicitly "no engagement manipulation".

## 7. Input handling

- Request bodies validated by pydantic models (`LoginIn`, `SettingsIn`,
  `AllowanceIn`); `shorts_publish_times` entries are parsed as `HH:MM` with range
  checks before use.
- Schedule values are validated by the scheduler's parser (falls back to 03:00
  on malformed input rather than crashing).
- SQL is parameterized everywhere (no string-built user input in queries).
- ffmpeg arguments are built from internal paths only (`shlex`-joined); media
  inputs never come from API users.

## 8. Known limitations (honest list)

| Item | Status |
|---|---|
| CORS restricted to loopback origins | implemented; token auth remains mandatory |
| Random admin password when `ADMIN_PASSWORD` unset | implemented; read the one-time password from the log |
| No login rate limiting / lockout | not implemented (loopback-only mitigates; still a gap) |
| Single admin role, no RBAC | by design for a single-operator system |
| No HTTPS | loopback-only deployment; add a TLS proxy if exposing beyond device |
| `.env` file permissions | relies on filesystem; no explicit chmod enforcement |
