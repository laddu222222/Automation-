# 08 · Topic Scoring & Automatic Selection

> Source of truth: `backend/app/engines/research.py`
> (`SCORING_RUBRIC`, `clamp_score`, `compute_total`, `decision_for`, `topic_uid`).
> Verified by `backend/tests/test_research_script.py` (10 tests).
> Spec: master prompt §8.

## 1. The 100-point rubric

| # | Scoring factor | Points |
|---|---|---|
| 1 | Audience Interest | 25 |
| 2 | Search Demand | 20 |
| 3 | Viewer Curiosity | 15 |
| 4 | Niche Relevance | 15 |
| 5 | Competition Opportunity | 10 |
| 6 | Originality | 10 |
| 7 | Production Feasibility | 5 |
| | **Total** | **100** |

Enforced by `test_rubric_sums_to_100`.

## 2. How a score is computed

```
idea ──► agent 9 (Topic Validation) returns per-factor raw 0-100 values
         + confidence (0-1)
            │
            ▼
clamp_score(value, cap)   per factor: non-numeric → 0, rounded, capped [0, cap]
            │             (over-scoring one factor cannot exceed its cap)
            ▼
compute_total(detail)     = Σ clamp_score(factor, rubric_cap)   → 0..100
            │
            ▼
decision_for(total)
```

Properties (all tested):

- `clamp_score(150, 25) == 25`, `clamp_score(-5, 25) == 0`, `clamp_score("abc", 25) == 0`, `clamp_score(12.6, 25) == 13`
- `compute_total(all caps) == 100`; `compute_total({}) == 0`
- Scores come **only** from the rubric — never from invented metrics (spec §23: no fabricated research data).

## 3. Decision thresholds

| Total | Decision | Topic status written |
|---|---|---|
| **80 – 100** | `eligible` — eligible for production after validation | `queued` |
| **70 – 79** | `reserve` — reserve queue | `reserve` |
| **0 – 69** | `reject` — reject or rework | `rejected` |

Boundary tests: 85/80 → eligible, 79/70 → reserve, 69 → reject.

## 4. Duplicate prevention

```python
topic_uid(title, angle) = sha256( normalize(title) + "|" + normalize(angle) )[:24]
# normalize = lowercase, collapse whitespace, strip
```

- `topic_uid` is **stable and case-insensitive** (tested).
- Before insert, every idea is checked against:
  - `topic_uid` of all existing topics, and
  - normalized title set of all existing topics.
- A duplicate increments `duplicates_rejected` (returned in the research result
  and written to the audit log) and is **never** inserted.

## 5. What each factor is grounded in

| Factor | Evidence source in the pipeline |
|---|---|
| Audience Interest (25) | agent 4 audience profile from real Reddit threads + agent 6 idea fit |
| Search Demand (20) | agent 8 labels derived from real YouTube search results / Google Trends — `unavailable` if source failed (never invented) |
| Viewer Curiosity (15) | agent 6 hook seeds + agent 9 judgement |
| Niche Relevance (15) | agent 3 niche map (Dark Psychology + Self-Improvement) |
| Competition Opportunity (10) | agent 5 gap analysis from real competitor search results |
| Originality (10) | dedupe against library + "original angles only" prompt rule |
| Production Feasibility (5) | agent 9 considering format/length feasibility |

Confidence (0–1) is stored separately from the total and does not add points.

## 6. Content plan & selection

1. Agent 10 Content Planning orders `queued` topics into a priority queue
   respecting `DAILY_LONGFORM_COUNT` (1 video/day by default).
2. `select_next_topic()` picks `status='queued' ORDER BY total_score DESC, created_at ASC LIMIT 1`.
3. Selected topic → `producing`, a `videos` row is created, and the production chain starts.
4. On publish, `mark_topic_published(topic_id, youtube_id)` sets `published`.

Feedback loop: after analytics sync, agent 49 (Performance Optimizer) may write
multipliers (0.5–1.5) per topic-title substring into `settings_kv.feedback_weights`
based on **real** published performance — documented as input to future scoring
refinement, never applied to historical scores.

## 7. Reliability rules

- Every external source failure → contributes nothing and is marked unavailable
  (`research_sources.py` fails soft on Reddit/YouTube/Trends errors).
- Scores are integers 0–100 exactly matching the rubric; no hidden bonus points.
- The whole cycle is one job (`research_cycle`) with retries; partial results
  already inserted are kept (idempotent via `topic_uid`).
- **Known defect:** the eligible/reserve INSERT currently fails
  (`13 values for 12 columns`), so only rejected topics persist — see
  `16-status-matrix.md` (documented, not fixed in this documentation task).
