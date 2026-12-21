# 15 · Testing

> Suite: `backend/tests/` · Runner: **pytest** · Verified status at time of
> writing: **68 passed** (`python -m pytest -q` from `backend/`, ~2 min).
> No network, no API keys, no real accounts required — external providers are
> stubbed; **all media work is real ffmpeg**.

## 1. Test inventory

| File | Tests | Covers |
|---|---|---|
| `test_agents.py` | 9 | exactly 50 agents; ids 1–50 unique; unique names; category counts (5/5/5/5/8/4/5/5/7/1); required fields; dependency references exist; orchestrator is last & depends on none; registry returns 50; no silent new agents |
| `test_api.py` | 11 | health (no auth); login rejects bad password; protected routes require token; login lockout after 5 failures; overview with token; `/api/agents` returns exactly 50; emergency stop toggle; Shorts-times validation; providers endpoint (ffmpeg + chain); quota & alerts endpoints; settings never expose `app_secret` |
| `test_ffmpeg.py` | 6 | `animate_still` produces a real mp4; extract + vertical (9:16) + probe; SRT generation and burn; `assemble_segments` matches audio length; `concat_clips`; ffmpeg errors recorded, not silent |
| `test_gemini_fallback.py` | 6 | model fallback on daily quota/404; persisted cooldown skips a model without network; retired model gets 24 h cooldown; auth errors fail fast; all-models-exhausted reports cooldown; agent_runs records job_id + tokens |
| `test_pipeline_integration.py` | 2 | **end-to-end**: topic → script → voice → video → thumbnail → SEO → gates → Shorts extraction with real ffmpeg rendering; pipeline restart resumes without duplicating work |
| `test_policy.py` | 7 | license gate pass/fail; originality gate accepts generated + rejects imported footage; emergency stop blocks publishing; policy pause blocks publishing; emergency check reports stop state |
| `test_queue.py` | 9 | enqueue→claim→complete roundtrip; dedupe prevents duplicate execution; failed job retries then dies; non-retryable → dead immediately; cancel & stats; stale running job reclaimed; orchestrator handler registration & dispatch; unknown handler recorded as dead; job deferred on quota exhaustion |
| `test_quota_budget.py` | 4 | daily request cap rotation, all-models-exhausted raising QuotaExhausted, optional reserve protecting critical calls, budget status with PT-midnight reset |
| `test_research_script.py` | 10 | rubric sums to 100; clamp caps at rubric max; exact totals; decision thresholds (80/70/69); topic_uid stable & case-insensitive; duplicate titles collapse; segment cleaning; word-count duration estimate; scene-plan parsing fallback + real output |
| `test_scheduler.py` | 4 | `parse_hhmm`; due-logic with marker; not due before trigger; `ist_now` uses configured tz |
| `test_security.py` | 6 | password hash roundtrip; hashes are salted (unique per user); malformed hash rejected; JWT roundtrip; JWT tamper rejected; admin bootstrapped exactly once |
| `test_shorts.py` | 6 | timeline accumulation; default durations without measurements; moment parsing clamps to max length; extends short moments; rejects out-of-range; handles list/junk input |
| **Total** | **80** | |

## 2. How the test environment is isolated

`tests/conftest.py` runs **before any app import**:

```python
DATA_DIR           = $TMPDIR/psycholic_test      # fresh DB, never touches real data
APP_SECRET         = test-secret-...
ADMIN_USERNAME     = tester
ADMIN_PASSWORD     = tester-pass-123
GEMINI_API_KEY     = ""                          # providers stay unconfigured
ELEVENLABS_API_KEY = ""
SHORTS_PUBLISH_TIMES = ""                        # scheduled publishing stays out
MIN_LONGFORM_SECONDS = 6                         # e2e renders in seconds, not minutes
TARGET_LONGFORM_SECONDS = 20
→ db.migrate(); security.ensure_admin_user()
```

The suite therefore never calls a real provider and never publishes anything.

## 3. The end-to-end test (the important one)

`test_pipeline_integration.py` stubs only the AI boundary:

```python
monkeypatch.setattr(gemini,     "generate_image", fake_image)   # PIL-drawn still
monkeypatch.setattr(elevenlabs, "synthesize",     fake_synth)   # real ffmpeg tone
monkeypatch.setattr(video_base, "generate_clip",  fake_clip)    # real 1 s mp4
```

Everything else runs exactly as production does:

1. topic row created → `h_script` (agents stubbed through Gemini JSON fakes)
2. `h_audio` — real per-line audio files, real concat, real durations
3. `h_video` — real scene clips, real color-grade, real assembly,
   real subtitle burn, real ffprobe QC (duration ≥ 6 s, A+V streams present)
4. `h_thumb`, `h_seo`, `h_gates` → `ready_to_publish`
5. `h_shorts` — real extraction, real 9:16 conversion, real captions

The second test proves **restart safety**: re-running the chain does not
duplicate videos/shorts (dedupe keys + status guards).

## 4. Running tests

```bash
cd backend
python -m pytest -q                 # everything (~2 min; ffmpeg heavy)
python -m pytest -q tests/test_queue.py          # one file
python -m pytest -q -k dedupe                    # one test
python -m pytest --collect-only -q               # list all 68
```

Warnings currently emitted (Python 3.14 deprecations in starlette/fastapi/
queue internals) are non-fatal and tracked in `16-status-matrix.md`.

## 5. What the suite does NOT cover (honest)

| Area | Status |
|---|---|
| Real Gemini / ElevenLabs / YouTube / Runway / Kling calls | **not tested** — no keys; integrations are code-complete but unverified against live APIs |
| `research_cycle` eligible/reserve topic INSERT | **not covered** — the defect (13 placeholders vs 12 columns) passes all tests because no test executes that INSERT path |
| `video_base.generate_clip` provider-chain imports | **not covered** — the integration test monkeypatches `generate_clip`, hiding the `app.providers.{name}` vs `video_{name}` import defect |
| Load / stress testing | not performed (single-operator, single-worker system) |
| Browser UI tests | none — frontend is exercised manually |
| Telegram delivery | code path exists; untested (optional, fails soft) |
| Multi-process / concurrent workers | by design single worker; not tested for concurrency |

## 6. Adding tests (conventions)

- Put new tests in the matching `test_<area>.py`; keep them provider-free.
- Use the conftest environment (temp `DATA_DIR`); never write to real `data/`.
- Media assertions should use `ffprobe` (real files), not mocked bytes.
- Registry tests must keep passing when features are added: **new capabilities
  belong to existing agents**, so `test_exactly_50_agents` stays green.
