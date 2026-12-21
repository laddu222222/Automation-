"""Persistent SQLite-backed job queue + Master Orchestrator worker.

Guarantees:
- Jobs survive process restarts (state lives in SQLite, WAL).
- Duplicate execution prevention via unique dedupe_key.
- Exponential backoff with retry limits; failures never silently ignored.
- Heartbeats so stale 'running' jobs are reclaimed after a crash.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Any, Callable, Optional

from . import db
from .config import settings
from .logging_setup import log, audit


class JobQueue:
    # ---------- producer side ----------
    @staticmethod
    def enqueue(job_type: str, payload: Optional[dict] = None, *,
                run_after: Optional[float] = None, priority: int = 100,
                dedupe_key: Optional[str] = None, video_id: Optional[int] = None,
                max_attempts: Optional[int] = None) -> Optional[int]:
        """Enqueue a job. Returns job id, or None if dedupe blocked a duplicate."""
        ts = db.now()
        try:
            jid = db.execute(
                """INSERT INTO jobs(type, payload, status, priority, run_after,
                       attempts, max_attempts, dedupe_key, video_id, created_at, updated_at)
                   VALUES (?,?, 'queued', ?,?,?,?, ?,?,?,?)""",
                (job_type, db.jdump(payload or {}), priority, run_after or ts,
                 0, max_attempts or settings.job_max_attempts, dedupe_key, video_id, ts, ts),
            )
            return jid
        except db.sqlite3.IntegrityError:
            log.info("job deduped: type=%s dedupe_key=%s", job_type, dedupe_key)
            return None

    # ---------- consumer side ----------
    @staticmethod
    def claim(worker: str) -> Optional[dict]:
        """Atomically claim the next runnable job (crash-safe via heartbeat reclaim)."""
        ts = db.now()
        with db.tx() as conn:
            # reclaim jobs whose worker died (no heartbeat for 10 min)
            conn.execute(
                """UPDATE jobs SET status='queued', worker=NULL, last_error=COALESCE(last_error,'worker lost; reclaimed')
                   WHERE status='running' AND heartbeat IS NOT NULL AND heartbeat < ?""",
                (ts - 600,))
            row = conn.execute(
                """SELECT * FROM jobs WHERE status='queued' AND run_after <= ?
                   ORDER BY priority ASC, created_at ASC LIMIT 1""", (ts,)).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE jobs SET status='running', worker=?, heartbeat=?, started_at=COALESCE(started_at,?), updated_at=? WHERE id=? AND status='queued'",
                (worker, ts, ts, ts, row["id"]))
            job = dict(row)
            job["status"] = "running"
            return job

    @staticmethod
    def heartbeat(job_id: int) -> None:
        db.execute("UPDATE jobs SET heartbeat=? WHERE id=?", (db.now(), job_id), commit=False)
        db.get_conn().commit()

    @staticmethod
    def complete(job_id: int) -> None:
        db.execute(
            "UPDATE jobs SET status='done', finished_at=?, updated_at=?, last_error=NULL WHERE id=?",
            (db.now(), db.now(), job_id))

    @staticmethod
    def fail(job_id: int, error: str, *, retryable: bool = True) -> str:
        """Record failure. Returns final status: 'queued' (will retry) or 'dead'."""
        job = db.query_one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            return "missing"
        attempts = job["attempts"] + 1
        if retryable and attempts < job["max_attempts"]:
            delay = min(settings.retry_base_seconds * (2 ** attempts), settings.retry_max_seconds)
            delay = delay + random.uniform(0, delay * 0.25)  # jitter
            db.execute(
                """UPDATE jobs SET attempts=?, last_error=?, run_after=?, status='queued',
                       worker=NULL, heartbeat=NULL, updated_at=? WHERE id=?""",
                (attempts, error[:2000], db.now() + delay, db.now(), job_id))
            log.warning("job %s attempt %s failed, retry in %.0fs: %s", job_id, attempts, delay, error[:300])
            return "queued"
        db.execute(
            "UPDATE jobs SET attempts=?, last_error=?, status='dead', worker=NULL, finished_at=?, updated_at=? WHERE id=?",
            (attempts, error[:2000], db.now(), db.now(), job_id))
        log.error("job %s dead after %s attempts: %s", job_id, attempts, error[:300])
        return "dead"

    @staticmethod
    def cancel(job_id: int) -> bool:
        n = db.execute("UPDATE jobs SET status='cancelled', updated_at=? WHERE id=? AND status IN ('queued','running')",
                       (db.now(), job_id))
        return n > 0

    @staticmethod
    def retry(job_id: int) -> bool:
        n = db.execute(
            """UPDATE jobs SET status='queued', attempts=0, run_after=?, worker=NULL,
                   heartbeat=NULL, finished_at=NULL, updated_at=? WHERE id=? AND status IN ('dead','cancelled')""",
            (db.now(), db.now(), job_id))
        return n > 0

    @staticmethod
    def defer(job_id: int, until: float, reason: str = "") -> None:
        """Put a job back in the queue for a future time without consuming a retry.

        Used when the Gemini free-tier daily quota is exhausted: retrying now
        can only fail, so the job waits for the next quota reset.
        """
        db.execute(
            """UPDATE jobs SET status='queued', attempts=0, run_after=?, worker=NULL,
                   heartbeat=NULL, finished_at=NULL, last_error=?, updated_at=? WHERE id=?""",
            (max(db.now() + 60, float(until or 0)), reason[:2000], db.now(), job_id))

    @staticmethod
    def list(status: Optional[str] = None, limit: int = 100) -> list[dict]:
        if status:
            rows = db.query_all("SELECT * FROM jobs WHERE status=? ORDER BY created_at DESC LIMIT ?",
                                (status, limit))
        else:
            rows = db.query_all("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
        for r in rows:
            r["payload"] = db.jload(r["payload"], {})
        return rows

    @staticmethod
    def stats() -> dict:
        rows = db.query_all("SELECT status, COUNT(*) AS c FROM jobs GROUP BY status")
        return {r["status"]: r["c"] for r in rows}

    @staticmethod
    def requeue_stale_dead(job_types: Optional[list[str]] = None) -> int:
        """Recovery helper: put dead jobs of selected types back in line (operator action)."""
        if job_types:
            marks = ",".join("?" * len(job_types))
            return db.execute(
                f"""UPDATE jobs SET status='queued', attempts=0, run_after=?, updated_at=?
                    WHERE status='dead' AND type IN ({marks})""",
                [db.now(), db.now(), *job_types])
        return db.execute("UPDATE jobs SET status='queued', attempts=0, run_after=?, updated_at=? WHERE status='dead'",
                          (db.now(), db.now()))


# =====================================================================
# Master Orchestrator (spec section 17)
# =====================================================================
_handlers: dict[str, Callable[..., Any]] = {}


def handler(job_type: str):
    """Register a stage handler for the orchestrator dispatch table."""
    def deco(fn):
        _handlers[job_type] = fn
        return fn
    return deco


def available_handlers() -> list[str]:
    return sorted(_handlers.keys())


async def _job_heartbeat(job_id: int, interval: float = 30.0) -> None:
    """Keep a long-running job's heartbeat fresh so it is not reclaimed."""
    try:
        while True:
            await asyncio.sleep(interval)
            JobQueue.heartbeat(job_id)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - heartbeat failure must not kill the job
        log.exception("heartbeat update failed for job %s", job_id)


