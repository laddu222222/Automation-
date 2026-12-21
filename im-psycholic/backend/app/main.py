"""FastAPI application entrypoint: API + dashboard + background services."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db, security, agents  # noqa: F401 - agents import registers registry
from .config import settings
from .logging_setup import log, audit
from .queue import MasterOrchestrator
from .scheduler import run_forever

# register all stage handlers (import side effect)
from . import orchestrator  # noqa: F401,F401

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

_orchestrator = MasterOrchestrator()
_tasks: list[asyncio.Task] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.ensure_dirs()
    db.migrate()
    security.bootstrap_app_secret()
    security.ensure_admin_user()
    # restore persisted schedule overrides
    _restore_overrides()
    log.info("I'M PSYCHOLIC backend starting (agents registered: %d)", len(agents.AGENTS))
    audit("backend_start", agents=len(agents.AGENTS))

    _tasks.append(asyncio.create_task(_orchestrator.loop(), name="orchestrator"))
    _tasks.append(asyncio.create_task(run_forever(), name="scheduler"))
    try:
        yield
    finally:
        for t in _tasks:
            t.cancel()
        for t in _tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        db.close_conn()
        audit("backend_stop")
        log.info("backend stopped cleanly")


def _restore_overrides() -> None:
    for key, attr, caster in (
        ("shorts_publish_times_env", "shorts_publish_times", lambda v: tuple(x for x in v.split(",") if x)),
        ("research_time_env", "research_time", str),
        ("publish_time_env", "publish_time", str),
    ):
        row = db.query_one("SELECT value FROM settings_kv WHERE key=?", (key,))
        if row and row["value"] is not None:
            try:
                object.__setattr__(settings, attr, caster(row["value"]))
            except Exception as e:  # noqa: BLE001
                log.warning("could not restore setting %s: %s", key, e)


app = FastAPI(title="I'M PSYCHOLIC", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    # Loopback only: the dashboard is served from this process. A token is
    # still required for every API call; CORS is defense in depth.
    allow_origins=["http://127.0.0.1:8765", "http://localhost:8765"],
    allow_origin_regex=r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

from .api.routes import router  # noqa: E402
app.include_router(router)


@app.get("/api/health")
async def health():
    return {"ok": True, "service": "psycholic",
            "agents": len(agents.AGENTS),
            "db": str(settings.db_path)}


# ---- static frontend (built dist) -----------------------------------
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")),
              name="assets")

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "not found"}, status_code=404)
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
else:
    @app.get("/")
    async def root():
        return {"ok": True, "message": "I'M PSYCHOLIC API running. Frontend not built yet "
                                       "(run scripts/build_frontend.sh)."}


def run():
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="info")


if __name__ == "__main__":
    run()
