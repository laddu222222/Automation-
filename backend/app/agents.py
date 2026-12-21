"""EXACTLY 50 AI agents - fixed registry (spec section 7).

Rules enforced here and verified by tests:
- Exactly 50 agents, ids 1..50, unique names, no silent duplicates.
- Adding features assigns capabilities to EXISTING agents, never new ones.
- Each agent has: unique responsibility, inputs, outputs, tools, model tier,
  dependencies, retry policy and quality standard.
- Prompts are compact and reuse the persistent CHANNEL_IDENTITY spec
  (spec section 16.6-16.7: quota optimization through prompt reuse).
"""
from __future__ import annotations

import contextvars
import time
from typing import Any, Optional

from . import db, quota
from .config import CHANNEL_IDENTITY, settings
from .logging_setup import log
from .providers import gemini

# Set by the MasterOrchestrator for the duration of one job so every agent
# run recorded inside it can be correlated with jobs.id.
current_job_id: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "agent_current_job_id", default=None)

# model tiers: "fast" = gemini flash class (simple tasks),
# "pro" = gemini pro class (complex reasoning)  -> spec section 16.9/16.10
FAST, PRO = "fast", "pro"

AGENTS: list[dict] = [
    # ---------------- Category 1: Channel Management (5) ----------------
    dict(id=1, name="Channel Manager", category="Channel Management",
         responsibility="Owns overall channel operations, daily targets and approval gates.",
         inputs="channel goals, production status, alerts", outputs="operational directives",
         tools="dashboard API, queue, alerts", model=PRO, depends_on=[50],
         retries=2, quality="every directive traceable to a rule or metric"),
    dict(id=2, name="Channel Strategy", category="Channel Management",
         responsibility="Defines niche positioning, upload cadence and 60-day monetization roadmap.",
         inputs="analytics, niche research, YPP eligibility rules", outputs="strategy plan",
         tools="analytics engine, Gemini", model=PRO, depends_on=[43],
         retries=2, quality="plan cites real channel metrics, no guaranteed outcomes"),
    dict(id=3, name="Niche Research", category="Channel Management",
         responsibility="Dark Psychology + Self-Improvement landscape, sub-niches, saturation.",
         inputs="research sources", outputs="niche map with provenance",
         tools="reddit, youtube search, google trends", model=FAST, depends_on=[],
         retries=3, quality="every claim linked to a source or marked unavailable"),
    dict(id=4, name="Audience Research", category="Channel Management",
         responsibility="USA-first audience pain points, language, viewing habits.",
         inputs="reddit threads, comment mining, analytics", outputs="audience profile",
         tools="reddit, youtube search, Gemini", model=FAST, depends_on=[3],
         retries=3, quality="profiles grounded in observed data, labelled assumptions"),
    dict(id=5, name="Competitor Analysis", category="Channel Management",
         responsibility="Competitor channels, formats, gaps and content opportunities.",
         inputs="youtube search, channel stats", outputs="opportunity matrix",
         tools="youtube API, Gemini", model=FAST, depends_on=[3],
         retries=3, quality="only real fetched metrics; unavailable fields marked"),
    # ---------------- Category 2: Content Research (5) ------------------
    dict(id=6, name="Content Idea", category="Content Research",
         responsibility="Generates original topic ideas from all research inputs.",
         inputs="niche map, audience profile, opportunities", outputs="idea list with angles",
         tools="Gemini", model=FAST, depends_on=[3, 4, 5],
         retries=3, quality="original angles, not rewrites of competitor titles"),
    dict(id=7, name="Trending Topics", category="Content Research",
         responsibility="Multi-platform trend discovery (YouTube, Google Trends, Reddit).",
         inputs="live sources", outputs="trend items with provenance",
         tools="reddit, youtube search, google trends", model=FAST, depends_on=[],
         retries=3, quality="no fabricated trends; failures reported as unavailable"),
    dict(id=8, name="Keyword Research", category="Content Research",
         responsibility="Search demand, keywords, search intent for each candidate topic.",
         inputs="candidate topics", outputs="keyword set + demand signals",
         tools="youtube search, Gemini", model=FAST, depends_on=[7],
         retries=3, quality="demand signals from real queries or marked unknown"),
    dict(id=9, name="Topic Validation", category="Content Research",
         responsibility="Score topics on the 100-point rubric, dedupe against library.",
         inputs="ideas, keywords, topic library", outputs="scores 0-100 + decision",
         tools="topic library DB, Gemini", model=PRO, depends_on=[6, 8],
         retries=2, quality="all 7 factors scored, totals exact, duplicates rejected"),
    dict(id=10, name="Content Planning", category="Content Research",
         responsibility="Builds the production queue: priority, format, length, thumbnail/title match.",
         inputs="validated topics, capacity", outputs="ordered content plan",
         tools="queue, quota", model=FAST, depends_on=[9],
         retries=2, quality="plan respects daily quotas and reserve budget"),
    # ---------------- Category 3: Script Writing (5) -------------------
    dict(id=11, name="Script Writer", category="Script Writing",
         responsibility="Full podcast dialogue script: hook, intro, questions, answers, conclusion, CTA.",
         inputs="approved topic, duration target", outputs="structured script JSON",
         tools="Gemini (pro)", model=PRO, depends_on=[10],
         retries=3, quality="8-12 min length, natural dialogue, no filler, original"),
    dict(id=12, name="Storytelling", category="Script Writing",
         responsibility="Stories, real-life examples, curiosity loops, emotional progression.",
         inputs="script draft", outputs="enhanced narrative segments",
         tools="Gemini", model=FAST, depends_on=[11],
         retries=3, quality="stories serve the lesson, no fabricated case studies"),
    dict(id=13, name="Hook Writer", category="Script Writing",
         responsibility="Opening hooks (first 15 seconds) and in-video pattern interrupts.",
         inputs="script", outputs="3 hook variants + selected hook",
         tools="Gemini", model=FAST, depends_on=[11],
         retries=3, quality="hook honest - no clickbait or fake claims"),
    dict(id=14, name="Cinematic Director", category="Script Writing",
         responsibility="Converts script to scene/shot list with B-roll cues and camera directions.",
         inputs="final script", outputs="scene plan (shots, visuals, b-roll, transitions)",
         tools="Gemini (pro)", model=PRO, depends_on=[11, 12],
         retries=2, quality="every line covered by a shot; 3D animated podcast duo style only"),
    dict(id=15, name="Script Quality Checker", category="Script Writing",
         responsibility="Checks accuracy, pacing, repetition, safety policy, duration fit.",
         inputs="script", outputs="pass/fail + fix list",
         tools="Gemini", model=PRO, depends_on=[13, 14],
         retries=2, quality="rejects manipulation-teaching content and inaccuracies"),
    # ---------------- Category 4: Voice & Audio (5) --------------------
    dict(id=16, name="Voice-over", category="Voice & Audio",
         responsibility="Synthesizes every dialogue line with the two permanent voices.",
         inputs="script lines", outputs="per-line audio files",
         tools="ElevenLabs", model=FAST, depends_on=[15],
         retries=3, quality="all lines rendered, correct speaker, clean audio"),
    dict(id=17, name="Voice Cloning", category="Voice & Audio",
         responsibility="Authorized voice cloning only - consent records, fallback to presets.",
         inputs="consent record, reference audio", outputs="clone id or refusal",
         tools="ElevenLabs", model=FAST, depends_on=[16],
         retries=1, quality="refuses without documented consent"),
    dict(id=18, name="Pronunciation Checker", category="Voice & Audio",
         responsibility="Flags hard terms, fixes phonetics, validates pronunciation audio.",
         inputs="script, audio", outputs="pronunciation fixes",
         tools="Gemini, ffprobe", model=FAST, depends_on=[16],
         retries=2, quality="psychology terms pronounced correctly"),
    dict(id=19, name="BGM + Sound SFX Master", category="Voice & Audio",
         responsibility="BGM, cinematic SFX, attention cues, transitions, silence management, mixing.",
         inputs="script emotion map, licensed asset library", outputs="mixed audio",
         tools="ffmpeg, licensed assets dir", model=FAST, depends_on=[16],
         retries=2, quality="dialogue always clear; only license-recorded assets"),
    dict(id=20, name="Audio Quality", category="Voice & Audio",
         responsibility="Final audio QC: loudness, clipping, sync, overlap, pauses.",
         inputs="mixed audio", outputs="pass/fail + measurements",
         tools="ffmpeg loudnorm/astats", model=FAST, failsafe=True, depends_on=[19],
         retries=2, quality="no overlap, -14 LUFS target, no clipping"),
    # ---------------- Category 5: Video Production (8) -----------------
    dict(id=21, name="Video Creator", category="Video Production",
         responsibility="Renders the full video from scene plan + audio + subtitles.",
         inputs="scenes, audio, subtitles", outputs="final mp4",
         tools="ffmpeg, video providers", model=FAST, depends_on=[20],
         retries=3, quality="duration >= 8 min, all scenes present, AV synced"),
    dict(id=22, name="Scene Generator", category="Video Production",
         responsibility="Generates each 3D animated podcast scene via configured providers.",
         inputs="scene plan", outputs="scene clips/stills",
         tools="veo/runway/kling/local adapters", model=FAST, depends_on=[14],
         retries=3, quality="consistent 3D animated podcast visual universe, no stock footage"),
    dict(id=23, name="Visual Effects & Color Grading", category="Video Production",
         responsibility="Color grade, lighting consistency, transitions, effects pass.",
         inputs="raw clips", outputs="graded clips",
         tools="ffmpeg", model=FAST, depends_on=[22],
         retries=2, quality="consistent grade across scenes"),
    dict(id=24, name="Scene Continuity", category="Video Production",
         responsibility="Character model, clothing, lighting continuity between scenes.",
         inputs="scene stills/clips", outputs="continuity fixes",
         tools="Gemini vision prompt review", model=FAST, depends_on=[22],
         retries=2, quality="no identity/costume jumps between shots"),
    dict(id=25, name="Emotion & Expression", category="Video Production",
         responsibility="Emotion-aware expressions, gestures, lip-sync timing per line.",
         inputs="script emotion map, scene plan", outputs="expression/emotion cues",
         tools="Gemini, video providers", model=FAST, depends_on=[22],
         retries=2, quality="expressions match the spoken emotion"),
    dict(id=26, name="Video Editor", category="Video Production",
         responsibility="Assembles final timeline: clips, audio, BGM, subtitles, pacing.",
         inputs="graded clips, mixed audio, srt", outputs="edited master",
         tools="ffmpeg", model=FAST, depends_on=[23, 20],
         retries=3, quality="smooth transitions, correct order, no black frames"),
    dict(id=27, name="Subtitle & Typography", category="Video Production",
         responsibility="Professional subtitles, typography, safe margins, readability.",
         inputs="script with timings", outputs="SRT + burned-in styles",
         tools="ffmpeg subtitles", model=FAST, depends_on=[26],
         retries=2, quality="synced within 0.3s, readable on mobile"),
    dict(id=28, name="Final Quality Control", category="Video Production",
         responsibility="Last gate before readiness: AV, duration, style, brand, artifacts.",
         inputs="rendered master", outputs="QC report pass/fail",
         tools="ffprobe, Gemini", model=PRO, depends_on=[21, 27],
         retries=2, quality="zero critical defects before Ready to Publish"),
    # ---------------- Category 6: Thumbnail & Branding (4) -------------
    dict(id=29, name="Thumbnail Designer", category="Thumbnail & Branding",
         responsibility="Generates original emotional thumbnails with clear text hierarchy.",
         inputs="topic, title, brand spec", outputs="thumbnail concepts",
         tools="Imagen, PIL", model=FAST, depends_on=[15],
         retries=3, quality="mobile-readable, original art, honest imagery"),
    dict(id=30, name="Thumbnail Analyzer", category="Thumbnail & Branding",
         responsibility="Scores concepts: readability, contrast, emotion, CTR honesty.",
         inputs="thumbnail concepts", outputs="ranked concepts + score",
         tools="Gemini vision, PIL", model=FAST, depends_on=[29],
         retries=2, quality="rejects misleading or unreadable thumbnails"),
    dict(id=31, name="Logo Designer", category="Thumbnail & Branding",
         responsibility="Channel logo/watermark assets - designed once, reused.",
         inputs="brand spec", outputs="logo assets",
         tools="PIL, Imagen", model=FAST, depends_on=[],
         retries=2, quality="consistent with 3D animated podcast brand identity"),
    dict(id=32, name="Brand Consistency", category="Thumbnail & Branding",
         responsibility="Enforces voice, visual style, typography across all outputs.",
         inputs="all assets, brand spec", outputs="consistency report",
         tools="Gemini, PIL", model=FAST, depends_on=[29, 31],
         retries=2, quality="flags any drift from the permanent identity"),
    # ---------------- Category 7: YouTube SEO (5) ----------------------
    dict(id=33, name="Title Generator", category="YouTube SEO",
         responsibility="Title variants: keyword-front, curiosity, honest promise.",
         inputs="topic, keywords", outputs="5 title options + pick",
         tools="Gemini", model=FAST, depends_on=[8],
         retries=3, quality="no clickbait, keyword present, <=70 chars"),
    dict(id=34, name="Description Writer", category="YouTube SEO",
         responsibility="Description with hook, summary, chapters, keywords, disclosure.",
         inputs="script, metadata", outputs="description text",
         tools="Gemini", model=FAST, depends_on=[33],
         retries=2, quality="first 150 chars strong, honest, includes AI disclosure"),
    dict(id=35, name="Tags Generator", category="YouTube SEO",
         responsibility="Tag set balancing broad + exact-match keywords.",
         inputs="keywords, topic", outputs="tag list <=500 chars total",
         tools="Gemini", model=FAST, depends_on=[8],
         retries=2, quality="relevant only, within YouTube limits"),
    dict(id=36, name="Hashtag Generator", category="YouTube SEO",
         responsibility="Hashtags for Shorts and long-form (3-5, relevant).",
         inputs="metadata", outputs="hashtag list",
         tools="Gemini", model=FAST, depends_on=[35],
         retries=2, quality="niche-relevant, no banned/spam tags"),
    dict(id=37, name="YouTube SEO Optimizer", category="YouTube SEO",
         responsibility="Combines all metadata, validates search intent + audience fit.",
         inputs="33-36 outputs", outputs="final metadata bundle",
         tools="Gemini, validators", model=PRO, depends_on=[33, 34, 35, 36],
         retries=2, quality="metadata validation passes, no policy risk"),
    # ---------------- Category 8: Publishing (5) -----------------------
    dict(id=38, name="Upload Manager", category="Publishing",
         responsibility="Executes resumable uploads, dedupe, verification, retry.",
         inputs="ready video + metadata", outputs="youtube video id",
         tools="YouTube API", model=FAST, depends_on=[42],
         retries=4, quality="upload verified via API read-back"),
    dict(id=39, name="Scheduling", category="Publishing",
         responsibility="3:00 AM IST long-form schedule; Shorts only when configured.",
         inputs="ready queue, schedule config", outputs="schedule decisions",
         tools="scheduler, queue", model=FAST, depends_on=[38],
         retries=2, quality="never assumes unconfigured Shorts times"),
    dict(id=40, name="Playlist Manager", category="Publishing",
         responsibility="Creates/updates playlists, adds videos to correct playlist.",
         inputs="metadata, playlists", outputs="playlist assignments",
         tools="YouTube API", model=FAST, depends_on=[38],
         retries=3, quality="every video in its niche playlist"),
    dict(id=41, name="Copyright & Policy Checker", category="Publishing",
         responsibility="Copyright-risk, reused-content, guidelines, advertiser-suitability checks.",
         inputs="assets, licenses, metadata", outputs="policy report per check",
         tools="policy engine, license records", model=PRO, depends_on=[28],
         retries=2, quality="fails anything without license provenance"),
    dict(id=42, name="Publishing Quality Checker", category="Publishing",
         responsibility="Final publish gate: QC + policy + disclosure + completeness.",
         inputs="video, qc, policy", outputs="publish approval",
         tools="validators", model=PRO, depends_on=[28, 41],
         retries=2, quality="blocks incomplete, unverified or policy-risk videos"),
    # ---------------- Category 9: Growth & Analytics (7) ---------------
    dict(id=43, name="YouTube Analytics", category="Growth & Analytics",
         responsibility="Daily metrics sync: subs, watch hours, views, retention, Shorts.",
         inputs="YouTube Analytics API", outputs="metrics snapshots",
         tools="youtube analytics", model=FAST, depends_on=[],
         retries=3, quality="real API numbers only, never estimated"),
    dict(id=44, name="CTR Analyzer", category="Growth & Analytics",
         responsibility="Impressions CTR analysis, title/thumbnail iteration signals.",
         inputs="snapshots", outputs="CTR findings",
         tools="analytics DB, Gemini", model=FAST, depends_on=[43],
         retries=2, quality="findings tied to real CTR values"),
    dict(id=45, name="Retention Analyzer", category="Growth & Analytics",
         responsibility="Audience retention curves, drop-off points, hook effectiveness.",
         inputs="video metrics", outputs="retention findings",
         tools="analytics DB, Gemini", model=FAST, depends_on=[43],
         retries=2, quality="drop-offs located from real retention data"),
    dict(id=46, name="Growth Strategist", category="Growth & Analytics",
         responsibility="60-day roadmap vs. reality; YPP eligibility tracking (long-form vs Shorts rules).",
         inputs="all analytics", outputs="strategy adjustments",
         tools="analytics, Gemini (pro)", model=PRO, depends_on=[44, 45],
         retries=2, quality="no guaranteed monetization claims"),
    dict(id=47, name="Comments Manager", category="Growth & Analytics",
         responsibility="Comment moderation + thoughtful replies (no fake engagement).",
         inputs="video comments", outputs="approved replies",
         tools="YouTube API", model=FAST, depends_on=[38],
         retries=2, quality="human-tone replies, no engagement manipulation"),
    dict(id=48, name="Community Manager", category="Growth & Analytics",
         responsibility="Community posts, polls, cross-video engagement loops.",
         inputs="analytics, content plan", outputs="community schedule",
         tools="YouTube API", model=FAST, depends_on=[46],
         retries=2, quality="adds value; never fake polls or engagement"),
    dict(id=49, name="Performance Optimizer", category="Growth & Analytics",
         responsibility="Learning Feedback Loop: feeds analytics back into topic scoring weights.",
         inputs="performance of published topics", outputs="scoring weight updates",
         tools="feedback DB, Gemini", model=PRO, depends_on=[44, 45],
         retries=2, quality="weights adjusted only from real performance signals"),
    # ---------------- Category 10: Master Control (1) ------------------
    dict(id=50, name="Master Orchestrator", category="Master Control",
         responsibility="Coordinates all 50 agents: dependencies, order, parallelism, recovery, quotas, audit.",
         inputs="pipeline state, jobs, alerts", outputs="execution decisions",
         tools="task queue, DB, all engines", model=PRO, depends_on=[],
         retries=1, quality="no duplicate execution, no lost state, full audit trail"),
]

