# 12 · Copyright & Content Policy

> Source of truth: `backend/app/engines/policy.py` + `assets.license_ref` +
> `policy_checks` table. Spec §14.
> Golden rules: **nothing unlicensed ships, nothing unoriginal ships, nothing
> policy-risky ships, no automatic disputes or deletions.**

## 1. The gate stack

```
                    ┌──────────────────────────────────────────────┐
 produce_video ───► │ final_gates (job)                            │
                    │  1. deterministic completeness (file, thumb, │
                    │     metadata, duration, QC pass)             │
                    │  2. license_gate      (assets provenance)    │
                    │  3. originality_gate  (generated only)       │
                    │  4. agent 41 policy_review (4 verdicts)      │
                    │  5. record policy_checks (always)            │
                    │  6. manual-approval switch (optional)        │
                    └──────────────┬───────────────────────────────┘
                                   │ approved
                                   ▼
                        status=ready_to_publish ──► extract_shorts
                                   │
 publish_long (03:00) ──► FRESH publish_gate again right before upload
                                   │
                                   ▼
                        YouTube resumable upload (AI disclosed)
```

A video can therefore be blocked **twice** with fresh information: once when it
becomes ready, once immediately before upload.

## 2. Deterministic gates (no model involved)

| Check | Rule | Fails when |
|---|---|---|
| File presence | `videos.file_path` exists on disk | file deleted/missing |
| Thumbnail presence | `videos.thumbnail_path` exists | missing |
| Metadata completeness | title **and** description non-empty | incomplete SEO output |
| Duration — long-form | `duration_seconds ≥ MIN_LONGFORM_SECONDS` (480 s) | too short |
| Duration — Shorts | `15 ≤ duration ≤ 60` s | outside window |
| QC report | `qc_report.pass` must not be `false` | QC failed |
| **License gate** | every `assets` row with `kind ∈ (bgm, sfx, font, other)` must have non-empty `license_ref` | any unlicensed asset |
| **Originality gate** | every `assets` row with `kind ∈ (scene, broll)` must have `provider ∈ (veo, runway, kling, local, imagen, gemini, pil)` | any imported footage |

Each gate writes a `policy_checks` row (`pass`/`fail` + evidence JSON) — the
audit trail shown on the video detail page.

## 3. Agent 41 — Copyright & Policy Checker (model verdict)

Prompt covers: copyright risk from assets, **reused/repetitious content**
(all scenes are original generated 3D stickman — stated as fact to the model,
not assumed), Community Guidelines, advertiser suitability, misleading metadata,
required AI/synthetic-content disclosure, spam/fake-engagement risk.

Returns strict JSON:

```json
{"copyright": "pass|review|fail", "reused_content": "...",
 "guidelines": "...", "advertiser": "...", "issues": ["..."]}
```

- Any `fail` → gate fails; `issues` are attached to the alert.
- Model unavailability → `{"pass": false, "issues": ["policy review unavailable - blocked"]}`
  (**fails closed**, never fails open).
- Results recorded per category in `policy_checks`.

## 4. Agent 42 — Publishing Quality Checker

Runs `publish_gate(video_id)`:
aggregates all deterministic checks + agent 41 verdict, records a
`publish_approval` check row, and applies the **manual approval switch**:

```json
if approved and require_manual_approval=='1' and videos.approved==0:
    {"approved": false, "pending_manual_approval": true,
     "issues": ["awaiting manual approval from operator"]}
```

The operator approves via `POST /api/videos/{id}/approve` (audited).

## 5. Asset licensing model

```
assets/bgm/  + assets/bgm/licenses.json     ← required for any BGM/SFX use
assets/sfx/  + assets/sfx/licenses.json

licenses.json = [ {"file": "track.mp3", "license": "CC-BY-4.0", "name": "..."} ]
```

- `voice.licensed_library(kind)` returns **only** entries that have both the
  file on disk and a `license` field — anything else is invisible to the mixer.
- If no license record exists: agent 19 produces a **dialogue-only mix** and logs
  "no licensed BGM library present - dialogue-only mix (no unlicensed music used)".
- Every chosen track inserts an `assets` row with `license_ref` — which is what
  `license_gate` later verifies.
- `assets/bgm` and `assets/sfx` are currently **empty** (no files, no
  `licenses.json`) — so today all output is dialogue-only by design.

## 6. Account protection (spec §14)

| Function | Behaviour |
|---|---|
| `emergency_check()` | reads `emergency_stop`; surfaces what the YouTube API exposes about the channel (the API does **not** expose strikes — the result honestly says `policy_status: unknown` / `monetization_hint`) |
| `on_policy_threat(video, kind, detail)` | **alert + pause only**: writes critical `POLICY_*` alert, sets `publish_paused=1`, audits. Explicitly performs *no* automatic dispute, no deletion, no irreversible action — human review required |
| `publishing_allowed()` | `False` if `emergency_stop=1` or `publish_paused=1` — checked by every publish path |
| Emergency stop vs pause | stop = whole orchestrator idles; pause = production continues, publishing blocked |

## 7. Disclosure & honesty rules baked into prompts

- Every upload sets `status.containsSyntheticMedia = true` (YouTube
  altered/synthetic-media disclosure) — `self_disclosed_ai=True` by default.
- Descriptions include an honest AI-content line (agent 34 prompt requirement).
- Titles ≤ 70–100 chars, "curiosity without deception"; thumbnails ranked with
  an honesty criterion; no clickbait guarantees.
- No fabricated metrics anywhere (research/analytics engines fail soft to
  "unavailable").
- Dark-psychology content is bounded to awareness/protection/self-improvement —
  never teaching coercive manipulation (system prompt hard rule + script QC
  safety gate that aborts the job).

## 8. Test coverage

`backend/tests/test_policy.py` (7 tests):

```
test_license_gate_pass_with_recorded_asset
test_license_gate_fails_without_license_record
test_originality_gate_rejects_imported_footage
test_originality_gate_accepts_generated_scenes
test_emergency_stop_blocks_publishing
test_policy_pause_blocks_publishing
test_emergency_check_reports_stop_state
```

Plus publish-gate behaviour exercised end-to-end in
`test_pipeline_integration.py`.

## 9. Honest gaps

- Agent 41's verdict quality is model-dependent and **integration-untested**
  until a Gemini key is supplied (deterministic gates are tested).
- The YouTube API cannot read strikes; account-health monitoring is therefore
  partial by platform limitation (documented, not simulated).
- `disclosure` and `length` are check-name values allowed by the schema; the
  current code records `publish_approval`, `license`, `originality`,
  `copyright`, `reused_content`, `guidelines`, `advertiser` rows.
- No per-asset checksum registry — license verification trusts `license_ref`
  text + file presence.
