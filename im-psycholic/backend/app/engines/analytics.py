"""Growth & analytics engine (spec section 15) + Learning Feedback Loop.

Real YouTube numbers only. YPP eligibility distinguishes long-form
watch-hours from Shorts Feed requirements. Never generates fake engagement.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from .. import db
from ..agents import run_agent, log_direct
from ..logging_setup import log, audit
from ..alerts import notify
from ..providers import youtube as yt

# Current official YPP thresholds (configurable if YouTube changes them)
YPP = {"subs_required": 1000,
       "watch_hours_required": 4000,       # valid public watch hours / 12 months
       "shorts_views_required": 10_000_000}  # valid public Shorts views / 90 days


def _program_start() -> datetime:
    """Program start, derived from persisted state (never hard-coded)."""
    try:
        row = db.query_one("SELECT value FROM settings_kv WHERE key='program_start'")
        if row and row.get("value"):
            start = datetime.fromisoformat(row["value"])
            return start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        earliest = None
        for table in ("videos", "topics", "agent_runs"):
            try:
                r = db.query_one(f"SELECT MIN(created_at) AS t FROM {table}")
                t = (r or {}).get("t")
            except Exception:  # noqa: BLE001 - table may not exist yet
                t = None
            if t and (earliest is None or t < earliest):
                earliest = t
        start_ts = earliest or db.now()
        start = datetime.fromtimestamp(start_ts, tz=timezone.utc)
        db.execute(
            """INSERT INTO settings_kv(key, value, updated_at) VALUES ('program_start', ?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
            (start.isoformat(), db.iso()))
        return start
    except Exception:  # noqa: BLE001 - analytics must not fail on bookkeeping
        return datetime.now(timezone.utc)


def days_until(now: Optional[datetime] = None) -> int:
    start = _program_start()
    now = now or datetime.now(timezone.utc)
    return max(0, 60 - (now - start).days)


def _cadence_open(key: str, seconds: float) -> bool:
    try:
        row = db.query_one("SELECT value FROM settings_kv WHERE key=?", (key,))
        last = float(row["value"]) if row and row.get("value") else 0.0
    except Exception:  # noqa: BLE001
        last = 0.0
    return (db.now() - last) >= seconds


def _mark_cadence(key: str) -> None:
    try:
        db.execute(
            """INSERT INTO settings_kv(key, value, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                              updated_at=excluded.updated_at""",
            (key, str(db.now()), db.iso()))
    except Exception:  # noqa: BLE001
        pass


