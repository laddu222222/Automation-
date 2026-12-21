"""Publishing engine (spec section 13): gates -> upload -> verify -> record.

- Long-form target 3:00 AM IST from the ready queue (research runs
  independently and never delays publishing).
- Shorts publish only at explicitly configured times.
- Duplicate prevention, retries, status verification, quota monitoring.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import db, quota
from ..agents import log_direct
from ..config import settings
from ..logging_setup import log, audit
from ..alerts import notify
from ..providers import youtube as yt
from ..providers.gemini import ProviderError
from . import policy as policy_engine
from . import research as research_engine


async def _next_ready(kind: str) -> Optional[dict]:
    if kind == "longform":
        return db.query_one(
            """SELECT * FROM videos WHERE kind='longform' AND status='ready_to_publish'
               AND (scheduled_at IS NULL OR scheduled_at <= ?)
               ORDER BY created_at ASC LIMIT 1""", (db.now(),))
    # shorts require an explicit schedule - never assume times
    return db.query_one(
        """SELECT * FROM videos WHERE kind='short' AND status='ready_to_publish'
           AND scheduled_at IS NOT NULL AND scheduled_at <= ?
           ORDER BY scheduled_at ASC LIMIT 1""", (db.now(),))


async def publish_next(kind: str = "longform") -> dict:
    """Publish the next eligible video of the given kind (agent 38's job)."""
    if not (settings.youtube_client_id and settings.youtube_refresh_token):
        return {"skipped": "YouTube OAuth not configured - publishing idles until configured"}
    if not policy_engine.publishing_allowed():
        return {"skipped": "publishing paused (emergency stop or policy pause)"}
    if kind == "short":
        times = settings.shorts_publish_times
        if not times:
            return {"skipped": "no Shorts publishing times configured - "
                               "shorts remain queued until configured"}

    video = await _next_ready(kind)
    if not video:
        return {"skipped": f"no {kind} video ready"}

    vid = video["id"]
    # Agent 42 final gate right before upload (fresh verdict)
    gate = await policy_engine.publish_gate(vid)
    if not gate.get("approved"):
        if gate.get("pending_manual_approval"):
            return {"skipped": "pending manual approval", "video_id": vid}
        db.execute("UPDATE videos SET status='failed', stage='publish_blocked', error=?, "
                   "updated_at=? WHERE id=?",
                   (("; ".join(gate.get("issues", [])))[:900], db.now(), vid))
        await notify("warning", "PUBLISH_BLOCKED",
                     f"Video {vid} blocked at publish gate: "
                     + "; ".join(gate.get("issues", [])[:4]),
                     {"video_id": vid, "issues": gate.get("issues")})
        return {"blocked": True, "video_id": vid, "issues": gate.get("issues")}

    metadata = db.jload(video.get("metadata"), {}) or {}
    db.execute("UPDATE videos SET status='publishing', stage='upload', updated_at=? WHERE id=?",
               (db.now(), vid))

    try:
        result = await yt.upload_video(
            file_path=video["file_path"],
            title=metadata.get("title") or video.get("title") or "I'M PSYCHOLIC",
            description=metadata.get("description", ""),
            tags=metadata.get("tags", []),
            privacy="public",
            thumbnail_path=video.get("thumbnail_path"),
            self_disclosed_ai=True,
            idempotency_key=f"{kind}-{vid}",
        )
    except ProviderError as e:
        db.execute("UPDATE videos SET status='failed', stage='upload_failed', error=?, "
                   "updated_at=? WHERE id=?", (str(e)[:900], db.now(), vid))
        await notify("critical", "UPLOAD_FAILED",
                     f"{kind.title()} upload failed for video {vid}: {e}",
                     {"video_id": vid, "error": str(e)[:500]})
        raise  # lets the job queue retry only this stage

    if result.get("status") == "already_uploaded":
        yt_id = result["video_id"]
        log.info("video %s already uploaded as %s (dedupe)", vid, yt_id)
    else:
        yt_id = result["video_id"]
        # verification read-back before we call it Published
        try:
            verify = await yt.verify_upload(yt_id)
            if not verify.get("ok"):
                raise ProviderError(f"upload verification failed: {verify}", retryable=True)
        except ProviderError:
            db.execute("UPDATE videos SET status='publishing', stage='verifying', "
                       "error='verification pending', updated_at=? WHERE id=?",
                       (db.now(), vid))
            raise

    db.execute(
        """UPDATE videos SET status='published', stage='published', youtube_id=?,
               published_at=?, scheduled_at=COALESCE(scheduled_at, ?), error=NULL,
               updated_at=? WHERE id=?""",
        (yt_id, db.now(), db.now(), db.now(), vid))
    log_direct(38, "ok", f"uploaded video {vid} -> {yt_id}", video_id=vid)
    audit("published", video_id=vid, kind=kind, youtube_id=yt_id)

    # playlist (agent 40, best-effort)
    if kind == "longform":
        pl = await yt.ensure_playlist("I'M PSYCHOLIC · Dark Psychology & Self-Improvement",
                                      "Original 3D animated podcast sessions on psychology "
                                      "and self-improvement.")
        if pl:
            try:
                await yt.add_to_playlist(yt_id, pl)
                log_direct(40, "ok", f"added to playlist {pl}", video_id=vid)
            except ProviderError as e:
                log.warning("playlist add failed: %s", e)
        if video.get("topic_id"):
            research_engine.mark_topic_published(video["topic_id"], yt_id)
        # enqueue shorts extraction from THIS completed long-form (spec section 4)
        from ..queue import JobQueue
        JobQueue.enqueue("extract_shorts", {"video_id": vid},
                         dedupe_key=f"shorts-{vid}", priority=120)

    await notify("info", "PUBLISHED",
                 f"{kind.title()} published: '{metadata.get('title', '')[:70]}' -> "
                 f"https://youtu.be/{yt_id}",
                 {"video_id": vid, "youtube_id": yt_id, "kind": kind})
    return {"published": True, "video_id": vid, "youtube_id": yt_id}


async def schedule_shorts(long_video_id: int, shorts: list[dict]) -> None:
    """Agent 39 (Scheduling): assign Shorts to configured times only."""
    times = settings.shorts_publish_times
    if not times:
        log.info("shorts created but no publish times configured - they wait in queue")
        return
    from datetime import datetime, timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(ist)
    slot = 0
    for s in shorts:
        hhmm = times[slot % len(times)]
        slot += 1
        try:
            hh, mm = hhmm.split(":")
            target = now_ist.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
            if target <= now_ist:
                target = target + timedelta(days=1)
            ts = target.astimezone(timezone.utc).timestamp()
            db.execute("UPDATE videos SET scheduled_at=?, updated_at=? WHERE id=?",
                       (ts, db.now(), s["id"]))
            log_direct(39, "ok", f"short {s['id']} scheduled for {hhmm} IST",
                       video_id=s["id"])
        except Exception as e:  # noqa: BLE001
            log.warning("short scheduling failed for %s: %s", s["id"], e)