class MasterOrchestrator:
    """Coordinates all 50 agents through stage handlers; persists all state."""

    WORKER_NAME = "orchestrator-1"

    async def run_once(self) -> bool:
        """Claim and execute one job. Returns True if a job was processed."""
        if await is_emergency_stopped():
            return False
        job = JobQueue.claim(self.WORKER_NAME)
        if not job:
            return False
        jid = job["id"]
        jtype = job["type"]
        payload = db.jload(job["payload"], {})
        log.info("job %s START type=%s payload=%s", jid, jtype, json.dumps(payload, default=str)[:300])
        audit("job_start", job_id=jid, type=jtype, payload=payload)
        from . import agents as agents_mod
        from .providers.gemini import QuotaExhausted as _GeminiQuotaExhausted
        job_token = agents_mod.current_job_id.set(jid)
        hb_task = asyncio.create_task(_job_heartbeat(jid), name=f"heartbeat-{jid}")
        fn = _handlers.get(jtype)
        if fn is None:
            JobQueue.fail(jid, f"no handler registered for job type '{jtype}'", retryable=False)
            hb_task.cancel()
            agents_mod.current_job_id.reset(job_token)
            return True
        try:
            agents_mod.log_direct(50, "ok", f"orchestrating job {jid} ({jtype})")
            ctx = await fn(payload, job) if asyncio.iscoroutinefunction(fn) else fn(payload, job)
            JobQueue.complete(jid)
            agents_mod.log_direct(50, "ok", f"completed job {jid} ({jtype})")
            log.info("job %s DONE type=%s", jid, jtype)
            audit("job_done", job_id=jid, type=jtype, result=str(ctx)[:500])
        except _GeminiQuotaExhausted as e:
            # Free-tier daily cap: wait for the Pacific-midnight reset instead
            # of failing the job or burning retries.
            until = getattr(e, "reset_at", 0) or (db.now() + 3600)
            JobQueue.defer(jid, until, f"Gemini daily quota: {e}")
            agents_mod.log_direct(50, "deferred",
                                  f"job {jid} ({jtype}) deferred to quota reset")
            log.warning("job %s DEFERRED until %s (Gemini free-tier quota): %s",
                        jid, db.iso(until), str(e)[:300])
            audit("job_deferred", job_id=jid, type=jtype,
                  until=db.iso(until), reason=str(e)[:500])
            from .alerts import notify
            await notify("info", "GEMINI_DAILY_QUOTA",
                         f"Gemini free-tier request cap reached; job '{jtype}' will "
                         f"resume after the next quota/cooldown reset.",
                         {"job_id": jid, "reset_at": db.iso(until)})
        except Exception as e:  # noqa: BLE001 - every failure must be recorded
            log.exception("job %s FAILED type=%s", jid, jtype)
            agents_mod.log_direct(50, "failed", f"job {jid} ({jtype}) failed: {str(e)[:500]}")
            audit("job_fail", job_id=jid, type=jtype, error=str(e))
            status = JobQueue.fail(jid, f"{type(e).__name__}: {e}")
            if status == "dead":
                from .alerts import notify
                await notify("critical", "JOB_DEAD",
                             f"Job {jtype} permanently failed after {job['max_attempts']} attempts",
                             {"job_id": jid, "error": str(e)[:500]})
        finally:
            hb_task.cancel()
            try:
                await hb_task
            except (asyncio.CancelledError, Exception):
                pass
            agents_mod.current_job_id.reset(job_token)
        return True

    async def loop(self, idle_sleep: float = 2.0) -> None:
        log.info("Master Orchestrator online. handlers=%s", available_handlers())
        while True:
            try:
                worked = await self.run_once()
                if not worked:
                    await asyncio.sleep(idle_sleep)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - keep the loop alive
                log.exception("orchestrator loop error: %s", e)
                await asyncio.sleep(idle_sleep * 3)


async def is_emergency_stopped() -> bool:
    row = db.query_one("SELECT value FROM settings_kv WHERE key='emergency_stop'")
    return bool(row and row["value"] == "1")