async def sync() -> dict:
    """Daily metrics sync (agent 43) + analysis agents 44/45/46/49."""
    ch = await yt.channel_statistics()
    stats = ch.get("statistics", {})
    snapshot = {
        "subscribers": int(stats.get("subscriberCount", 0)),
        "total_views": int(stats.get("viewCount", 0)),
        "total_videos": int(stats.get("videoCount", 0)),
        "watch_hours_estimate": None,   # filled from Analytics API below
        "shorts_views": None,
        "policy_status": "unknown",     # API does not expose strikes; manual/limited
    }
    try:
        report = await yt.analytics_report(
            "views,estimatedMinutesWatched,subscribersGained",
            start_date=(datetime.now(timezone.utc) - timedelta(days=28)).strftime("%Y-%m-%d"),
            end_date=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        cols, rows = report["columns"], report["rows"]
        totals = {c: sum(r[i] for r in rows) for i, c in enumerate(cols) if i < len(cols)}
        snapshot["watch_hours_estimate"] = round(totals.get("estimatedMinutesWatched", 0) / 60, 1)
        snapshot["views_28d"] = int(totals.get("views", 0))
        snapshot["subs_gained_28d"] = int(totals.get("subscribersGained", 0))
    except Exception as e:  # noqa: BLE001 - analytics availability varies
        log.info("youtube analytics report unavailable: %s", e)

    # per-video metrics for retention/CTR analysis
    try:
        recent = await yt.most_recent_channel_videos(15)
        per_video = []
        for rv in recent:
            d = await yt.video_details(rv["video_id"])
            st = d.get("statistics", {})
            sn = d.get("snippet", {})
            per_video.append({
                "video_id": rv["video_id"], "title": rv["title"],
                "views": int(st.get("viewCount", 0)),
                "likes": int(st.get("likeCount", 0)),
                "comments": int(st.get("commentCount", 0)),
                "published_at": sn.get("publishedAt", ""),
            })
            # CTR / retention come from Analytics API per-video when available
            try:
                vr = await yt.analytics_report(
                    "impressions,clickThroughRate,averageViewDuration,averageViewPercentage",
                    filters=f"video=={rv['video_id']}",
                    start_date=(datetime.now(timezone.utc) - timedelta(days=28)).strftime("%Y-%m-%d"),
                    end_date=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
                if vr["rows"]:
                    r = vr["rows"][0]
                    per_video[-1]["impressions"] = int(r[0])
                    per_video[-1]["ctr_percent"] = float(r[1])
                    per_video[-1]["avg_view_duration_s"] = float(r[2])
                    per_video[-1]["avg_view_percent"] = float(r[3])
            except Exception:
                per_video[-1].setdefault("ctr_percent", None)
        snapshot["videos"] = per_video
    except Exception as e:  # noqa: BLE001
        log.info("per-video metrics unavailable: %s", e)
        snapshot["videos"] = []

    db.execute(
        "INSERT INTO analytics_snapshots(captured_at, scope, youtube_video_id, metrics) "
        "VALUES (?, 'channel', NULL, ?)",
        (db.now(), db.jdump(snapshot)))
    log_direct(43, "ok", f"snapshot: {snapshot['subscribers']} subs, "
                         f"{snapshot.get('total_views')} views", )

    # YPP eligibility (real thresholds, both paths distinguished)
    subs = snapshot["subscribers"]
    wh = snapshot.get("watch_hours_estimate") or 0
    shorts_ok = None
    try:
        sr = await yt.analytics_report(
            "views",
            start_date=(datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d"),
            end_date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            filters="insight==SHORTS")
        if sr["rows"]:
            shorts_ok = int(sr["rows"][0][0])
            snapshot["shorts_views_90d"] = shorts_ok
    except Exception:
        pass
    ypp = {
        "subs": subs,
        "subs_met": subs >= YPP["subs_required"],
        "watch_hours": wh,
        "watch_hours_met": wh >= YPP["watch_hours_required"],
        "shorts_views_90d": shorts_ok,
        "shorts_path_met": bool(shorts_ok and shorts_ok >= YPP["shorts_views_required"]),
        "eligible": (subs >= YPP["subs_required"] and
                     (wh >= YPP["watch_hours_required"] or
                      bool(shorts_ok and shorts_ok >= YPP["shorts_views_required"]))),
        "days_left_in_target": days_until(),
        "note": "Targets are tracked against official YPP rules; eligibility is never "
                "guaranteed and YouTube may change requirements.",
    }
    snapshot["ypp"] = ypp

    # analysis agents
    try:
        ctr_findings = await run_agent(44,
            "Analyze CTR signals from these real metrics. Identify weak and strong "
            "performers and concrete title/thumbnail iteration directions. "
            "Return STRICT JSON {\"findings\": [str], \"actions\": [str]}.",
            context={"videos": snapshot.get("videos", [])},
            bucket="longform", optional=True, stage="analytics_ctr", expect_json=True)
        ret_findings = await run_agent(45,
            "Analyze retention/average-view signals. Locate likely drop-off causes and "
            "hook effectiveness. Return STRICT JSON {\"findings\": [str], "
            "\"actions\": [str]}.",
            context={"videos": snapshot.get("videos", [])},
            bucket="longform", optional=True, stage="analytics_retention", expect_json=True)
        strategy = await run_agent(46,
            "Given channel metrics and the 60-day monetization target (never guarantee "
            "outcomes), recommend strategy adjustments for the next 7 days. "
            "Return STRICT JSON {\"findings\": [str], \"actions\": [str], "
            "\"priority_topic_angle\": str}.",
            context={"snapshot": {k: v for k, v in snapshot.items() if k != "videos"},
                     "ypp": ypp, "top_topics": db.query_all(
                         "SELECT title, total_score FROM topics WHERE status IN "
                         "('queued','reserve') ORDER BY total_score DESC LIMIT 10")},
            bucket="longform", optional=True, stage="analytics_strategy", expect_json=True)
    except Exception as e:  # noqa: BLE001 - analysis must not break sync
        log.warning("analytics analysis agents failed: %s", e)
        ctr_findings = ret_findings = strategy = None

    # Learning Feedback Loop (agent 49): performance -> topic priority weights
    try:
        weights = await run_agent(49,
            "Adjust topic-selection priority weights from real performance: given published "
            "video performance and the topic library, output STRICT JSON "
            "{\"weights\": {\"topic_title_substring\": multiplier 0.5-1.5}} - only include "
            "entries you can justify from the data.",
            context={"published": [v for v in snapshot.get("videos", [])],
                     "library": db.query_all(
                         "SELECT title, total_score, status FROM topics "
                         "WHERE status IN ('published','queued','reserve') LIMIT 40")},
            bucket="longform", optional=True, stage="analytics_feedback", expect_json=True)
        if isinstance(weights, dict) and weights.get("weights"):
            db.execute(
                """INSERT INTO settings_kv(key, value, updated_at)
                   VALUES ('feedback_weights', ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (db.jdump(weights["weights"]), db.iso()))
    except Exception as e:  # noqa: BLE001
        log.warning("feedback loop failed: %s", e)
        weights = None

    # record feedback events for the durable history
    for v in snapshot.get("videos", []):
        if v.get("views") is not None:
            db.execute(
                "INSERT INTO feedback_events(youtube_video_id, signal, value, note, created_at) "
                "VALUES (?,?,?,?,?)",
                (v["video_id"], "views", float(v["views"]), v.get("title", "")[:200], db.now()))

    # Agent 2: 60-day channel roadmap, refreshed weekly (never guarantees outcomes)
    roadmap = None
    if _cadence_open("strategy_roadmap_at", 7 * 86400):
        try:
            roadmap = await run_agent(2,
                "Review the channel's real metrics and YPP position. Produce a 7-day "
                "operational plan toward the 60-day monetization target. Never promise "
                "or guarantee monetization. Return STRICT JSON {\"positioning\": str, "
                "\"cadence\": str, \"actions_7d\": [str], \"risks\": [str]}.",
                context={"snapshot": {k: v for k, v in snapshot.items() if k != "videos"},
                         "ypp": ypp, "strategy": strategy},
                bucket="longform", optional=True, stage="analytics_roadmap", expect_json=True)
            if isinstance(roadmap, dict):
                db.execute(
                    """INSERT INTO settings_kv(key, value, updated_at)
                       VALUES ('strategy_roadmap', ?, ?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                                      updated_at=excluded.updated_at""",
                    (db.jdump(roadmap), db.iso()))
                _mark_cadence("strategy_roadmap_at")
        except Exception as e:  # noqa: BLE001 - roadmap must not break sync
            log.warning("channel strategy agent failed: %s", e)
            roadmap = None

    # Agent 47: triage real comments into moderation/sentiment suggestions (read-only)
    comments_review = None
    if _cadence_open("comments_review_at", 6 * 3600):
        try:
            threads: list[dict] = []
            for rv in (snapshot.get("videos") or [])[:5]:
                try:
                    threads.extend(await yt.comment_threads(rv["video_id"], limit=20))
                except Exception as e:  # noqa: BLE001 - comments may be disabled
                    log.info("comments unavailable for %s: %s", rv.get("video_id"), e)
            if threads:
                comments_review = await run_agent(47,
                    "Triage these real audience comments. Classify sentiment, flag "
                    "moderation risks (spam, harassment, misinformation, self-harm) and "
                    "draft short, respectful, non-promotional suggested replies for the "
                    "genuine questions. Do NOT post anything. Return STRICT JSON "
                    "{\"summary\": str, \"moderation_flags\": [{\"comment_id\": str, "
                    "\"risk\": str, \"reason\": str}], \"suggested_replies\": [{\"comment_id\": "
                    "str, \"reply\": str}], \"themes\": [str]}.",
                    context={"comments": threads[:60]},
                    bucket="longform", optional=True, stage="analytics_comments", expect_json=True)
                if isinstance(comments_review, dict):
                    db.execute(
                        """INSERT INTO settings_kv(key, value, updated_at)
                           VALUES ('comments_review', ?, ?)
                           ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                                          updated_at=excluded.updated_at""",
                        (db.jdump(comments_review), db.iso()))
                    _mark_cadence("comments_review_at")
                log_direct(47, "ok", f"triaged {len(threads)} comments (no auto-posting)",
                           model="tool-call+llm")
            else:
                log_direct(47, "ok", "no comments available to triage", model="tool-call")
        except Exception as e:  # noqa: BLE001
            log.warning("comments manager failed: %s", e)
            comments_review = None

    # Agent 48: weekly community engagement plan (YouTube has no public post API,
    # so this is a human-actionable draft stored for the operator - never auto-posted)
    community_plan = None
    if _cadence_open("community_plan_at", 7 * 86400):
        try:
            community_plan = await run_agent(48,
                "Draft a weekly community engagement plan for this channel from real "
                "metrics and comment themes. Suggest community post copy, pinned-comment "
                "ideas and poll questions that deepen discussion without fake engagement. "
                "Return STRICT JSON {\"community_post\": str, \"poll\": str, "
                "\"engagement_actions\": [str]}.",
                context={"snapshot": {k: v for k, v in snapshot.items() if k != "videos"},
                         "comments_review": comments_review},
                bucket="longform", optional=True, stage="analytics_community", expect_json=True)
            if isinstance(community_plan, dict):
                db.execute(
                    """INSERT INTO settings_kv(key, value, updated_at)
                       VALUES ('community_plan', ?, ?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                                      updated_at=excluded.updated_at""",
                    (db.jdump(community_plan), db.iso()))
                _mark_cadence("community_plan_at")
        except Exception as e:  # noqa: BLE001
            log.warning("community manager failed: %s", e)
            community_plan = None

    if ypp["eligible"]:
        await notify("info", "YPP_ELIGIBLE",
                     "Channel now meets the numeric YPP thresholds (subject to YouTube "
                     "review and policy requirements).", ypp)
    audit("analytics_sync", subscribers=subs, watch_hours=wh, ypp=ypp["eligible"])
    return {"snapshot": snapshot, "ypp": ypp,
            "ctr": ctr_findings, "retention": ret_findings, "strategy": strategy,
            "roadmap": roadmap, "comments_review": comments_review,
            "community_plan": community_plan, "weights": weights}
