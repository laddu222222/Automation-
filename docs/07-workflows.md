# 07 · Workflows

> Every workflow below maps to code that exists in `backend/app/` — job handlers
> in `orchestrator.py`, logic in `engines/`. Each stage **enqueues the next stage
> only on success**, so a restart resumes mid-pipeline without redoing finished work.

## 1. Workflow overview

```
                ┌────────────── daily (IST) ──────────────┐
                │                                         │
   03:00 research_cycle        03:00 publish_long         06:00 analytics_sync
        │                            ▲                         │
        ▼                            │                         ▼
  select_and_start ──► produce_* chain ──► ready_to_publish ──┘ (feedback loop)
  (every 6 h kick)                                                   │
                                                                      ▼
                                    extract_shorts ──► publish_shorts (configured times only)
```

## 2. Research workflow (`research_cycle` → agents 3,4,5,6,8,9,10)

Engine: `engines/research.py`. Triggered daily at `RESEARCH_TIME` (default 03:00
IST) or `POST /api/topics/run-research`.

```
1. Guards: GEMINI_API_KEY set? longform budget sufficient? → else "skipped"
2. Live sources (fail soft, provenance only — never fabricated):
     reddit_search()           public Reddit JSON, 4 subreddits
     youtube_search_trends()   YouTube Data API (needs key) → [] if unavailable
     google_trends()           unofficial read-only endpoint → [] if blocked
3. Agent 3 Niche Research   → niche map (JSON)
4. Agent 4 Audience Research→ USA audience profile (assumptions labelled)
5. Agent 5 Competitor Analysis → format gaps from REAL search results only
6. Agent 6 Content Idea     → 12 original ideas {title, angle, why_now, hook_seed}
7. Agent 8 Keyword Research → demand labels high/medium/low/unavailable
8. Agent 9 Topic Validation → 7-factor scores + confidence per idea
9. Dedupe: topic_uid = sha256(normalized title|angle)[:24];
   duplicates vs existing topics rejected (counted, logged)
10. Score → decision → INSERT (see 08-topic-scoring.md):
      ≥80 → status='queued' (eligible)
      70–79 → status='reserve'
      <70 → status='rejected'
11. Agent 10 Content Planning → ordered production queue JSON
12. Chain: enqueue select_and_start (dedupe "select-topic")
```

**Known defect (documented, not fixed):** the eligible/reserve INSERT statement
carries 13 placeholders for 12 columns and fails with `OperationalError` at
runtime; only the `rejected` path works. See `16-status-matrix.md`.

## 3. Topic selection (`select_and_start`)

```
quota_sufficient("longform")?          → else skip "budget exhausted"
today's longform count < DAILY_LONGFORM_COUNT?   → else skip "capacity reached"
in-progress longform < capacity + 1?   → else skip "production already in progress"
select_next_topic()  (status='queued', ORDER BY total_score DESC)
  none → skip "no eligible topics - waiting for research"
mark topic 'producing'
INSERT videos(kind='longform', status='pending', stage='script')
enqueue produce_script {video_id, topic_id}   dedupe script-{video_id}
```

## 4. Script workflow (`produce_script` → agents 11–15)

Engine: `engines/script.py`. Target length: `video_length_recommendation`
(clamped to ≥ `MIN_LONGFORM_SECONDS`), words = seconds × 2.5.

```
agent 11 Script Writer   → strict-JSON dialogue {working_title, segments[]}
                           (hook → intro → male questions → female answers →
                            stories → insights → conclusion → CTA)
                           < 8 segments → fail
agent 12 Storytelling    → enrich 3 key segments (length within +10 %)
agent 13 Hook Writer     → 3 variants, best selected replaces segment[0]
agent 14 Cinematic Director → 8–14 scenes + per-line scene assignments
                           (deterministic 10-scene fallback if model returns junk)
agent 15 Script QC       → pass/fail; safety violations abort the job;
                           other issues → one repair pass by agent 11
status → script_ready, stage → audio; enqueue produce_audio
```

## 5. Voice & audio workflow (`produce_audio` → agents 18,16,19,20)

