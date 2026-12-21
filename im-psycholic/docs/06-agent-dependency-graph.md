# 06 · Agent Dependency Graph

> Source of truth: `depends_on` fields in `backend/app/agents.py` (verified by
> `tests/test_agents.py::test_dependencies_reference_existing_agents` and
> `test_orchestrator_is_last_and_depends_on_none`).
> **Logical** dependencies are documented here; **physical** execution order is
> enforced by the job-stage DAG in `backend/app/orchestrator.py` (see `07-workflows.md`).

## 1. Category sub-graphs (arrows = "depends on")

### Category 1 — Channel Management (5)

```
50 Master Orchestrator
 └──► 1 Channel Manager
43 YouTube Analytics ──► 2 Channel Strategy
3 Niche Research ──► 4 Audience Research
                 └──► 5 Competitor Analysis
```

### Category 2 — Content Research (5)

```
3, 4, 5 ──► 6 Content Idea ──┐
7 Trending Topics ──► 8 Keyword Research ──┤
                             └────────────► 9 Topic Validation ──► 10 Content Planning
```

### Category 3 — Script Writing (5)

```
10 ──► 11 Script Writer ──┬──► 12 Storytelling ──┐
                          ├──► 13 Hook Writer ────┤ (13,14) ──► 15 Script QC
                          └──► 14 Cinematic Director ─┘
```

### Category 4 — Voice & Audio (5)

```
15 ──► 16 Voice-over ──┬──► 17 Voice Cloning (consent-gated; not wired into a workflow)
                       ├──► 18 Pronunciation Checker
                       └──► 19 BGM + SFX Master ──► 20 Audio Quality (failsafe)
```

### Category 5 — Video Production (8)

```
14 ──► 22 Scene Generator ──┬──► 23 VFX & Color Grading ──┐
                            ├──► 24 Scene Continuity       │ (23,20) ──► 26 Video Editor ──► 27 Subtitles ──┐
                            └──► 25 Emotion & Expression   │                                                │
20 ────────────────────────────────────────────────────────┘                                                │
21 Video Creator ◄── (22,27) ──► 28 Final Quality Control ◄── (21,27)                                       │
                                                                                                           ▼
```

### Category 6 — Thumbnail & Branding (4)

```
15 ──► 29 Thumbnail Designer ──► 30 Thumbnail Analyzer
31 Logo Designer ──► 32 Brand Consistency ◄── 29
```

### Category 7 — YouTube SEO (5)

```
8 ──► 33 Title Generator ──► 34 Description Writer ──┐
8 ──► 35 Tags Generator ──► 36 Hashtag Generator ─────┼──► 37 YouTube SEO Optimizer
                                                      │
                                     (33,34,35,36) ───┘
```

### Category 8 — Publishing (5)

```
28 ──► 41 Copyright & Policy Checker ──┐
28 ────────────────────────────────────┼──► 42 Publishing Quality Checker ──► 38 Upload Manager ──┬──► 39 Scheduling
                                       │                                                          └──► 40 Playlist Manager
```

### Category 9 — Growth & Analytics (7)

```
43 YouTube Analytics ──┬──► 44 CTR Analyzer ──┐
                       ├──► 45 Retention Analyzer ──┬──► 46 Growth Strategist ──► 48 Community Manager
                       │                           ├──► 47 Comments Manager (via 38)
                       │                           └──► 49 Performance Optimizer
```

### Category 10 — Master Control (1)

```
50 Master Orchestrator — depends on NOTHING (it is the root of physical execution)
```

## 2. Full edge list