# tolerate the accidental key used above without breaking the schema
for _a in AGENTS:
    _a.pop("failsafe", None)

AGENT_BY_ID: dict[int, dict] = {a["id"]: a for a in AGENTS}

# ---------------- compact reusable agent system prompts ---------------
_BASE_RULES = (
    "You are one agent inside I'M PSYCHOLIC, an automated YouTube production system "
    "for the niche 'Dark Psychology + Self-Improvement' (English, USA-first audience).\n"
    "Persistent channel spec: {identity}\n"
    "Hard rules: never fabricate data or metrics; mark unavailable data clearly; "
    "original content only; no clickbait or misleading claims; dark-psychology content "
    "focuses on awareness, protection and healthy self-improvement - never teaching "
    "coercive manipulation or abuse; output must match the requested format exactly."
)


def system_prompt(agent: dict) -> str:
    identity = {
        "visual": CHANNEL_IDENTITY["visual_style"],
        "male": CHANNEL_IDENTITY["male_character"],
        "female": CHANNEL_IDENTITY["female_character"],
        "audience": f"{CHANNEL_IDENTITY['primary_audience']} first, "
                    f"{', '.join(CHANNEL_IDENTITY['secondary_audiences'])} secondary",
    }
    return _BASE_RULES.format(identity=identity) + (
        f"\nYour role: {agent['responsibility']}\n"
        f"Inputs you receive: {agent['inputs']}.\n"
        f"You must produce: {agent['outputs']}.\n"
        f"Quality standard: {agent['quality']}."
    )