Engine: `engines/voice.py`.

```
agent 18 Pronunciation  → phonetic rewrites for psychology terms (applied pre-TTS)
agent 16 Voice-over     → ElevenLabs per-line TTS:
                          male/female permanent voices, ±2 % speed variation,
                          files cached (line_*.mp3 reused if present ≥1 KB)
agent 19 BGM + SFX      → licensed_library("bgm"/"sfx") from assets/ + licenses.json
                          agent picks a track (volume 0.05–0.18) → ffmpeg mix
                          no license file → dialogue-only mix (logged, honest)
agent 20 Audio Quality  → ffprobe measurements → pass/fail (raises on fail)
durations measured → script.line_durations stored (drives subtitles & Shorts)
status → producing, stage → scenes; enqueue produce_video {audio_path}
```

## 6. Video workflow (`produce_video` → agents 24,25,22,23,21,26,27,28)

Engine: `engines/video.py` + `media/ffmpeg.py` + `providers/video_base.py`.

```
agent 24 Scene Continuity → fixes visual/identity drift across scenes
agent 25 Emotion & Expression → per-scene expression/camera cues
agent 22 Scene Generator  → per scene: provider chain VIDEO_PROVIDER_ORDER
                            (veo → runway → kling → local), 8 s clip each,
                            STYLE_SUFFIX pins 3D cinematic stickman look
                            partial failures reuse nearest generated scene;
                            total failure → job fails (recorded, retried)
agent 23 Color Grade     → one consistent eq= preset (contrast/sat/brightness)
agent 21/26 Assembly     → ffmpeg: one clip per dialogue line + its voice line
                            → data/storage/longform/master_{id}.mp4
agent 19 (audio stage) BGM → overlay_bgm if a licensed asset row exists
agent 27 Subtitles       → SRT from measured line_durations
agent 28 Final QC        → ffprobe: duration ≥ MIN_LONGFORM_SECONDS, video+audio
                            streams present, model verdict → pass/fail
                            fail → status=failed, stage=qc (retryable via API)
status → producing, stage → thumbnail; enqueue produce_thumbnail
```

> **Known defect (documented, not fixed):** `video_base.generate_clip` imports
> `app.providers.{name}` while the adapter modules are `video_{name}` → all four
> provider imports raise `ModuleNotFoundError` at runtime, so real scene
> generation fails (tests pass because they monkeypatch `generate_clip`).

## 7. Thumbnail workflow (`produce_thumbnail` → agents 29,30,32)

```
agent 29 Thumbnail Designer → 3 original concepts (prompt, ≤5-word overlay, layout)
agent 30 Thumbnail Analyzer → rank by readability/contrast/emotion/honesty
gemini.generate_image (Imagen 16:9) → PIL fallback thumbnail if no image API
PIL text overlay (brand palette, system font or default)
agent 32 Brand Consistency  → verdict stored in qc_report.brand (non-fatal on error)
status stage → seo; enqueue produce_seo
```

## 8. SEO workflow (`produce_seo` → agents 33–37)

```
agent 33 Title Generator     → 5 options ≤70 chars, honest, keyword-front
agent 34 Description Writer  → first 150 chars strong + chapters + AI disclosure
agent 35 Tags Generator      → ≤480 chars total
agent 36 Hashtag Generator   → 3–5 (#shorts forced for Shorts)
agent 37 SEO Optimizer       → validation + corrections → metadata bundle
                               {title ≤100, description ≤4900, tags ≤50, hashtags ≤5, seo_pass}
status stage → gates; enqueue final_gates
```

## 9. Final gates (`final_gates` → policy engine, agents 41/42)

Engine: `engines/policy.py` — see `12-copyright-policy.md` for the full policy.

```
deterministic: file exists · thumbnail exists · metadata complete ·
               duration rules (long ≥480 s, short 15–60 s) · QC pass ·
               license_gate · originality_gate
agent 41 policy review: copyright / reused-content / guidelines / advertiser
record policy_checks rows (always)
approved?                → status=ready_to_publish, notify, enqueue extract_shorts
pending manual approval? → status=ready_to_publish, stage=awaiting_approval
otherwise                → status=failed, stage=gates, alert GATES_FAILED
```

