"""REST API for the dashboard (spec section 19)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from .. import db, quota, security, agents as agent_registry
from ..alerts import notify, list_alerts, acknowledge
from ..config import settings, CHANNEL_IDENTITY
from ..logging_setup import audit
from ..queue import JobQueue, available_handlers
from .. import scheduler as scheduler_mod

router = APIRouter(prefix="/api")
bearer = HTTPBearer(auto_error=False)


def current_user(creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer)) -> dict:
    if not creds:
        raise HTTPException(status_code=401, detail="missing token")
    claims = security.decode_token(creds.credentials)
    if not claims:
        raise HTTPException(status_code=401, detail="invalid or expired token")
    return claims


# ------------------------------- auth --------------------------------
class LoginIn(BaseModel):
    username: str
    password: str


# Simple in-process brute-force protection: 5 failures / 5 minutes / client IP.
_LOGIN_WINDOW = 300.0
_LOGIN_MAX_FAILURES = 5
_login_failures: dict[str, list[float]] = {}


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _login_locked(key: str) -> float:
    import time
    now = time.time()
    attempts = [t for t in _login_failures.get(key, []) if now - t < _LOGIN_WINDOW]
    _login_failures[key] = attempts
    if len(attempts) >= _LOGIN_MAX_FAILURES:
        return max(1.0, _LOGIN_WINDOW - (now - attempts[0]))
    return 0.0


@router.post("/auth/login")
async def login(body: LoginIn, request: Request):
    import time
    key = _client_key(request)
    wait = _login_locked(key)
    if wait > 0:
        audit("login_rate_limited", username=body.username, client=key)
        raise HTTPException(status_code=429,
                            detail=f"too many failed logins; retry in {int(wait)}s",
                            headers={"Retry-After": str(int(wait))})
    user = security.authenticate(body.username, body.password)
    if not user:
        _login_failures.setdefault(key, []).append(time.time())
        audit("login_failed", username=body.username, client=key)
        raise HTTPException(status_code=401, detail="invalid credentials")
    _login_failures.pop(key, None)
    audit("login_success", username=user["username"])
    return {"token": security.create_token(user["username"], user["role"]),
            "role": user["role"], "username": user["username"]}


@router.get("/auth/me")
async def me(user: dict = Depends(current_user)):
    return user


# ------------------------------ status -------------------------------
@router.get("/status/overview")
async def overview(user: dict = Depends(current_user)):
    videos = db.query_all("SELECT status, kind, COUNT(*) AS c FROM videos GROUP BY status, kind")
    jobs = JobQueue.stats()
    open_alerts = db.query_one(
        "SELECT COUNT(*) AS c FROM alerts WHERE acknowledged=0")["c"]
    stop = db.query_one("SELECT value FROM settings_kv WHERE key='emergency_stop'")
    paused = db.query_one("SELECT value FROM settings_kv WHERE key='publish_paused'")
    prod_paused = db.query_one(
        "SELECT value FROM settings_kv WHERE key='production_paused'")
    manual = db.query_one("SELECT value FROM settings_kv WHERE key='require_manual_approval'")
    topics = db.query_all("SELECT status, COUNT(*) AS c FROM topics GROUP BY status")

    day_start = _day_start_ts()
    today_long = db.query_one(
        "SELECT COUNT(*) AS c FROM videos WHERE kind='longform' AND created_at > ?",
        (day_start,))["c"]
    today_shorts = db.query_one(
        "SELECT COUNT(*) AS c FROM videos WHERE kind='short' AND created_at > ?",
        (day_start,))["c"]

    latest = db.query_one(
        "SELECT metrics FROM analytics_snapshots ORDER BY captured_at DESC LIMIT 1")
    return {
        "project": CHANNEL_IDENTITY["project_name"],
        "niche": CHANNEL_IDENTITY["niche"],
        "videos_by_status": videos,
        "topics_by_status": topics,
        "jobs": jobs,
        "open_alerts": open_alerts,
        "emergency_stop": bool(stop and stop["value"] == "1"),
        "publish_paused": bool(paused and paused["value"] == "1"),
        "production_paused": bool(prod_paused and prod_paused["value"] == "1"),
        "require_manual_approval": bool(manual and manual["value"] == "1"),
        "today": {"longform": today_long, "shorts": today_shorts,
                  "longform_target": settings.daily_longform_count,
                  "shorts_target_min": settings.daily_shorts_min,
                  "shorts_target_max": settings.daily_shorts_max},
        "quota": quota.breakdown(),
        "latest_analytics": db.jload(latest["metrics"]) if latest else None,
        "schedules": {"research": settings.research_time,
                      "publish_long": settings.publish_time,
                      "analytics": settings.analytics_time,
                      "maintenance": settings.maintenance_time,
                      "shorts": list(settings.shorts_publish_times),
                      "tz": settings.schedule_tz},
        "handlers": available_handlers(),
    }


@router.get("/insights")
async def insights(user: dict = Depends(current_user)):
    """Latest stored agent deliverables (directive, roadmap, comments, community)."""
    keys = ("channel_directive", "strategy_roadmap", "comments_review",
            "community_plan", "feedback_weights")
    out: dict = {}
    for key in keys:
        row = db.query_one("SELECT value, updated_at FROM settings_kv WHERE key=?", (key,))
        out[key] = {"value": db.jload(row["value"], None), "updated_at": row["updated_at"]} \
            if row else None
    return out


def _day_start_ts() -> float:
    from datetime import datetime, timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))
    d = datetime.now(ist).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.astimezone(timezone.utc).timestamp()


# ------------------------------- jobs --------------------------------
@router.get("/jobs")
async def jobs(status: str = "", limit: int = 100, user: dict = Depends(current_user)):
    return JobQueue.list(status=status or None, limit=min(limit, 500))


@router.post("/jobs/{job_id}/retry")
async def job_retry(job_id: int, user: dict = Depends(current_user)):
    if not JobQueue.retry(job_id):
        raise HTTPException(400, "job is not retryable in its current state")
    audit("job_manual_retry", job_id=job_id, by=user["sub"])
    return {"ok": True}


@router.post("/jobs/{job_id}/cancel")
async def job_cancel(job_id: int, user: dict = Depends(current_user)):
    ok = JobQueue.cancel(job_id)
    if not ok:
        raise HTTPException(400, "job not cancellable")
    audit("job_cancel", job_id=job_id, by=user["sub"])
    return {"ok": True}


# ------------------------------ videos -------------------------------
@router.get("/videos")
async def videos(kind: str = "", status: str = "", limit: int = 100,
                 user: dict = Depends(current_user)):
    sql = "SELECT id, kind, parent_video_id, topic_id, status, stage, title, duration_seconds, " \
          "scheduled_at, published_at, youtube_id, error, approved, created_at, updated_at FROM videos WHERE 1=1"
    params: list = []
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(min(limit, 500))
    return db.query_all(sql, params)


@router.get("/videos/{video_id}")
async def video_detail(video_id: int, user: dict = Depends(current_user)):
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    if not v:
        raise HTTPException(404, "video not found")
    v["script"] = db.jload(v["script"])
    v["metadata"] = db.jload(v["metadata"], {})
    v["qc_report"] = db.jload(v["qc_report"], {})
    v["checks"] = db.query_all(
        "SELECT check_name, result, details, created_at FROM policy_checks WHERE video_id=? "
        "ORDER BY created_at DESC", (video_id,))
    for c in v["checks"]:
        c["details"] = db.jload(c["details"], {})
    v["assets"] = db.query_all(
        "SELECT kind, path, provider, license_ref, created_at FROM assets WHERE video_id=?",
        (video_id,))
    v["shorts"] = db.query_all(
        "SELECT id, status, title, duration_seconds, youtube_id, scheduled_at FROM videos "
        "WHERE parent_video_id=?", (video_id,))
    return v


@router.post("/videos/{video_id}/approve")
async def approve_video(video_id: int, user: dict = Depends(current_user)):
    v = db.query_one("SELECT id FROM videos WHERE id=?", (video_id,))
    if not v:
        raise HTTPException(404, "video not found")
    db.execute("UPDATE videos SET approved=1, updated_at=? WHERE id=?", (db.now(), video_id))
    audit("video_approved", video_id=video_id, by=user["sub"])
    return {"ok": True}


@router.post("/videos/{video_id}/publish-now")
async def publish_now(video_id: int, user: dict = Depends(current_user)):
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    if not v:
        raise HTTPException(404, "video not found")
    if v["status"] != "ready_to_publish":
        raise HTTPException(400, f"video status is {v['status']}, not ready_to_publish")
    db.execute("UPDATE videos SET scheduled_at=?, updated_at=? WHERE id=?",
               (db.now(), db.now(), video_id))
    from ..queue import JobQueue as Q
    Q.enqueue("publish_long" if v["kind"] == "longform" else "publish_shorts",
              {"video_id": video_id}, priority=10,
              dedupe_key=f"manual-publish-{video_id}")
    audit("publish_now", video_id=video_id, by=user["sub"])
    return {"ok": True, "queued": True}


@router.post("/videos/{video_id}/retry")
async def retry_video(video_id: int, user: dict = Depends(current_user)):
    """Re-queue a failed video at its failed stage (no full restart)."""
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    if not v:
        raise HTTPException(404, "video not found")
    if v["status"] != "failed":
        raise HTTPException(400, "only failed videos can be retried")
    stage = v.get("stage") or ""
    chain = {"script": "produce_script", "voice": "produce_audio",
             "audio": "produce_audio", "scenes": "produce_video",
             "assembly": "produce_video", "subtitles": "produce_video",
             "qc": "produce_video", "thumbnail": "produce_thumbnail",
             "seo": "produce_seo", "gates": "final_gates",
             "publish_blocked": "final_gates", "upload_failed": "publish_long",
             "shorts_gates": "extract_shorts"}
    job_type = chain.get(stage, "final_gates")
    topic_id = v.get("topic_id")
    payload = {"video_id": video_id}
    if topic_id and job_type == "produce_script":
        payload["topic_id"] = topic_id
    # reset only this stage's record; completed work stays intact
    db.execute("UPDATE videos SET status='pending', error=NULL, updated_at=? WHERE id=?",
               (db.now(), video_id))
    JobQueue.enqueue(job_type, payload, video_id=video_id, priority=70)
    audit("video_retry", video_id=video_id, stage=stage, job=job_type, by=user["sub"])
    return {"ok": True, "requeued_stage": job_type}


# ------------------------------ topics -------------------------------
@router.get("/topics")
async def topics(status: str = "", limit: int = 100, user: dict = Depends(current_user)):
    if status:
        rows = db.query_all("SELECT * FROM topics WHERE status=? ORDER BY total_score DESC LIMIT ?",
                            (status, min(limit, 300)))
    else:
        rows = db.query_all("SELECT * FROM topics ORDER BY created_at DESC LIMIT ?",
                            (min(limit, 300),))
    for r in rows:
        r["score_detail"] = db.jload(r["score_detail"], {})
        r["sources"] = db.jload(r["sources"], [])
    return rows


@router.post("/topics/run-research")
async def run_research(user: dict = Depends(current_user)):
    from ..queue import JobQueue as Q
    jid = Q.enqueue("research_cycle", {}, priority=90)
    audit("research_manual", by=user["sub"], job=jid)
    return {"ok": True, "job_id": jid}


# ------------------------------ agents -------------------------------
@router.get("/agents")
async def agents_list(user: dict = Depends(current_user)):
    return {"count": len(agent_registry.AGENTS), "agents": agent_registry.agent_status()}


@router.get("/agents/runs")
async def agent_runs(limit: int = 100, user: dict = Depends(current_user)):
    rows = db.query_all(
        "SELECT * FROM agent_runs ORDER BY started_at DESC LIMIT ?", (min(limit, 500),))
    # attach agent names from the fixed registry
    names = {a["id"]: a["name"] for a in agent_registry.AGENTS}
    for r in rows:
        r["agent_name"] = names.get(r["agent_id"], f"agent-{r['agent_id']}")
    return rows


# ---------------------------- analytics ------------------------------
@router.get("/analytics")
async def analytics(limit: int = 30, user: dict = Depends(current_user)):
    rows = db.query_all(
        "SELECT captured_at, metrics FROM analytics_snapshots "
        "ORDER BY captured_at DESC LIMIT ?", (min(limit, 200),))
    out = []
    for r in rows:
        out.append({"captured_at": r["captured_at"], "metrics": db.jload(r["metrics"], {})})
    return {"snapshots": out,
            "ypp_thresholds": {"subs": 1000, "watch_hours": 4000, "shorts_views_90d": 10_000_000}}


@router.post("/analytics/sync")
async def analytics_sync(user: dict = Depends(current_user)):
    from ..queue import JobQueue as Q
    jid = Q.enqueue("analytics_sync", {}, priority=50)
    return {"ok": True, "job_id": jid}


# ------------------------------- quota -------------------------------
@router.get("/quota")
async def quota_status(user: dict = Depends(current_user)):
    return quota.breakdown()


class AllowanceIn(BaseModel):
    units: int


@router.post("/quota/allowance")
async def set_allowance(body: AllowanceIn, user: dict = Depends(current_user)):
    quota.set_allowance(body.units)
    audit("quota_allowance_set", units=body.units, by=user["sub"])
    return quota.breakdown()


# ------------------------------- alerts ------------------------------
@router.get("/alerts")
async def alerts_list(open_only: bool = False, limit: int = 100,
                      user: dict = Depends(current_user)):
    return list_alerts(limit=limit, only_open=open_only)


@router.post("/alerts/{alert_id}/ack")
async def ack_alert(alert_id: int, user: dict = Depends(current_user)):
    return {"ok": acknowledge(alert_id)}


# ----------------------------- settings ------------------------------
class SettingsIn(BaseModel):
    emergency_stop: Optional[bool] = None
    publish_paused: Optional[bool] = None
    production_paused: Optional[bool] = None
    require_manual_approval: Optional[bool] = None
    shorts_publish_times: Optional[list[str]] = None
    research_time: Optional[str] = None
    publish_time: Optional[str] = None


def _set_kv(key: str, value: str) -> None:
    db.execute(
        """INSERT INTO settings_kv(key, value, updated_at) VALUES (?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        (key, value, db.iso()))


