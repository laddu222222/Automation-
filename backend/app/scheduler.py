"""Scheduler: IST cron-like triggers with per-day firing markers (durable).

Fires enqueue persistent jobs - if the app restarts before the trigger time,
the schedule still fires later the same day; if it restarts after, the job
is already durable in the queue.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import db
from .config import settings
from .logging_setup import log, audit
from .queue import JobQueue


def _ist_now() -> datetime:
    try:
        tz = ZoneInfo(settings.schedule_tz)
    except Exception:
        tz = timezone(timedelta(hours=5, minutes=30))
    return datetime.now(tz)


def _fired_marker(name: str, day_key: str, slot: str = "") -> str:
    return f"fired:{name}:{day_key}:{slot}"


def _already_fired(name: str, day_key: str, slot: str = "") -> bool:
    row = db.query_one("SELECT value FROM settings_kv WHERE key=?",
                       (_fired_marker(name, day_key, slot),))
    return bool(row and row["value"] == "1")


def _mark_fired(name: str, day_key: str, slot: str = "") -> None:
    key = _fired_marker(name, day_key, slot)
    db.execute(
        """INSERT INTO settings_kv(key, value, updated_at) VALUES (?, '1', ?)
           ON CONFLICT(key) DO UPDATE SET value='1', updated_at=excluded.updated_at""",
        (key, db.iso()))


def _parse_hhmm(value: str) -> tuple[int, int]:
    try:
        hh, mm = value.strip().split(":")
        return int(hh), int(mm)
    except Exception:
        return 3, 0


def _due(name: str, hhmm: str, now: datetime, slot: str = "") -> bool:
    """True when today's trigger time has passed and hasn't fired yet.

    Shorts pass their own ``slot`` so each configured time has its own
    durable marker (the generic schedules share the empty slot).
    """
    day_key = now.strftime("%Y-%m-%d")
    if _already_fired(name, day_key, slot):
        return False
    hh, mm = _parse_hhmm(hhmm)
    trigger = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return now >= trigger


def _enqueue_once(job_type: str, payload: dict, *, priority: int,
                  dedupe_key: str, name: str, day_key: str,
                  slot: str = "") -> bool:
    """Enqueue a scheduled job and record the slot as fired.

    A dedupe hit normally means an identical job already exists. Without
    recording the slot, the scheduler would retry the same enqueue on every
    tick (and spam the log) until midnight. Wait for a successful enqueue, an
    existing queued/running/done job, or revive a dead one.
    """
    jid = JobQueue.enqueue(job_type, payload, priority=priority,
                           dedupe_key=dedupe_key)
    if jid:
        _mark_fired(name, day_key, slot)
        return True
    existing = db.query_one(
        "SELECT id, status FROM jobs WHERE dedupe_key=? ORDER BY id DESC LIMIT 1",
        (dedupe_key,))
    if existing and existing["status"] in ("queued", "running", "done"):
        _mark_fired(name, day_key, slot)
        return False
    if existing and existing["status"] in ("dead", "cancelled"):
        if JobQueue.retry(int(existing["id"])):
            _mark_fired(name, day_key, slot)
            log.info("scheduled job %s revived (was %s)", dedupe_key,
                     existing["status"])
        return False
    return False


async def tick() -> list[str]:
    """Evaluate all schedules once. Returns list of jobs enqueued."""
    now = _ist_now()
    day_key = now.strftime("%Y-%m-%d")
    enqueued: list[str] = []

    schedules = [
        ("research", settings.research_time, "research_cycle", 95),
        ("publish_long", settings.publish_time, "publish_long", 10),  # highest priority
        ("analytics", settings.analytics_time, "analytics_sync", 60),
        ("maintenance", settings.maintenance_time, "db_backup", 250),
    ]
    for name, hhmm, job_type, prio in schedules:
        if _due(name, hhmm, now):
            dedupe_key = f"{job_type}-{day_key}"
            if _enqueue_once(job_type, {}, priority=prio, dedupe_key=dedupe_key,
                             name=name, day_key=day_key):
                enqueued.append(job_type)
                audit("schedule_fire", schedule=name, job=job_type,
                      at=now.isoformat())

    # Shorts: only explicitly configured times (never assumed)
    for slot in settings.shorts_publish_times:
        if _due("publish_shorts", slot, now, slot=slot):
            dedupe_key = f"publish_shorts-{day_key}-{slot}"
            if _enqueue_once("publish_shorts", {}, priority=30,
                             dedupe_key=dedupe_key, name="publish_shorts",
                             day_key=day_key, slot=slot):
                enqueued.append("publish_shorts")
                audit("schedule_fire", schedule=f"shorts:{slot}",
                      at=now.isoformat())

    # hourly quota protection review
    hour_key = now.strftime("%Y-%m-%dT%H")
    if not _already_fired("quota_review", hour_key):
        jid = JobQueue.enqueue("quota_review", {}, priority=200,
                               dedupe_key=f"quota_review-{hour_key}")
        if jid:
            _mark_fired("quota_review", hour_key)
            enqueued.append("quota_review")

    # pipeline kick every 6h: keeps production moving (capacity-checked inside)
    kick_slot = now.strftime("%Y-%m-%dT") + str(now.hour // 6)
    if not _already_fired("pipeline_kick", kick_slot):
        jid = JobQueue.enqueue("select_and_start", {}, priority=90,
                               dedupe_key=f"select_and_start-{kick_slot}")
        if jid:
            _mark_fired("pipeline_kick", kick_slot)
            enqueued.append("select_and_start")

    return enqueued


async def run_forever(interval: float = 30.0) -> None:
    log.info("scheduler online: tz=%s research=%s publish=%s analytics=%s shorts=%s",
             settings.schedule_tz, settings.research_time, settings.publish_time,
             settings.analytics_time, list(settings.shorts_publish_times))
    while True:
        try:
            fired = await tick()
            if fired:
                log.info("scheduler enqueued: %s", fired)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - scheduler must never die
            log.exception("scheduler tick error: %s", e)
        await asyncio.sleep(interval)