## 10. Shorts workflow (`extract_shorts`)

Engine: `engines/shorts.py`. Shorts are extracted **only** from a completed
long-form of the same day — no independent topic research.

```
guard: long-form file exists AND status ∈ ready_to_publish/publishing/published
timeline = segments × measured line_durations
agent 13 Hook Writer → pick {daily_shorts_min..max} moments, 20–30 s, self-contained
        (fallback: evenly spaced windows — still from THIS video)
per moment:
  ffmpeg extract_segment → to_vertical (9:16) → SRT for exactly this window
  → burn_subtitles → probe actual duration → grab thumbnail frame
  agents 33–37 with Shorts context (kind='short', #shorts forced)
  INSERT videos(kind='short', parent_video_id=...)
each short passes publish_gate → ready_to_publish | failed (stage=shorts_gates)
schedule_shorts(): assigns configured HH:MM IST slots round-robin;
        NO times configured → Shorts wait in queue (never assumed)
```

## 11. Publishing workflow (`publish_long` / `publish_shorts`)

Engine: `engines/publish.py`.

```
guards: YouTube OAuth configured? publishing_allowed() (emergency/pause)?
        Shorts: SHORTS_PUBLISH_TIMES configured? → else "skipped" (queued)
pick oldest ready_to_publish (long: any scheduled_at ≤ now or NULL;
                              short: scheduled_at required and ≤ now)
fresh agent-42 publish_gate right before upload
  blocked → status=failed, stage=publish_blocked, alert PUBLISH_BLOCKED
status=publishing, stage=upload
YouTube resumable upload (8 MB chunks, idempotency_key={kind}-{video_id}):
  already uploaded (dedupe row) → reuse youtube_id
  ProviderError → status=failed, stage=upload_failed, alert UPLOAD_FAILED,
                  exception re-raised so the queue retries THIS stage only
verify_upload() read-back → if unverifiable: stage=verifying, retry later
status=published → audit, agent 38 row
long-form: ensure_playlist + add_to_playlist (agent 40, best-effort)
           mark topic published; enqueue extract_shorts (priority 120)
notify PUBLISHED (dashboard + Telegram if configured)
```

## 12. Analytics workflow (`analytics_sync`, 06:00 IST)

Engine: `engines/analytics.py` — real YouTube numbers only.

```
guard: YouTube OAuth configured → else "skipped"
channel_statistics() → subs, views, videos
analytics_report(28d) → watch_hours_estimate, views_28d, subs_gained_28d
per-video (15 most recent): views/likes/comments + CTR/retention when available
INSERT analytics_snapshots (scope=channel)
YPP block: 1000 subs · 4000 watch h/12 m · 10 M Shorts views/90 d (both paths
           distinguished; note: never guarantees eligibility)
agent 44 CTR Analyzer · agent 45 Retention Analyzer · agent 46 Growth Strategist
agent 49 Performance Optimizer → feedback_weights into settings_kv (0.5–1.5 multipliers)
feedback_events rows for durable history
alerts: YPP_ELIGIBLE when thresholds met; ANALYTICS_FAILED on exception (job still retried)
```

## 13. Schedules (all Asia/Kolkata by default)

| Schedule | Default | Job | Priority | Firing marker |
|---|---|---|---|---|
| research | 03:00 | `research_cycle` | 95 | `fired:research:{day}` |
| publish_long | 03:00 | `publish_long` | 10 (highest) | `fired:publish_long:{day}` |
| analytics | 06:00 | `analytics_sync` | 60 | `fired:analytics:{day}` |
| shorts | **unset by default** | `publish_shorts` | 30 | `fired:publish_shorts:{day}:{slot}` |
| quota review | hourly | `quota_review` | 200 (lowest) | `fired:quota_review:{hour}` |
| pipeline kick | every 6 h | `select_and_start` | 90 | `fired:pipeline_kick:{day}{slot}` |

The scheduler ticks every 30 s; markers make firing idempotent across restarts
(a missed trigger fires later the same day; an already-fired one never repeats).
