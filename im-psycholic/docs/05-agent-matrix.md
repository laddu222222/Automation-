# 05 · Agent Matrix (Exactly 50 Agents)

> **Source of truth:** `backend/app/agents.py` (the `AGENTS` registry).
> The count, ids, names, categories and required fields are enforced by
> `backend/tests/test_agents.py` (`test_exactly_50_agents`,
> `test_ids_are_1_to_50_unique`, `test_category_counts_match_spec`,
> `test_every_agent_has_required_fields`, `test_dependencies_reference_existing_agents`).
> This table is generated from that registry - do not edit it by hand.

## Model tiers

| Tier | Meaning | Selection rule |
|---|---|---|
| `fast` | Gemini Flash-class model (`GEMINI_MODEL_FAST`, default `gemini-2.5-flash`) | Simple, well-structured tasks: formatting, extraction, ranking, tool-driven work |
| `pro` | Gemini Pro-class model (`GEMINI_MODEL_PRO`, default `gemini-2.5-pro`) | Complex reasoning: scoring, QC verdicts, policy review, orchestration |

The tier only chooses the model; every LLM-backed call goes through
`agents.run_agent()`, which applies the per-agent retry policy, records an
`agent_runs` audit row and charges the usage to a quota bucket.

## Category counts (spec section 7)

| # | Category | Required | Actual |
|---|---|---|---|
| 1 | Channel Management | 5 | 5 |
| 2 | Content Research | 5 | 5 |
| 3 | Script Writing | 5 | 5 |
| 4 | Voice & Audio | 5 | 5 |
| 5 | Video Production | 8 | 8 |
| 6 | Thumbnail & Branding | 4 | 4 |
| 7 | YouTube SEO | 5 | 5 |
| 8 | Publishing | 5 | 5 |
| 9 | Growth & Analytics | 7 | 7 |
| 10 | Master Control | 1 | 1 |
| | **Total** | **50** | **50** |

## The 50-agent responsibility matrix

