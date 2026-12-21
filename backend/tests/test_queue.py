"""Persistent queue: dedupe, retries with backoff, dead-lettering, reclaim."""
import time

from app import db
from app.queue import JobQueue, MasterOrchestrator, handler


def test_enqueue_claim_complete_roundtrip():
    jid = JobQueue.enqueue("noop_test", {"a": 1}, priority=50)
    assert jid
    job = JobQueue.claim("tester")
    assert job and job["id"] == jid
    assert job["payload"] == {"a": 1} or db.jload(job["payload"]) == {"a": 1}
    JobQueue.complete(jid)
    row = db.query_one("SELECT status FROM jobs WHERE id=?", (jid,))
    assert row["status"] == "done"


def test_dedupe_key_prevents_duplicate_execution():
    import uuid
    key = f"same-key-{uuid.uuid4()}"
    a = JobQueue.enqueue("dedupe_test", {}, dedupe_key=key)
    b = JobQueue.enqueue("dedupe_test", {}, dedupe_key=key)
    assert a is not None
    assert b is None  # duplicate prevented


def test_failed_job_retries_then_dies():
    jid = JobQueue.enqueue("retry_test", {}, max_attempts=2)
    status = JobQueue.fail(jid, "boom", retryable=True)
    assert status == "queued"
    row = db.query_one("SELECT * FROM jobs WHERE id=?", (jid,))
    assert row["attempts"] == 1
    assert row["run_after"] > time.time() - 1  # backoff scheduled in future
    # force immediate retry eligibility to test dead-lettering
    db.execute("UPDATE jobs SET run_after=? WHERE id=?", (time.time() - 1, jid))
    status = JobQueue.fail(jid, "boom again", retryable=True)
    assert status == "dead"
    row = db.query_one("SELECT status FROM jobs WHERE id=?", (jid,))
    assert row["status"] == "dead"
    # operator can retry a dead job
    assert JobQueue.retry(jid) is True


def test_non_retryable_failure_goes_straight_to_dead():
    jid = JobQueue.enqueue("hard_test", {}, max_attempts=5)
    status = JobQueue.fail(jid, "fatal", retryable=False)
    assert status == "dead"


def test_cancel_and_stats():
    jid = JobQueue.enqueue("cancel_test", {})
    assert JobQueue.cancel(jid) is True
    row = db.query_one("SELECT status FROM jobs WHERE id=?", (jid,))
    assert row["status"] == "cancelled"
    stats = JobQueue.stats()
    assert isinstance(stats, dict)


def test_stale_running_job_is_reclaimed():
    """A crashed worker's job must return to the queue (no lost progress)."""
    # drain leftovers from earlier tests so claim() targets our job
    db.execute("UPDATE jobs SET status='cancelled' WHERE status='queued'")
    jid = JobQueue.enqueue("stale_test", {})
    job = JobQueue.claim("crashed-worker")
    assert job["id"] == jid
    db.execute("UPDATE jobs SET heartbeat=? WHERE id=?", (time.time() - 3600, jid))
    job2 = JobQueue.claim("fresh-worker")
    assert job2 is not None and job2["id"] == jid
    JobQueue.complete(jid)


def test_orchestrator_handler_registration_and_dispatch():
    assert "noop_registered" not in _registered_types()

    @handler("noop_registered")
    async def _h(payload, job):
        return {"ok": True}

    assert "noop_registered" in _registered_types()
    orchestrator = MasterOrchestrator()
    import asyncio
    jid = JobQueue.enqueue("noop_registered", {"x": 2}, priority=1)
    processed = asyncio.run(orchestrator.run_once())
    assert processed is True
    row = db.query_one("SELECT status FROM jobs WHERE id=?", (jid,))
    assert row["status"] == "done"


def test_orchestrator_records_unknown_handler_as_dead():
    jid = JobQueue.enqueue("definitely_not_registered", {}, priority=1)
    orchestrator = MasterOrchestrator()
    import asyncio
    asyncio.run(orchestrator.run_once())
    row = db.query_one("SELECT status, last_error FROM jobs WHERE id=?", (jid,))
    assert row["status"] == "dead"
    assert "no handler" in (row["last_error"] or "")


def test_orchestrator_defers_job_on_quota_exhaustion():
    """Free-tier quota exhaustion must queue the job for reset, not kill it."""
    import asyncio

    from app.providers.gemini import QuotaExhausted

    @handler("quota_defer_test")
    async def _h(payload, job):
        raise QuotaExhausted("free-tier daily cap reached",
                             reset_at=time.time() + 3600)

    db.execute("UPDATE jobs SET status='cancelled' WHERE status='queued'")
    jid = JobQueue.enqueue("quota_defer_test", {}, priority=1)
    processed = asyncio.run(MasterOrchestrator().run_once())
    assert processed is True
    row = db.query_one("SELECT * FROM jobs WHERE id=?", (jid,))
    assert row["status"] == "queued"
    assert row["attempts"] == 0  # deferral must not consume a retry
    assert row["run_after"] > time.time() + 3000
    assert "quota" in (row["last_error"] or "").lower()
    # clean up so other tests that claim the oldest queued job are not
    # polluted by this intentionally deferred job
    assert JobQueue.cancel(jid) is True


def _registered_types():
    from app.queue import _handlers
    return set(_handlers.keys())