| Agent | Depends on | Agent | Depends on |
|---|---|---|---|
| 1 Channel Manager | 50 | 26 Video Editor | 23, 20 |
| 2 Channel Strategy | 43 | 27 Subtitle & Typography | 26 |
| 3 Niche Research | — | 28 Final Quality Control | 21, 27 |
| 4 Audience Research | 3 | 29 Thumbnail Designer | 15 |
| 5 Competitor Analysis | 3 | 30 Thumbnail Analyzer | 29 |
| 6 Content Idea | 3, 4, 5 | 31 Logo Designer | — |
| 7 Trending Topics | — | 32 Brand Consistency | 29, 31 |
| 8 Keyword Research | 7 | 33 Title Generator | 8 |
| 9 Topic Validation | 6, 8 | 34 Description Writer | 33 |
| 10 Content Planning | 9 | 35 Tags Generator | 8 |
| 11 Script Writer | 10 | 36 Hashtag Generator | 35 |
| 12 Storytelling | 11 | 37 YouTube SEO Optimizer | 33, 34, 35, 36 |
| 13 Hook Writer | 11 | 38 Upload Manager | 42 |
| 14 Cinematic Director | 11, 12 | 39 Scheduling | 38 |
| 15 Script Quality Checker | 13, 14 | 40 Playlist Manager | 38 |
| 16 Voice-over | 15 | 41 Copyright & Policy Checker | 28 |
| 17 Voice Cloning | 16 | 42 Publishing Quality Checker | 28, 41 |
| 18 Pronunciation Checker | 16 | 43 YouTube Analytics | — |
| 19 BGM + SFX Master | 16 | 44 CTR Analyzer | 43 |
| 20 Audio Quality | 19 | 45 Retention Analyzer | 43 |
| 21 Video Creator | 20 | 46 Growth Strategist | 44, 45 |
| 22 Scene Generator | 14 | 47 Comments Manager | 38 |
| 23 VFX & Color Grading | 22 | 48 Community Manager | 46 |
| 24 Scene Continuity | 22 | 49 Performance Optimizer | 44, 45 |
| 25 Emotion & Expression | 22 | 50 Master Orchestrator | — |

## 3. Cross-category execution chains

The dependency graph flattens into these end-to-end chains at runtime:

```
RESEARCH:      3 → 4 → 5 → 6 → 8 → 9 → 10                     (research_cycle)
SCRIPT:        10 → 11 → 12 → 13 → 14 → 15                    (produce_script)
VOICE:         15 → 18 → 16 → 19 → 20                          (produce_audio)
VIDEO:         14 → 24 → 25 → 22 → 23 → 21/26 → 27 → 28       (produce_video)
THUMBNAIL:     15 → 29 → 30 → 32                               (produce_thumbnail)
SEO:            8 → 33 → 34 → 35 → 36 → 37                     (produce_seo)
GATES:         28 → 41 → 42                                    (final_gates)
SHORTS:        13 → 26 → 27 → 33..37                           (extract_shorts)
PUBLISH:       42 → 38 → 39 / 40                               (publish_long / publish_shorts)
ANALYTICS:     43 → 44 → 45 → 46 → 2 → 47 → 48 → 49      (analytics_sync)
CONTROL:       50 (orchestrator) → every stage handler
```

## 4. Execution coverage (honest status)

`run_agent()` / `log_direct()` calls exist for **41 of the 50 agents**. The
following agents are fully registered (matrix, prompts, retries, quality
standards) but have **no execution call in any workflow today**:

| ID | Agent | Where its capability lives instead |
|---|---|---|
| 1 | Channel Manager | operator-driven via dashboard settings/alerts |
| 2 | Channel Strategy | strategy insights produced by agent 46 during `analytics_sync` |
| 7 | Trending Trends → **Trending Topics** | research cycle calls `research_sources` directly (reddit/YouTube/Google Trends) |
| 17 | Voice Cloning | consent-gated; refuses and uses presets when no documented consent |
| 31 | Logo Designer | no logo asset generation path yet |
| 42 | Publishing Quality Checker | its gate logic runs in `policy.publish_gate()` but no `agent_runs` row is written for 42 |
| 47 | Comments Manager | not wired (needs live comment traffic) |
| 48 | Community Manager | not wired |
| 50 | Master Orchestrator | implemented as `MasterOrchestrator` class itself; not recorded as an `agent_runs` row |

Full status labels are in `16-status-matrix.md`.

## 5. Retry policy per edge

Each agent carries its own `retries` (1–4 attempts) inside `run_agent()` with
exponential sleep (`2 ** attempt` seconds between attempts). When the last
attempt fails, the exception propagates to the **job**, which applies the
queue-level policy (5 attempts, 30 s → 30 min backoff + jitter) — see
`11-error-recovery.md`. Tool-driven agents (`log_direct`, model `tool-call`)
spend no LLM tokens but still leave an audit row.