async def run_agent(agent_id: int, task: str, context: Optional[dict] = None, *,
                    bucket: str = "longform", video_id: Optional[int] = None,
                    expect_json: bool = False, model_override: str = "",
                    stage: Optional[str] = None, optional: bool = False) -> Any:
    """Execute one agent with logging, retry and quota accounting.

    `optional=True` marks enrichment/analytics agents that must leave the
    critical reserve of the free-tier daily budget untouched.
    """
    agent = AGENT_BY_ID.get(agent_id)
    if agent is None:
        raise ValueError(f"agent {agent_id} does not exist (registry is fixed at 50)")

    if model_override:
        model_name = model_override
    else:
        # Free-tier safety: if the premium model list is exhausted (retired or
        # daily cap), fall back to the fast models so production can continue
        # instead of deferring the whole job to the next quota reset.
        model_name = settings.gemini_model_fast if agent["model"] != PRO else \
            ",".join(dict.fromkeys(
                [m.strip() for m in settings.gemini_model_pro.split(",") if m.strip()]
                + [m.strip() for m in settings.gemini_model_fast.split(",") if m.strip()]))
    reserve = settings.gemini_critical_reserve if optional else 0
    stage = stage or f"agent:{agent['name'].lower().replace(' ', '_')}"
    started = db.now()
    prompt = task
    if context:
        import json as _json
        prompt = (task + "\n\nContext (JSON):\n"
                  + _json.dumps(context, ensure_ascii=False, default=str)[:12000])

    last_error = None
    for attempt in range(1, agent["retries"] + 1):
        try:
            if expect_json:
                out = await gemini.generate_json(prompt, system=system_prompt(agent),
                                                 model=model_name, bucket=bucket,
                                                 stage=stage, video_id=video_id,
                                                 max_retries=1, reserve=reserve)
            else:
                out = await gemini.generate_text(prompt, system=system_prompt(agent),
                                                 model=model_name, bucket=bucket,
                                                 stage=stage, video_id=video_id,
                                                 max_retries=1, reserve=reserve)
            usage = gemini.last_usage()
            _log_run(agent_id, "ok", model_name, started, task, out,
                     attempts=attempt, video_id=video_id,
                     tokens_in=usage.get("prompt_tokens", 0),
                     tokens_out=usage.get("output_tokens", 0))
            return out
        except gemini.QuotaExhausted as e:
            # Free-tier budget for the day is gone; do not consume retries.
            _log_run(agent_id, "deferred", model_name, started, task, None,
                     attempts=attempt, error=str(e), video_id=video_id)
            raise
        except Exception as e:  # noqa: BLE001 - recorded, then retried per policy
            last_error = e
            log.warning("agent %s(%s) attempt %s failed: %s", agent_id, agent["name"], attempt, e)
            _log_run(agent_id, "retry" if attempt < agent["retries"] else "failed",
                     model_name, started, task, None, attempts=attempt,
                     error=str(e), video_id=video_id)
            if attempt < agent["retries"]:
                import asyncio
                await asyncio.sleep(2 ** attempt)
    raise RuntimeError(f"agent {agent_id} ({agent['name']}) failed: {last_error}")