@router.get("/settings")
async def get_settings(user: dict = Depends(current_user)):
    rows = db.query_all("SELECT key, value FROM settings_kv WHERE key NOT LIKE 'fired:%' "
                        "AND key != 'app_secret'")
    kv = {r["key"]: r["value"] for r in rows}
    return {"kv": kv,
            "shorts_publish_times": list(settings.shorts_publish_times),
            "research_time": settings.research_time, "publish_time": settings.publish_time,
            "video_provider_order": list(settings.video_provider_order),
            "budgets": {"longform": settings.budget_longform,
                        "shorts": settings.budget_shorts, "reserve": settings.budget_reserve}}


@router.put("/settings")
async def put_settings(body: SettingsIn, user: dict = Depends(current_user)):
    changed = {}
    if body.emergency_stop is not None:
        _set_kv("emergency_stop", "1" if body.emergency_stop else "0")
        changed["emergency_stop"] = body.emergency_stop
        audit("emergency_stop" if body.emergency_stop else "emergency_resume",
              by=user["sub"])
        if body.emergency_stop:
            await notify("critical", "EMERGENCY_STOP",
                         "Emergency stop activated by operator. All production and "
                         "publishing halted.", {"by": user["sub"]})
        else:
            await notify("info", "EMERGENCY_RESUME",
                         "Emergency stop lifted by operator.", {"by": user["sub"]})
    if body.publish_paused is not None:
        _set_kv("publish_paused", "1" if body.publish_paused else "0")
        changed["publish_paused"] = body.publish_paused
        audit("publish_paused_toggle", value=body.publish_paused, by=user["sub"])
    if body.production_paused is not None:
        _set_kv("production_paused", "1" if body.production_paused else "0")
        changed["production_paused"] = body.production_paused
        audit("production_paused_toggle", value=body.production_paused, by=user["sub"])
    if body.require_manual_approval is not None:
        _set_kv("require_manual_approval", "1" if body.require_manual_approval else "0")
        changed["require_manual_approval"] = body.require_manual_approval
        audit("manual_approval_toggle", value=body.require_manual_approval, by=user["sub"])
    if body.shorts_publish_times is not None:
        valid = []
        for t in body.shorts_publish_times:
            try:
                hh, mm = t.split(":")
                if 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59:
                    valid.append(f"{int(hh):02d}:{int(mm):02d}")
            except Exception:
                continue
        import os
        os.environ["SHORTS_PUBLISH_TIMES"] = ",".join(valid)
        object.__setattr__(settings, "shorts_publish_times", tuple(valid))
        _set_kv("shorts_publish_times_env", ",".join(valid))
        changed["shorts_publish_times"] = valid
        audit("shorts_times_set", times=valid, by=user["sub"])
    if body.research_time:
        object.__setattr__(settings, "research_time", body.research_time)
        _set_kv("research_time_env", body.research_time)
        changed["research_time"] = body.research_time
    if body.publish_time:
        object.__setattr__(settings, "publish_time", body.publish_time)
        _set_kv("publish_time_env", body.publish_time)
        changed["publish_time"] = body.publish_time
    return {"ok": True, "changed": changed}


