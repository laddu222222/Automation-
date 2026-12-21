"""SQLite persistence layer (stdlib only).

Design goals:
- Zero external services (fits the Android runtime; no Redis/Postgres).
- WAL mode + durable writes so a restart never silently loses progress.
- Explicit schema versioning (forward-only migrations).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .config import settings

_local = threading.local()

SCHEMA_VERSION = 2

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'operator',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued',       -- queued|running|done|dead|cancelled
    priority INTEGER NOT NULL DEFAULT 100,       -- lower runs first
    run_after REAL NOT NULL,                     -- unix ts
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    dedupe_key TEXT UNIQUE,                      -- duplicate-execution prevention
    video_id INTEGER,
    last_error TEXT,
    worker TEXT,
    heartbeat REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status_runafter ON jobs(status, run_after, priority);
CREATE INDEX IF NOT EXISTS idx_jobs_video ON jobs(video_id);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_uid TEXT NOT NULL UNIQUE,              -- duplicate topic prevention
    title TEXT NOT NULL,
    angle TEXT,
    niche TEXT,
    sources TEXT NOT NULL DEFAULT '[]',          -- provenance (never fabricated)
    score_detail TEXT NOT NULL DEFAULT '{}',     -- 7 scoring factors
    total_score INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'researched',   -- researched|queued|producing|produced|published|rejected|reserve
    search_demand INTEGER DEFAULT 0,
    audience_interest INTEGER DEFAULT 0,
    video_length_recommendation INTEGER DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    published_youtube_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_topics_status ON topics(status);

CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'longform',       -- longform|short
    parent_video_id INTEGER,                     -- shorts derive from long-form only
    topic_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',      -- pipeline status label (spec section 19)
    stage TEXT NOT NULL DEFAULT 'created',
    title TEXT,
    script TEXT,                                 -- json: full dialogue script
    scenes TEXT,                                 -- json: scene plan / shot list
    transcript TEXT,
    duration_seconds INTEGER,
    file_path TEXT,
    thumbnail_path TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',         -- title/desc/tags/hashtags json
    qc_report TEXT NOT NULL DEFAULT '{}',
    approved INTEGER NOT NULL DEFAULT 0,         -- manual approval flag
    scheduled_at REAL,
    published_at REAL,
    youtube_id TEXT UNIQUE,                      -- duplicate upload prevention
    idempotency_key TEXT UNIQUE,
    error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status, kind);

CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id INTEGER,
    kind TEXT NOT NULL,                          -- voice|bgm|sfx|scene|broll|thumbnail|font|other
    path TEXT NOT NULL,
    provider TEXT,
    license_ref TEXT,                            -- provenance / license record
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assets_video ON assets(video_id);

CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id INTEGER NOT NULL,                   -- 1..50 (fixed registry)
    job_id INTEGER,
    video_id INTEGER,
    status TEXT NOT NULL,                        -- ok|failed|retry
    model TEXT,
    tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    attempts INTEGER DEFAULT 0,
    input_summary TEXT,
    output_summary TEXT,
    error TEXT,
    started_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_agent_runs_agent ON agent_runs(agent_id, started_at);

CREATE TABLE IF NOT EXISTS quota_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,                      -- gemini|elevenlabs|runway|kling|youtube
    bucket TEXT NOT NULL DEFAULT 'longform',     -- longform|shorts|reserve
    stage TEXT NOT NULL,
    video_id INTEGER,
    model TEXT,
    units INTEGER NOT NULL DEFAULT 0,            -- tokens or provider-reported units
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quota_bucket ON quota_events(provider, bucket, created_at);

CREATE TABLE IF NOT EXISTS analytics_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at REAL NOT NULL,
    scope TEXT NOT NULL DEFAULT 'channel',       -- channel|video
    youtube_video_id TEXT,
    metrics TEXT NOT NULL DEFAULT '{}',
    UNIQUE(scope, youtube_video_id, captured_at)
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL,                         -- info|warning|critical
    code TEXT NOT NULL,
    message TEXT NOT NULL,
    context TEXT NOT NULL DEFAULT '{}',
    acknowledged INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_ack ON alerts(acknowledged, created_at);

CREATE TABLE IF NOT EXISTS policy_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id INTEGER NOT NULL,
    check_name TEXT NOT NULL,                    -- copyright|guidelines|reused_content|metadata|disclosure|length|license
    result TEXT NOT NULL,                        -- pass|fail|review
    details TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_policy_video ON policy_checks(video_id);

CREATE TABLE IF NOT EXISTS feedback_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    youtube_video_id TEXT,
    topic_id INTEGER,
    signal TEXT NOT NULL,                        -- ctr|retention|views|subs
    value REAL,
    note TEXT,
    created_at REAL NOT NULL
);
"""


def now() -> float:
    return time.time()


def iso(ts: Optional[float] = None) -> str:
    t = ts if ts is not None else time.time()
    return datetime.fromtimestamp(t, tz=timezone.utc).isoformat()


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def get_conn() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        settings.ensure_dirs()
        conn = _connect(settings.db_path)
        _local.conn = conn
    return conn


def close_conn() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
        _local.conn = None


@contextmanager
def tx():
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def migrate() -> None:
    conn = get_conn()
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    current = row["v"] or 0
    if current < 1:
        conn.executescript(SCHEMA_V1)
        conn.execute("INSERT OR IGNORE INTO schema_version(version, applied_at) VALUES (?, ?)", (1, iso()))
        conn.commit()
        current = 1
    if current < 2:
        # v2: record which API key produced each Gemini request so free-tier
        # caps (20/day/model/key) are tracked per key, enabling rotation.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(quota_events)")}
        if "key_id" not in cols:
            conn.execute("ALTER TABLE quota_events ADD COLUMN key_id TEXT NOT NULL DEFAULT '1'")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_quota_key_model "
            "ON quota_events(provider, key_id, model, created_at)")
        conn.execute("INSERT OR IGNORE INTO schema_version(version, applied_at) VALUES (?, ?)", (2, iso()))
        conn.commit()


def query_all(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    rows = get_conn().execute(sql, list(params)).fetchall()
    return [dict(r) for r in rows]


def query_one(sql: str, params: Iterable[Any] = ()) -> Optional[dict]:
    row = get_conn().execute(sql, list(params)).fetchone()
    return dict(row) if row else None


def execute(sql: str, params: Iterable[Any] = (), commit: bool = True) -> int:
    conn = get_conn()
    cur = conn.execute(sql, list(params))
    if commit:
        conn.commit()
    return cur.lastrowid or 0


def executescript(script: str) -> None:
    conn = get_conn()
    conn.executescript(script)
    conn.commit()


def backup(keep: int = 7) -> str:
    """Online backup of the live DB via the sqlite3 backup API.

    Called by the daily maintenance job. Backups live under
    data/backups/ and the newest `keep` files are retained.
    """
    import sqlite3 as _sqlite3
    from datetime import datetime as _dt

    backup_dir = settings.db_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = _dt.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest_path = backup_dir / f"psycholic-{stamp}.db"
    dest = _sqlite3.connect(str(dest_path))
    try:
        get_conn().backup(dest)
        dest.commit()
    finally:
        dest.close()
    backups = sorted(backup_dir.glob("psycholic-*.db"))
    for old in backups[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass
    return str(dest_path)


# ---- helpers for json columns -------------------------------------
def jdump(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def jload(v: Optional[str], default: Any = None) -> Any:
    if not v:
        return default if default is not None else None
    try:
        return json.loads(v)
    except Exception:
        return default if default is not None else None