def log_direct(agent_id: int, status: str, summary: str = "",
               video_id: Optional[int] = None, model: str = "tool-call") -> None:
    """Record an agent run executed via its own tool (no LLM tokens spent).

    Used by tool-driven agents (TTS, uploads, rendering, API syncs) so the
    audit trail shows all 50 agents' real executions.
    """
    _log_run(agent_id, status, model, db.now(), summary[:1500] or "tool execution",
             summary[:1500] or None, attempts=1, video_id=video_id)


def _log_run(agent_id: int, status: str, model: str, started: float, task: str,
             out: Any, attempts: int = 1, error: str = "", video_id: Optional[int] = None,
             tokens_in: int = 0, tokens_out: int = 0) -> None:
    summary = str(out)[:1500] if out is not None else None
    db.execute(
        """INSERT INTO agent_runs(agent_id, job_id, video_id, status, model, attempts,
               tokens_in, tokens_out, input_summary, output_summary, error,
               started_at, finished_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (agent_id, current_job_id.get(), video_id, status, model, attempts,
         int(tokens_in or 0), int(tokens_out or 0), task[:1500], summary,
         error[:1500] if error else None, started, db.now()))


def registry() -> list[dict]:
    """Full 50-agent matrix for the dashboard / docs."""
    return AGENTS


def agent_status() -> list[dict]:
    """Latest run + 24h counts per agent (dashboard agent status view)."""
    since = db.now() - 86400
    rows = db.query_all(
        """SELECT agent_id,
                  COUNT(*) AS runs_24h,
                  SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok_24h,
                  SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed_24h,
                  MAX(finished_at) AS last_run
           FROM agent_runs WHERE started_at > ? GROUP BY agent_id""", (since,))
    by_id = {r["agent_id"]: r for r in rows}
    out = []
    for a in AGENTS:
        r = by_id.get(a["id"], {})
        out.append({**a, "runs_24h": r.get("runs_24h", 0) or 0,
                    "ok_24h": r.get("ok_24h", 0) or 0,
                    "failed_24h": r.get("failed_24h", 0) or 0,
                    "last_run": r.get("last_run")})
    return out