| ID | Name | Category | Responsibility | Inputs | Outputs | Tools | Model | Depends on | Retries | Quality standard |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Channel Manager | Channel Management | Owns overall channel operations, daily targets and approval gates. | channel goals, production status, alerts | operational directives | dashboard API, queue, alerts | pro | 50 | 2 | every directive traceable to a rule or metric |
| 2 | Channel Strategy | Channel Management | Defines niche positioning, upload cadence and 60-day monetization roadmap. | analytics, niche research, YPP eligibility rules | strategy plan | analytics engine, Gemini | pro | 43 | 2 | plan cites real channel metrics, no guaranteed outcomes |
| 3 | Niche Research | Channel Management | Dark Psychology + Self-Improvement landscape, sub-niches, saturation. | research sources | niche map with provenance | reddit, youtube search, google trends | fast | — | 3 | every claim linked to a source or marked unavailable |
| 4 | Audience Research | Channel Management | USA-first audience pain points, language, viewing habits. | reddit threads, comment mining, analytics | audience profile | reddit, youtube search, Gemini | fast | 3 | 3 | profiles grounded in observed data, labelled assumptions |
| 5 | Competitor Analysis | Channel Management | Competitor channels, formats, gaps and content opportunities. | youtube search, channel stats | opportunity matrix | youtube API, Gemini | fast | 3 | 3 | only real fetched metrics; unavailable fields marked |
| 6 | Content Idea | Content Research | Generates original topic ideas from all research inputs. | niche map, audience profile, opportunities | idea list with angles | Gemini | fast | 3, 4, 5 | 3 | original angles, not rewrites of competitor titles |
| 7 | Trending Topics | Content Research | Multi-platform trend discovery (YouTube, Google Trends, Reddit). | live sources | trend items with provenance | reddit, youtube search, google trends | fast | — | 3 | no fabricated trends; failures reported as unavailable |
| 8 | Keyword Research | Content Research | Search demand, keywords, search intent for each candidate topic. | candidate topics | keyword set + demand signals | youtube search, Gemini | fast | 7 | 3 | demand signals from real queries or marked unknown |
| 9 | Topic Validation | Content Research | Score topics on the 100-point rubric, dedupe against library. | ideas, keywords, topic library | scores 0-100 + decision | topic library DB, Gemini | pro | 6, 8 | 2 | all 7 factors scored, totals exact, duplicates rejected |
| 10 | Content Planning | Content Research | Builds the production queue: priority, format, length, thumbnail/title match. | validated topics, capacity | ordered content plan | queue, quota | fast | 9 | 2 | plan respects daily quotas and reserve budget |
| 11 | Script Writer | Script Writing | Full podcast dialogue script: hook, intro, questions, answers, conclusion, CTA. | approved topic, duration target | structured script JSON | Gemini (pro) | pro | 10 | 3 | 8-12 min length, natural dialogue, no filler, original |
| 12 | Storytelling | Script Writing | Stories, real-life examples, curiosity loops, emotional progression. | script draft | enhanced narrative segments | Gemini | fast | 11 | 3 | stories serve the lesson, no fabricated case studies |
| 13 | Hook Writer | Script Writing | Opening hooks (first 15 seconds) and in-video pattern interrupts. | script | 3 hook variants + selected hook | Gemini | fast | 11 | 3 | hook honest - no clickbait or fake claims |
| 14 | Cinematic Director | Script Writing | Converts script to scene/shot list with B-roll cues and camera directions. | final script | scene plan (shots, visuals, b-roll, transitions) | Gemini (pro) | pro | 11, 12 | 2 | every line covered by a shot; 3D stickman style only |
| 15 | Script Quality Checker | Script Writing | Checks accuracy, pacing, repetition, safety policy, duration fit. | script | pass/fail + fix list | Gemini | pro | 13, 14 | 2 | rejects manipulation-teaching content and inaccuracies |
| 16 | Voice-over | Voice & Audio | Synthesizes every dialogue line with the two permanent voices. | script lines | per-line audio files | ElevenLabs | fast | 15 | 3 | all lines rendered, correct speaker, clean audio |
| 17 | Voice Cloning | Voice & Audio | Authorized voice cloning only - consent records, fallback to presets. | consent record, reference audio | clone id or refusal | ElevenLabs | fast | 16 | 1 | refuses without documented consent |
| 18 | Pronunciation Checker | Voice & Audio | Flags hard terms, fixes phonetics, validates pronunciation audio. | script, audio | pronunciation fixes | Gemini, ffprobe | fast | 16 | 2 | psychology terms pronounced correctly |
| 19 | BGM + Sound SFX Master | Voice & Audio | BGM, cinematic SFX, attention cues, transitions, silence management, mixing. | script emotion map, licensed asset library | mixed audio | ffmpeg, licensed assets dir | fast | 16 | 2 | dialogue always clear; only license-recorded assets |
| 20 | Audio Quality | Voice & Audio | Final audio QC: loudness, clipping, sync, overlap, pauses. | mixed audio | pass/fail + measurements | ffmpeg loudnorm/astats | fast | 19 | 2 | no overlap, -14 LUFS target, no clipping |
| 21 | Video Creator | Video Production | Renders the full video from scene plan + audio + subtitles. | scenes, audio, subtitles | final mp4 | ffmpeg, video providers | fast | 20 | 3 | duration >= 8 min, all scenes present, AV synced |
| 22 | Scene Generator | Video Production | Generates each 3D cinematic stickman scene via configured providers. | scene plan | scene clips/stills | veo/runway/kling/local adapters | fast | 14 | 3 | consistent 3D stickman visual universe, no stock footage |
| 23 | Visual Effects & Color Grading | Video Production | Color grade, lighting consistency, transitions, effects pass. | raw clips | graded clips | ffmpeg | fast | 22 | 2 | consistent grade across scenes |
| 24 | Scene Continuity | Video Production | Character model, clothing, lighting continuity between scenes. | scene stills/clips | continuity fixes | Gemini vision prompt review | fast | 22 | 2 | no identity/costume jumps between shots |
| 25 | Emotion & Expression | Video Production | Emotion-aware expressions, gestures, lip-sync timing per line. | script emotion map, scene plan | expression/emotion cues | Gemini, video providers | fast | 22 | 2 | expressions match the spoken emotion |
| 26 | Video Editor | Video Production | Assembles final timeline: clips, audio, BGM, subtitles, pacing. | graded clips, mixed audio, srt | edited master | ffmpeg | fast | 23, 20 | 3 | smooth transitions, correct order, no black frames |
| 27 | Subtitle & Typography | Video Production | Professional subtitles, typography, safe margins, readability. | script with timings | SRT + burned-in styles | ffmpeg subtitles | fast | 26 | 2 | synced within 0.3s, readable on mobile |
| 28 | Final Quality Control | Video Production | Last gate before readiness: AV, duration, style, brand, artifacts. | rendered master | QC report pass/fail | ffprobe, Gemini | pro | 21, 27 | 2 | zero critical defects before Ready to Publish |
| 29 | Thumbnail Designer | Thumbnail & Branding | Generates original emotional thumbnails with clear text hierarchy. | topic, title, brand spec | thumbnail concepts | Imagen, PIL | fast | 15 | 3 | mobile-readable, original art, honest imagery |
| 30 | Thumbnail Analyzer | Thumbnail & Branding | Scores concepts: readability, contrast, emotion, CTR honesty. | thumbnail concepts | ranked concepts + score | Gemini vision, PIL | fast | 29 | 2 | rejects misleading or unreadable thumbnails |
| 31 | Logo Designer | Thumbnail & Branding | Channel logo/watermark assets - designed once, reused. | brand spec | logo assets | PIL, Imagen | fast | — | 2 | consistent with 3D stickman brand identity |
| 32 | Brand Consistency | Thumbnail & Branding | Enforces voice, visual style, typography across all outputs. | all assets, brand spec | consistency report | Gemini, PIL | fast | 29, 31 | 2 | flags any drift from the permanent identity |
| 33 | Title Generator | YouTube SEO | Title variants: keyword-front, curiosity, honest promise. | topic, keywords | 5 title options + pick | Gemini | fast | 8 | 3 | no clickbait, keyword present, <=70 chars |
| 34 | Description Writer | YouTube SEO | Description with hook, summary, chapters, keywords, disclosure. | script, metadata | description text | Gemini | fast | 33 | 2 | first 150 chars strong, honest, includes AI disclosure |
| 35 | Tags Generator | YouTube SEO | Tag set balancing broad + exact-match keywords. | keywords, topic | tag list <=500 chars total | Gemini | fast | 8 | 2 | relevant only, within YouTube limits |
| 36 | Hashtag Generator | YouTube SEO | Hashtags for Shorts and long-form (3-5, relevant). | metadata | hashtag list | Gemini | fast | 35 | 2 | niche-relevant, no banned/spam tags |
| 37 | YouTube SEO Optimizer | YouTube SEO | Combines all metadata, validates search intent + audience fit. | 33-36 outputs | final metadata bundle | Gemini, validators | pro | 33, 34, 35, 36 | 2 | metadata validation passes, no policy risk |
| 38 | Upload Manager | Publishing | Executes resumable uploads, dedupe, verification, retry. | ready video + metadata | youtube video id | YouTube API | fast | 42 | 4 | upload verified via API read-back |
| 39 | Scheduling | Publishing | 3:00 AM IST long-form schedule; Shorts only when configured. | ready queue, schedule config | schedule decisions | scheduler, queue | fast | 38 | 2 | never assumes unconfigured Shorts times |
| 40 | Playlist Manager | Publishing | Creates/updates playlists, adds videos to correct playlist. | metadata, playlists | playlist assignments | YouTube API | fast | 38 | 3 | every video in its niche playlist |
| 41 | Copyright & Policy Checker | Publishing | Copyright-risk, reused-content, guidelines, advertiser-suitability checks. | assets, licenses, metadata | policy report per check | policy engine, license records | pro | 28 | 2 | fails anything without license provenance |
| 42 | Publishing Quality Checker | Publishing | Final publish gate: QC + policy + disclosure + completeness. | video, qc, policy | publish approval | validators | pro | 28, 41 | 2 | blocks incomplete, unverified or policy-risk videos |
| 43 | YouTube Analytics | Growth & Analytics | Daily metrics sync: subs, watch hours, views, retention, Shorts. | YouTube Analytics API | metrics snapshots | youtube analytics | fast | — | 3 | real API numbers only, never estimated |
| 44 | CTR Analyzer | Growth & Analytics | Impressions CTR analysis, title/thumbnail iteration signals. | snapshots | CTR findings | analytics DB, Gemini | fast | 43 | 2 | findings tied to real CTR values |
| 45 | Retention Analyzer | Growth & Analytics | Audience retention curves, drop-off points, hook effectiveness. | video metrics | retention findings | analytics DB, Gemini | fast | 43 | 2 | drop-offs located from real retention data |
| 46 | Growth Strategist | Growth & Analytics | 60-day roadmap vs. reality; YPP eligibility tracking (long-form vs Shorts rules). | all analytics | strategy adjustments | analytics, Gemini (pro) | pro | 44, 45 | 2 | no guaranteed monetization claims |
| 47 | Comments Manager | Growth & Analytics | Comment moderation + thoughtful replies (no fake engagement). | video comments | approved replies | YouTube API | fast | 38 | 2 | human-tone replies, no engagement manipulation |
| 48 | Community Manager | Growth & Analytics | Community posts, polls, cross-video engagement loops. | analytics, content plan | community schedule | YouTube API | fast | 46 | 2 | adds value; never fake polls or engagement |
| 49 | Performance Optimizer | Growth & Analytics | Learning Feedback Loop: feeds analytics back into topic scoring weights. | performance of published topics | scoring weight updates | feedback DB, Gemini | pro | 44, 45 | 2 | weights adjusted only from real performance signals |
| 50 | Master Orchestrator | Master Control | Coordinates all 50 agents: dependencies, order, parallelism, recovery, quotas, audit. | pipeline state, jobs, alerts | execution decisions | task queue, DB, all engines | pro | — | 1 | no duplicate execution, no lost state, full audit trail |

## Notes

- **Retries** are per-agent attempts inside `run_agent()`; between attempts the
  agent sleeps `2 ** attempt` seconds (2s, 4s, 8s, ...). After the last attempt the
  failure is raised to the job queue, which applies its own retry/backoff policy
  (see `11-error-recovery.md`).
- **`depends_on`** documents the logical agent-level dependency used by the
  dependency graph (`06-agent-dependency-graph.md`). Physical execution order is
  enforced by the job-stage DAG in `backend/app/orchestrator.py`.
- **Tool-driven agents** (TTS, ffmpeg rendering, uploads, API syncs) spend no LLM
  tokens; they are recorded through `agents.log_direct()` so all 50 agents leave an
  audit trail in the `agent_runs` table.
- Which agents currently have a live execution path vs. which are registered but
  not yet wired into a workflow is recorded honestly in `16-status-matrix.md`.
