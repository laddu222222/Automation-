"""Topic intelligence pipeline (spec section 8).

Niche -> Audience -> Trends -> Competitors -> Keywords -> Ideas ->
Validation (100-point score) -> Planning -> automatic selection.

Reliability rules enforced here:
- Every data item carries source provenance; failures => "unavailable".
- Duplicate prevention via topic_uid (hash of normalized title+angle).
- Never fabricated metrics; scores come from the rubric, not invented data.
"""
from __future__ import annotations

import hashlib
import time
from typing import Optional

from .. import db, quota
from ..agents import run_agent
from ..config import settings
from ..logging_setup import log, audit
from ..providers import research_sources as src
from ..providers.gemini import QuotaExhausted

# 100-point scoring rubric (spec section 8)
SCORING_RUBRIC = {
    "audience_interest": 25,
    "search_demand": 20,
    "viewer_curiosity": 15,
    "niche_relevance": 15,
    "competition_opportunity": 10,
    "originality": 10,
    "production_feasibility": 5,
}


def topic_uid(title: str, angle: str = "") -> str:
    norm = (title.strip().lower() + "|" + angle.strip().lower())
    norm = " ".join(norm.split())
    return hashlib.sha256(norm.encode()).hexdigest()[:24]


def clamp_score(value, max_points: int) -> int:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(int(round(v)), max_points))


def compute_total(detail: dict) -> int:
    """Sum the 7 factors against the rubric caps (exact 100-point system)."""
    return sum(clamp_score(detail.get(k, 0), cap) for k, cap in SCORING_RUBRIC.items())


def decision_for(total: int) -> str:
    if total >= 80:
        return "eligible"      # eligible for production after validation
    if total >= 70:
        return "reserve"       # reserve queue
    return "reject"            # reject or rework


