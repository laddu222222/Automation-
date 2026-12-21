"""Scheduler firing logic: IST triggers with durable per-day markers."""
import asyncio
from datetime import datetime, timedelta, timezone

from app import db
from app.queue import JobQueue
from app.scheduler import (_due, _mark_fired, _already_fired, _parse_hhmm,
                           _ist_now, _enqueue_once)

IST = timezone(timedelta(hours=5, minutes=30))


def test_parse_hhmm():
    assert _parse_hhmm("03:00") == (3, 0)
    assert _parse_hhmm("23:45") == (23, 45)
    assert _parse_hhmm("bogus") == (3, 0)  # safe default


def test_due_logic_with_marker():
    now = datetime(2026, 12, 11, 3, 5, tzinfo=IST)
    day_key = now.strftime("%Y-%m-%d")
    key = f"fired:sched_test:{day_key}:"
    db.execute("DELETE FROM settings_kv WHERE key=?", (key,))
    # after trigger time, not yet fired -> due
    assert _due("sched_test", "03:00", now) is True
    _mark_fired("sched_test", day_key)
    assert _already_fired("sched_test", day_key) is True
    # second evaluation same day -> not due
    assert _due("sched_test", "03:00", now) is False
    db.execute("DELETE FROM settings_kv WHERE key=?", (key,))


def test_not_due_before_trigger_time():
    now = datetime(2026, 12, 11, 2, 59, tzinfo=IST)
    day_key = now.strftime("%Y-%m-%d")
    key = f"fired:sched_test2:{day_key}:"
    db.execute("DELETE FROM settings_kv WHERE key=?", (key,))
    assert _due("sched_test2", "03:00", now) is False
    db.execute("DELETE FROM settings_kv WHERE key=?", (key,))


def test_due_uses_per_slot_marker_for_shorts():
    now = datetime(2026, 12, 12, 16, 30, tzinfo=IST)
    day_key = now.strftime("%Y-%m-%d")
    key11 = f"fired:publish_shorts:{day_key}:11:00"
    key20 = f"fired:publish_shorts:{day_key}:20:00"
    db.execute("DELETE FROM settings_kv WHERE key IN (?,?)", (key11, key20))
    db.execute("INSERT INTO settings_kv(key, value, updated_at) VALUES (?,'1',?)",
               (key11, db.iso()))
    try:
        # 11:00 slot already fired -> not due
        assert _due("publish_shorts", "11:00", now, slot="11:00") is False
        # 16:00 passed but never fired -> due (own marker, not the 11:00 one)
        assert _due("publish_shorts", "16:00", now, slot="16:00") is True
        # 20:00 not reached yet
        assert _due("publish_shorts", "20:00", now, slot="20:00") is False
    finally:
        db.execute("DELETE FROM settings_kv WHERE key IN (?,?)", (key11, key20))


def test_ist_now_uses_configured_tz():
    now = _ist_now()
    assert now.tzinfo is not None
    # IST (UTC+5:30) must be 5.5 hours ahead of UTC
    utc_off = now.utcoffset().total_seconds() / 3600
    assert utc_off == 5.5


def test_dedupe_hit_marks_slot_fired_and_stops_retrying():
    key = "sched_test_dedupe"
    day_key = "2026-12-11"
    db.execute("DELETE FROM jobs WHERE dedupe_key=?", (key,))
    db.execute("DELETE FROM settings_kv WHERE key=?", (f"fired:{key}:{day_key}:",))
    JobQueue.enqueue("db_backup", {}, dedupe_key=key)
    assert _enqueue_once("db_backup", {}, priority=1, dedupe_key=key,
                         name=key, day_key=day_key) is False
    assert _already_fired(key, day_key) is True
    db.execute("DELETE FROM jobs WHERE dedupe_key=?", (key,))
    db.execute("DELETE FROM settings_kv WHERE key=?", (f"fired:{key}:{day_key}:",))


def test_dead_scheduled_job_is_revived_once():
    key = "sched_test_dead"
    day_key = "2026-12-11"
    db.execute("DELETE FROM jobs WHERE dedupe_key=?", (key,))
    db.execute("DELETE FROM settings_kv WHERE key=?", (f"fired:{key}:{day_key}:",))
    jid = JobQueue.enqueue("db_backup", {}, dedupe_key=key)
    db.execute("UPDATE jobs SET status='dead' WHERE id=?", (jid,))
    assert _enqueue_once("db_backup", {}, priority=1, dedupe_key=key,
                         name=key, day_key=day_key) is False
    job = db.query_one("SELECT status FROM jobs WHERE id=?", (jid,))
    assert job["status"] == "queued"
    assert _already_fired(key, day_key) is True
    db.execute("DELETE FROM jobs WHERE id=?", (jid,))
    db.execute("DELETE FROM settings_kv WHERE key=?", (f"fired:{key}:{day_key}:",))