# --------------------------- manual triggers -------------------------
@router.post("/control/production-start")
async def production_start(user: dict = Depends(current_user)):
    from ..queue import JobQueue as Q
    jid = Q.enqueue("select_and_start", {}, priority=85)
    return {"ok": True, "job_id": jid}


@router.post("/control/emergency")
async def emergency(body: SettingsIn, user: dict = Depends(current_user)):
    return await put_settings(body, user)


@router.get("/providers")
async def providers(user: dict = Depends(current_user)):
    from ..providers import gemini, elevenlabs, youtube
    from ..providers import video_base, pollinations, stock, youtube_seo_plugin
    from ..providers import blender_forge, two_d_studio
    gem = await gemini.health()
    el = await elevenlabs.health()
    yt_h = await youtube.health()
    forge_h = await blender_forge.health()
    studio_h = await two_d_studio.health()
    models = [m.strip() for m in (settings.gemini_model_fast + "," +
                                  settings.gemini_model_pro).split(",") if m.strip()]
    key_ids = [gemini._key_id(k) for k in settings.gemini_api_keys]
    yt_seo = {"provider": "youtube_seo_plugin", "ok": youtube_seo_plugin.available(),
              "detail": "AntiGem youtube-automation SEO plugin detected" if youtube_seo_plugin.available() else "not found"}
    return {"gemini": gem, "elevenlabs": el, "youtube": yt_h,
            "gemini_keys": len(key_ids),
            "gemini_cooldowns": gemini.cooldown_status(),
            "gemini_budget": quota.gemini_budget_status(
                list(dict.fromkeys(models)), key_ids=key_ids or None),
            "image_chain": [
                {"name": n,
                 "available": (pollinations.available() if n == "pollinations"
                               else bool(settings.gemini_image_model and settings.gemini_api_keys))}
                for n in settings.image_provider_order],
            "pollinations": await pollinations.health(),
            "stock": {"configured": stock.providers(),
                      "available": stock.available()},
            "youtube_seo_plugin": yt_seo,
            "blender_forge": forge_h,
            "2d_video_editing_studio": studio_h,
            "video_chain": [{"name": n, "available": video_base.provider_available(n)}
                            for n in settings.video_provider_order],
            "ffmpeg": _ffmpeg_version()}


def _ffmpeg_version() -> str:
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        return "not installed"
    try:
        out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=10)
        return out.stdout.splitlines()[0][:80]
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"
