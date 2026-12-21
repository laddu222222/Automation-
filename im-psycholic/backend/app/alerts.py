"""Notification center: dashboard alerts + optional Telegram."""
from __future__ import annotations

import httpx

from . import db
from .config import settings
from .logging_setup import log


async def notify(level: str, code: str, message: str,
                 context: dict | None = None) -> bool:
    """Record an alert (always) and push to Telegram when configured.

    Returns True only when Telegram accepted the message. Delivery failures
    are logged and never break the production pipeline.
    """
    db.execute(
        "INSERT INTO alerts(level, code, message, context, created_at) VALUES (?,?,?,?,?)",
        (level, code, message, db.jdump(context or {}), db.now()))
    log.log(30 if level == "warning" else 40 if level == "critical" else 20,
            "ALERT %s [%s]: %s", level.upper(), code, message)
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return False
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                json={"chat_id": settings.telegram_chat_id,
                      "text": f"[I'M PSYCHOLIC] {level.upper()} · {code}\n{message}",
                      "disable_web_page_preview": True})
        if resp.status_code == 200 and resp.json().get("ok"):
            return True
        log.warning("telegram delivery rejected (HTTP %s): %s",
                    resp.status_code, resp.text[:200])
    except Exception as e:  # noqa: BLE001 - alert delivery must never break the pipeline
        log.warning("telegram delivery failed: %s", e)
    return False


def list_alerts(limit: int = 100, only_open: bool = False) -> list[dict]:
    if only_open:
        rows = db.query_all("SELECT * FROM alerts WHERE acknowledged=0 ORDER BY created_at DESC LIMIT ?", (limit,))
    else:
        rows = db.query_all("SELECT * FROM alerts ORDER BY created_at DESC LIMIT ?", (limit,))
    for r in rows:
        r["context"] = db.jload(r["context"], {})
    return rows


def acknowledge(alert_id: int) -> bool:
    return db.execute("UPDATE alerts SET acknowledged=1 WHERE id=?", (alert_id,)) > 0