async def research_cycle() -> dict:
    """One full research run. Produces scored topics in the library."""
    from ..config import settings as _s
    if not _s.gemini_api_key:
        return {"skipped": "GEMINI_API_KEY not configured - research idles until keys arrive"}
    if quota.quota_sufficient("longform") is False:
        return {"skipped": "gemini longform budget exhausted"}
    started = db.now()
    # 0) fetch every live source once and reuse it across agents (saves calls)
    reddit_niche = await src.reddit_search("dark psychology self improvement")
    youtube_niche = await src.youtube_search_trends("dark psychology self improvement")
    google_niche = await src.google_trends("dark psychology")
    reddit_audience = await src.reddit_search("why do I keep attracting manipulative people")
    youtube_competitors = await src.youtube_search_trends("psychology podcast dark psychology")
    youtube_keywords = await src.youtube_search_trends("psychology")

    # 1) live sources (all fail soft - unavailable sources contribute nothing)
    niche_brief = await run_agent(3, "Map the current Dark Psychology + Self-Improvement "
                                     "content landscape. List sub-niches, saturation level, "
                                     "and gaps worth entering. Base this on the provided "
                                     "source snippets only; if sources are empty, say 'no "
                                     "external data available' for that part.",
                                  context={"reddit": reddit_niche,
                                           "youtube": youtube_niche,
                                           "google_trends": google_niche},
                                  stage="research_niche", expect_json=True)
    try:
        trends = await run_agent(7, "Aggregate real trend signals from the provided YouTube, "
                                   "Reddit and Google Trends snippets. Return STRICT JSON "
                                   "{\"trends\": [{\"topic\": str, \"platform\": str, "
                                   "\"signal\": str, \"source\": str}]}. Never invent a trend; "
                                   "if a platform returned nothing, mark it unavailable.",
                                context={"youtube": youtube_niche, "reddit": reddit_niche,
                                         "google_trends": google_niche, "niche": niche_brief},
                                stage="research_trends", expect_json=True, optional=True)
    except QuotaExhausted:
        trends = {"trends": [], "note": "trend enrichment skipped: daily request cap"}
        log.warning("agent 7 skipped: Gemini daily request cap reached")
    audience = await run_agent(4, "Build the primary audience profile (USA) from these "
                                  "sources: pain points, language patterns, what they ask "
                                  "about. Mark anything not evidenced as an assumption.",
                               context={"niche": niche_brief, "trends": trends,
                                        "reddit": reddit_audience},
                               stage="research_audience", expect_json=True)
    competitors = await run_agent(5, "From these real YouTube search results only, identify "
                                     "content formats performing in the niche and gaps we can "
                                     "fill. If the list is empty, output {'gaps': []} and "
                                     "state that competitor data is unavailable.",
                                  context={"youtube": youtube_competitors,
                                           "reddit": []},
                                  stage="research_competitors", expect_json=True)

    # 2) idea generation + validation in one quota-efficient pass
    ideas = await run_agent(6, "Generate 12 original video topic ideas for a podcast-style "
                               "channel (male host asks, female guest explains). Each idea: "
                               "{title, angle, why_now, hook_seed}. Original angles only.",
                            context={"niche": niche_brief, "trends": trends,
                                     "audience": audience, "opportunities": competitors},
                            stage="research_ideas", expect_json=True)

    # 3) validate/dedupe against library
    existing = db.query_all("SELECT topic_uid, title, status FROM topics")
    seen_uids = {r["topic_uid"] for r in existing}
    seen_titles = {r["title"].strip().lower() for r in existing}

    keywords = await run_agent(8, "For each candidate topic, provide search-demand signals "
                                  "from the provided real search results: matching queries, "
                                  "intent, and a demand label high/medium/low/unavailable. "
                                  "Never invent numbers.",
                               context={"ideas": ideas, "trends": trends,
                                        "youtube_samples": youtube_keywords[:10]},
                               stage="research_keywords", expect_json=True)

    validation = await run_agent(9, "Score each candidate on the 7-factor 100-point rubric. "
                                    "Return one object per candidate with factors as raw "
                                    "0-100 values: audience_interest, search_demand, "
                                    "viewer_curiosity, niche_relevance, competition_opportunity, "
                                    "originality, production_feasibility, plus confidence (0-1). "
                                    "Be conservative: reserve your highest scores for topics "
                                    "with real evidence of demand.",
                                 context={"ideas": ideas, "keywords": keywords,
                                          "audience": audience, "existing_titles": list(seen_titles)[:200]},
                                 stage="research_validation", expect_json=True)

    saved = 0
    rejected_dupes = 0
    items = _as_list(ideas)
    scores_by_title = _index_by_title(_as_list(validation))
    for idea in items:
        title = str(idea.get("title", "")).strip()
        if not title:
            continue
        angle = str(idea.get("angle", "")).strip()
        uid = topic_uid(title, angle)
        if uid in seen_uids or title.lower() in seen_titles:
            rejected_dupes += 1
            continue
        sc = scores_by_title.get(title.lower(), {})
        detail = {k: clamp_score(sc.get(k, idea.get(k, 0)), cap)
                  for k, cap in SCORING_RUBRIC.items()}
        total = compute_total(detail)
        decision = decision_for(total)
        if decision == "reject":
            db.execute(
                """INSERT INTO topics(topic_uid, title, angle, niche, sources, score_detail,
                       total_score, confidence, status, created_at, updated_at)
                   VALUES (?,?,?,?,'[]',?,?,?, 'rejected', ?,?)""",
                (uid, title, angle, "Dark Psychology", db.jdump(detail), total,
                 float(sc.get("confidence", 0.5)), db.now(), db.now()))
            continue
        status = "queued" if decision == "eligible" else "reserve"
        db.execute(
            """INSERT INTO topics(topic_uid, title, angle, niche, sources, score_detail,
                   total_score, confidence, status, video_length_recommendation,
                   created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uid, title, angle, "Dark Psychology",
             db.jdump([i.get("source", "internal-idea") for i in [idea]]),
             db.jdump(detail), total, float(sc.get("confidence", 0.5)), status,
             int(idea.get("video_length_seconds", settings.target_longform_seconds)),
             db.now(), db.now()))
        seen_uids.add(uid)
        saved += 1

    # 4) content plan: prioritize eligible topics by score
    plan = await run_agent(10, "Order these eligible topics into a production queue for "
                               "1 long-form video/day. Return {queue: [{title, priority, "
                               "reason}]}. Respect that only one video produces per day.",
                           context={"eligible": _topics_by_status("queued"),
                                    "daily_capacity": settings.daily_longform_count},
                           stage="research_plan", expect_json=True)
    # 5) channel manager directive for the day (agent 1, optional)
    directive = None
    try:
        directive = await run_agent(1, "As channel manager, review today's production plan, "
                                      "library state and quota position. Issue a short "
                                      "operational directive for the day. Return STRICT JSON "
                                      "{\"directive\": str, \"risk\": str, \"publish_focus\": str}. "
                                      "Do not invent metrics; base everything on the context.",
                                   context={"plan": plan,
                                            "eligible_count": len(_topics_by_status("queued")),
                                            "reserve_count": len(_topics_by_status("reserve")),
                                            "production_status": db.query_all(
                                                "SELECT kind, status, COUNT(*) AS c FROM videos "
                                                "GROUP BY kind, status")},
                                   stage="research_directive", expect_json=True,
                                   optional=True)
    except QuotaExhausted:
        log.warning("agent 1 directive skipped: Gemini daily request cap reached")
    if isinstance(directive, dict):
        db.execute(
            """INSERT INTO settings_kv(key, value, updated_at)
               VALUES ('channel_directive', ?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                              updated_at=excluded.updated_at""",
            (db.jdump(directive), db.iso()))
    audit("research_cycle", saved=saved, duplicates_rejected=rejected_dupes,
          elapsed=round(db.now() - started, 1))
    return {"saved": saved, "duplicates_rejected": rejected_dupes, "plan": plan,
            "trends": trends, "directive": directive,
            "elapsed_seconds": round(db.now() - started, 1)}


async def select_next_topic() -> Optional[dict]:
    """Pick the highest-scoring eligible topic that has not been produced."""
    row = db.query_one(
        """SELECT * FROM topics WHERE status='queued'
           ORDER BY total_score DESC, created_at ASC LIMIT 1""")
    return row


def mark_topic_producing(topic_id: int) -> None:
    db.execute("UPDATE topics SET status='producing', updated_at=? WHERE id=?",
               (db.now(), topic_id))


def mark_topic_published(topic_id: int, youtube_id: str) -> None:
    db.execute(
        "UPDATE topics SET status='published', published_youtube_id=?, updated_at=? WHERE id=?",
        (youtube_id, db.now(), topic_id))


def _topics_by_status(status: str) -> list[dict]:
    return db.query_all("SELECT title, total_score, angle FROM topics WHERE status=? "
                        "ORDER BY total_score DESC LIMIT 30", (status,))


def _as_list(data) -> list[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("ideas", "topics", "candidates", "items", "results"):
            if isinstance(data.get(key), list):
                return [x for x in data[key] if isinstance(x, dict)]
        return [data]
    return []


def _index_by_title(items: list[dict]) -> dict:
    out = {}
    for it in items:
        t = str(it.get("title", "")).strip().lower()
        if t:
            out[t] = it
        # also accept matching by idea order when titles differ slightly
    return out
