# 09 · Quota Management (Gemini)

> Source of truth: `backend/app/quota.py` + `quota_events` table.
> Spec: master prompt §16. Design principle: **internal budget targets tracked
> from provider-reported usage — not official Gemini-enforced limits.**

## 1. Budget targets

| Bucket | Default share | Env var | Purpose |
|---|---|---|---|
| `longform` | **80 %** | `BUDGET_LONGFORM=80` | daily long-form production (research, script, voice prompts, video prompts, SEO, QC) |
| `shorts` | **15 %** | `BUDGET_SHORTS=15` | Shorts moment selection + Shorts metadata |
| `reserve` | **5 %** | `BUDGET_RESERVE=5` | emergency reserve — consuming it at all is flagged |

These are percentages of an **operator-configured allowance**
(`settings_kv.gemini_allowance_units`, set via `POST /api/quota/allowance`).
Without an allowance the system still tracks absolute usage and per-bucket
share percent, but has no hard limit to enforce.

## 2. How usage is recorded

Every Gemini call goes through `providers/gemini.py`, which reads
`usageMetadata.totalTokenCount` from the response and calls:

```python
quota.record_usage("gemini", bucket, stage, units, model=model, video_id=video_id)
```

- `bucket` is passed by the caller (`longform` / `shorts` / `reserve`).
- `stage` identifies the pipeline step (`script_draft`, `research_ideas`,
  `scene_gen`, `seo_titles`, `thumbnail_image`, …) — enabling per-stage analysis.
- `key_id` is a short SHA-256 fingerprint of the Gemini key used. Secrets are
  never stored, but per-key daily caps can be enforced independently.
- Video-generation (Veo) calls record 1 unit; image calls record their token count.
- Window: **rolling 24 h** (`WINDOW_SECONDS = 86400`).

ElevenLabs / YouTube / Runway / Kling usage can be recorded through the same
function (`provider` column) but no budget buckets are defined for them yet.

## 3. Reading the numbers

`quota.breakdown()` → shape served by `GET /api/quota` and embedded in
`GET /api/status/overview`:

```json
{
  "window_seconds": 86400,
  "gemini_units_total": 123456,
  "allowance_units": 5000000,
  "budgets_percent": {"longform": 80, "shorts": 15, "reserve": 5},
  "buckets": {
    "longform": {"units": 90000, "share_percent": 72.9, "budget_percent": 80,
                 "limit_units": 4000000, "exceeded": false, "low": false},
    "shorts":   {"units": 25000, "share_percent": 20.3, "budget_percent": 15,
                 "limit_units": 750000, "exceeded": false, "low": false},
    "reserve":  {"units": 0, "share_percent": 0.0, "budget_percent": 5,
                 "limit_units": 250000, "exceeded": false, "low": false}
  }
}
```

- `limit_units = allowance × budget_percent / 100` (0/null when no allowance set).
- `exceeded = units ≥ limit_units`
- `low = units ≥ 90 % of limit_units` (early warning)

## 4. Protection mechanisms

| Mechanism | Where | Behaviour |
|---|---|---|
| Pre-flight budget check | `select_and_start`, `research_cycle`, `script.generate_script` | `quota_sufficient("longform")` false → stage returns `{"skipped": ...}` — production pauses safely instead of failing |
| Hourly review | `quota_review` job (priority 200) | alerts `QUOTA_EXCEEDED` / `QUOTA_LOW` per bucket; logs a warning if the **reserve** bucket is touched at all |
| Rolling window | `usage_since()` | 24 h window prevents yesterday's usage from blocking today |
| Dashboard visibility | Overview + Gemini Quota pages | live bars per bucket with exceeded/low colouring |
| Allowance control | `POST /api/quota/allowance` | operator sets/updates the internal allowance (audited) |

## 5. What is *not* claimed

- These budgets are **internal accounting**, not Gemini's official per-model rate
  limits. Hitting an internal limit pauses *our* production for that bucket; it
  does not change Google-side quota.
- No quota numbers are fabricated: totals come exclusively from provider-reported
  `usageMetadata` (or are 0 until the first keyed call).
- ElevenLabs character quotas and YouTube API daily quotas are **not** yet
  tracked in `quota_events` (documented as pending in `16-status-matrix.md`).

## 6. Quota-conscious design choices (spec §16.7)

1. **Persistent prompt reuse** — the `CHANNEL_IDENTITY` block is injected once
   per agent system prompt instead of repeating brand spec in every user message.
2. **Batched research pass** — idea generation + validation happen in one cycle
   rather than per-topic re-research.
3. **Cached artifacts** — synthesized voice lines and generated scene clips are
   reused when files already exist (no re-synthesis on stage retry).
4. **Stage-level retry** — a failed upload or QC retry does not re-run earlier
   stages (each stage enqueues only the next; `videos.stage` supports partial
   re-queue via `POST /api/videos/{id}/retry`).
5. **JSON mode + compact context** — `expect_json` calls use
   `responseMimeType: application/json`; agent context is truncated (12 000 chars)
   before sending.

## 4. Free-tier daily request cap (external provider limit)

The Gemini free tier allows ~20 requests/day/model (limits vary per model).
The client enforces this locally so a quota spike on one model does not fail
the whole run:

- `GEMINI_DAILY_REQUESTS_PER_MODEL=20` (`0` disables the cap; set this for a
  paid plan).
- `GEMINI_CRITICAL_RESERVE=5` — `run_agent(..., optional=True)` keeps this many
  daily requests per model free for critical stages.
- Model rotation: `generate_text` tries the next model in the list when a model
  hits its cap; PRO agents additionally fall back to the fast models when the
  premium list is exhausted.
- **Key rotation:** `GEMINI_API_KEY`, `GEMINI_API_KEY_2`, `GEMINI_API_KEY_3`
  (or a comma-separated `GEMINI_API_KEYS=...`) are rotated automatically. The
  client tries the best model on every key before dropping to a weaker model.
  A key that returns `401/403` is disabled for one hour; its quota is tracked
  separately and never mixed with another key's usage.
- When every key/model combination is at its cap, `QuotaExhausted` is raised
  with the next Pacific-midnight reset time; the queue defers the job to that
  time (`JobQueue.defer`) instead of failing it.
- Image generation uses Pollinations.ai first (free, no paid key) and only then
  Gemini Imagen/Nano Banana + the deterministic PIL fallback.
- Short per-minute 429s are not treated as daily exhaustion: those expire
  within minutes and the job retries via the normal backoff.
- Exposed via `GET /api/providers` → `gemini_budget` (used/cap/effective_cap/
  remaining per model, plus the PT-midnight `reset_at` / `reset_in_seconds`).

