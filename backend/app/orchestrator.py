"""Master Orchestrator stage handlers - the production DAG.

Chain (each stage enqueues the next, so a restart resumes mid-pipeline):
  research_cycle -> select_and_start -> produce_script -> produce_audio
  -> produce_video -> produce_thumbnail -> produce_seo -> final_gates
  -> extract_shorts
Scheduled separately: publish_long (03:00 IST), publish_shorts (configured),
analytics_sync, quota_review. Research never delays publishing.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from . import db, quota, agents
from .config import settings
from .logging_setup import log, audit
from .queue import JobQueue, handler
from .engines import (research as research_engine, script as script_engine,
                      voice as voice_engine, video as video_engine,
                      thumbnail as thumb_engine, seo as seo_engine,
                      shorts as shorts_engine, policy as policy_engine,
                      publish as publish_engine, analytics as analytics_engine)
from .alerts import notify


def _update_video(video_id: int, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE videos SET {cols}, updated_at=? WHERE id=?",
               [*fields.values(), db.now(), video_id])


# ------------------------- research & selection -----------------------
@handler("research_cycle")
async def h_research(payload: dict, job: dict):
    result = await research_engine.research_cycle()
    # chain: schedule topic selection (independent of publishing)
    JobQueue.enqueue("select_and_start", {}, dedupe_key="select-topic",
                     priority=90)
    return result


@handler("select_and_start")
async def h_select(payload: dict, job: dict):
    """Start production for the best eligible topic (1 long-form/day)."""
    paused = db.query_one("SELECT value FROM settings_kv WHERE key='production_paused'")
    if paused and paused["value"] == "1":
        return {"skipped": "production paused by operator (production_paused=1)"}
    if not quota.quota_sufficient("longform"):
        return {"skipped": "gemini longform budget exhausted"}
    today_started = db.query_one(
        """SELECT COUNT(*) AS c FROM videos
           WHERE kind='longform' AND created_at > ?""",
        (_day_start(),))
    if (today_started["c"] or 0) >= settings.daily_longform_count:
        return {"skipped": "daily long-form capacity reached"}
    in_progress = db.query_one(
        """SELECT COUNT(*) AS c FROM videos
           WHERE kind='longform' AND status NOT IN ('published','failed')""")
    if (in_progress["c"] or 0) >= settings.daily_longform_count + 1:
        return {"skipped": "production already in progress"}

    topic = await research_engine.select_next_topic()
    if not topic:
        return {"skipped": "no eligible topics - waiting for research"}
    research_engine.mark_topic_producing(topic["id"])
    video_id = db.execute(
        """INSERT INTO videos(kind, topic_id, status, stage, title, created_at, updated_at)
           VALUES ('longform', ?, 'pending', 'script', ?, ?, ?)""",
        (topic["id"], topic["title"], db.now(), db.now()))
    JobQueue.enqueue("produce_script", {"video_id": video_id, "topic_id": topic["id"]},
                     dedupe_key=f"script-{video_id}", video_id=video_id, priority=80)
    audit("production_started", video_id=video_id, topic=topic["title"],
          score=topic["total_score"])
    return {"video_id": video_id, "topic": topic["title"], "score": topic["total_score"]}


def _day_start() -> float:
    from datetime import datetime, timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))
    d = datetime.now(ist).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.astimezone(timezone.utc).timestamp()


# --------------------------- production chain -------------------------
@handler("produce_script")
async def h_script(payload: dict, job: dict):
    video_id = payload["video_id"]
    topic = db.query_one("SELECT * FROM topics WHERE id=?", (payload["topic_id"],))
    if not topic:
        raise RuntimeError(f"topic {payload['topic_id']} missing")
    _update_video(video_id, status="researching", stage="script")
    script = await script_engine.generate_script(topic, video_id)
    _update_video(video_id, status="script_ready", stage="audio",
                  script=db.jdump(script))
    JobQueue.enqueue("produce_audio", {"video_id": video_id},
                     dedupe_key=f"audio-{video_id}", video_id=video_id, priority=80)
    return {"segments": len(script["segments"]), "est_seconds": script["estimated_seconds"]}


@handler("produce_audio")
async def h_audio(payload: dict, job: dict):
    video_id = payload["video_id"]
    video = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    script = db.jload(video["script"], {})
    if not script:
        raise RuntimeError(f"video {video_id} has no script")
    _update_video(video_id, status="producing", stage="voice")

    script = await voice_engine.apply_pronunciation(script, video_id)
    audio_dir = settings.storage_dir / "audio" / str(video_id)
    line_paths = await voice_engine.synthesize_lines(script, video_id, audio_dir)
    mixed, durations = await voice_engine.build_final_audio(video_id, line_paths, script)
    await voice_engine.audio_quality_check(video_id, line_paths)

    script["line_durations"] = durations
    _update_video(video_id, script=db.jdump(script))
    JobQueue.enqueue("produce_video", {"video_id": video_id, "audio_path": mixed},
                     dedupe_key=f"video-{video_id}", video_id=video_id, priority=80)
    return {"lines": len(line_paths), "voice_seconds": round(sum(durations), 1)}


@handler("produce_video")
async def h_video(payload: dict, job: dict):
    video_id = payload["video_id"]
    video = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    script = db.jload(video["script"], {})
    _update_video(video_id, status="producing", stage="scenes")

    scenes = await video_engine.refine_scene_prompts(script, video_id)
    clip_map = await video_engine.generate_scenes(script, video_id, scenes)
    graded = await video_engine.color_grade(clip_map, video_id)

    _update_video(video_id, status="rendering", stage="assembly")
    line_paths = sorted(str(p) for p in
                        (settings.storage_dir / "audio" / str(video_id)).glob("line_*.mp3"))
    durations = script.get("line_durations") or []
    master = await video_engine.assemble(script, graded, line_paths, durations, video_id)
    master = await video_engine.apply_bgm(master, video_id)

    srt = await video_engine.build_subtitles(script, durations, video_id)
    _update_video(video_id, status="quality_check", stage="subtitles")
    final = await video_engine.burn_subtitles(master, srt, video_id)

    qc = await video_engine.final_qc(final, srt, video_id)
    if not qc["pass"]:
        _update_video(video_id, status="failed", stage="qc", error="; ".join(qc["issues"])[:900])
        raise RuntimeError(f"final QC failed: {qc['issues']}")
    _update_video(video_id, file_path=final, duration_seconds=int(qc["measurements"]["duration_seconds"]),
                  qc_report=db.jdump(qc), status="producing", stage="thumbnail")
    JobQueue.enqueue("produce_thumbnail", {"video_id": video_id},
                     dedupe_key=f"thumb-{video_id}", video_id=video_id, priority=80)
    return qc


@handler("produce_thumbnail")
async def h_thumb(payload: dict, job: dict):
    video_id = payload["video_id"]
    video = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    title = (db.jload(video["metadata"], {}) or {}).get("title") or video["title"] or ""
    out_dir = settings.storage_dir / "thumbnails"
    path, concepts = await thumb_engine.generate_thumbnail(
        title or "I'M PSYCHOLIC", video["title"] or "", video_id, out_dir)
    brand = await thumb_engine.brand_check(video_id, path)
    qc = db.jload(video.get("qc_report"), {}) or {}
    qc["thumbnail_concepts"] = concepts
    qc["brand"] = brand
    _update_video(video_id, thumbnail_path=path, qc_report=db.jdump(qc), stage="seo")
    JobQueue.enqueue("produce_seo", {"video_id": video_id},
                     dedupe_key=f"seo-{video_id}", video_id=video_id, priority=80)
    return {"thumbnail": path, "brand": brand}


@handler("produce_seo")
async def h_seo(payload: dict, job: dict):
    video_id = payload["video_id"]
    video = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    script = db.jload(video["script"], {})
    keywords = [w for w in (video["title"] or "").split() if len(w) > 3][:10]
    metadata = await seo_engine.generate_metadata(
        title_hint=video["title"] or "Dark Psychology", script=script,
        keywords=keywords, video_id=video_id, kind="longform")
    _update_video(video_id, metadata=db.jdump(metadata), stage="gates")
    JobQueue.enqueue("final_gates", {"video_id": video_id},
                     dedupe_key=f"gates-{video_id}", video_id=video_id, priority=70)
    return {"title": metadata["title"], "seo_pass": metadata.get("seo_pass")}


@handler("final_gates")
async def h_gates(payload: dict, job: dict):
    """QC + policy + publish approval -> Ready to Publish."""
    video_id = payload["video_id"]
    gate = await policy_engine.publish_gate(video_id)
    if gate.get("approved"):
        _update_video(video_id, status="ready_to_publish", stage="ready", error=None)
        await notify("info", "READY_TO_PUBLISH",
                     f"Video {video_id} passed all gates and is queued for the "
                     f"3:00 AM IST publishing slot.", {"video_id": video_id})
        # shorts are extracted after gates pass (from this long-form only)
        video = db.query_one("SELECT kind FROM videos WHERE id=?", (video_id,))
        if video and video.get("kind") == "longform":
            JobQueue.enqueue("extract_shorts", {"video_id": video_id},
                             dedupe_key=f"shorts-{video_id}", priority=110)
        return {"approved": True}
    if gate.get("pending_manual_approval"):
        _update_video(video_id, status="ready_to_publish", stage="awaiting_approval")
        return {"pending_manual_approval": True}
    _update_video(video_id, status="failed", stage="gates",
                  error="; ".join(gate.get("issues", []))[:900])
    await notify("warning", "GATES_FAILED",
                 f"Video {video_id} failed gates: " + "; ".join(gate.get("issues", [])[:4]),
                 {"video_id": video_id, "issues": gate.get("issues")})
    return {"approved": False, "issues": gate.get("issues")}


@handler("extract_shorts")
async def h_shorts(payload: dict, job: dict):
    video_id = payload["video_id"]
    video = db.query_one("SELECT * FROM videos WHERE id=? AND kind='longform'", (video_id,))
    if not video or not video.get("file_path"):
        raise RuntimeError("long-form video file not ready for shorts extraction")
    if video.get("status") not in ("ready_to_publish", "publishing", "published"):
        return {"skipped": f"long-form status {video.get('status')} not yet eligible"}
    shorts = await shorts_engine.extract_shorts(video)
    for s in shorts:
        gate = await policy_engine.publish_gate(s["id"])
        if gate.get("approved"):
            _update_video(s["id"], status="ready_to_publish", stage="ready")
        else:
            _update_video(s["id"], status="failed", stage="shorts_gates",
                          error="; ".join(gate.get("issues", []))[:900])
    await publish_engine.schedule_shorts(video_id, shorts)
    return {"shorts": shorts}


# --------------------------- scheduled jobs ---------------------------
@handler("publish_long")
async def h_publish_long(payload: dict, job: dict):
    return await publish_engine.publish_next("longform")


@handler("publish_shorts")
async def h_publish_shorts(payload: dict, job: dict):
    # publishes at most one short per scheduled firing (queue drains over slots)
    return await publish_engine.publish_next("short")


@handler("analytics_sync")
async def h_analytics(payload: dict, job: dict):
    from .config import settings as _s
    if not (_s.youtube_client_id and _s.youtube_refresh_token):
        return {"skipped": "YouTube OAuth not configured - analytics idles until configured"}
    try:
        return await analytics_engine.sync()
    except Exception as e:  # noqa: BLE001 - alert, don't kill the day
        await notify("warning", "ANALYTICS_FAILED", f"Analytics sync failed: {e}", {})
        raise


@handler("quota_review")
async def h_quota(payload: dict, job: dict):
    return await quota.review()


@handler("db_backup")
async def h_backup(payload: dict, job: dict):
    """Daily online DB backup (retains the newest 7 files)."""
    path = db.backup(keep=7)
    audit("db_backup", path=path)
    log.info("database backup written: %s", path)
    return {"backup": path}
