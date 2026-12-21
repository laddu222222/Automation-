"""Gemini quota monitoring, internal budgets and protection (spec section 16).

Budget targets: long-form 80% / Shorts 15% / emergency reserve 5%.
These are INTERNAL budget targets (tracked from provider-reported usage),
not official Gemini-enforced allocation limits.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Optional

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover - zoneinfo is stdlib on Python 3.9+
    ZoneInfo = None  # type: ignore

from . import db
from .config import settings
from .logging_setup import log
from .alerts import notify

# Rolling window for budget accounting (24h)
WINDOW_SECONDS = 24 * 3600


def _gemini_tz():
    """Gemini free-tier daily quotas reset at midnight Pacific Time."""
    if ZoneInfo is not None:
        try:
            return ZoneInfo("America/Los_Angeles")
        except Exception:  # pragma: no cover - tzdata may be absent
            pass
    return timezone.utc


def gemini_day_start() -> float:
    tz = _gemini_tz()
    now = datetime.now(tz)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def gemini_reset_ts() -> float:
    tz = _gemini_tz()
    now = datetime.now(tz)
    tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return tomorrow.timestamp()


def gemini_requests_today(model: str, key_id: Optional[str] = None) -> int:
    """Successful Gemini requests since the PT quota reset.

    With ``key_id`` the count is scoped to one API key (the free tier grants
    20/day/model per key). Without it the count covers every key and is used
    for aggregate dashboard reporting and legacy callers.
    """
    if key_id is None:
        row = db.query_one(
            """SELECT COUNT(*) AS c FROM quota_events
               WHERE provider='gemini' AND model=? AND created_at >= ?""",
            (model, gemini_day_start()))
    else:
        row = db.query_one(
            """SELECT COUNT(*) AS c FROM quota_events
               WHERE provider='gemini' AND model=? AND key_id=? AND created_at >= ?""",
            (model, key_id, gemini_day_start()))
    return int(row["c"] or 0) if row else 0


def gemini_model_can_call(model: str, reserve: int = 0,
                          key_id: Optional[str] = None) -> bool:
    """Respect the provider's free-tier daily request cap (0 = unlimited)."""
    cap = settings.gemini_daily_requests_per_model
    if cap <= 0:
        return True
    effective = max(0, cap - max(0, reserve))
    return gemini_requests_today(model, key_id) < effective


def gemini_keys_can_call(models: list[str], key_ids: list[str],
                         reserve: int = 0) -> bool:
    """True while at least one (key, model) pair still has free budget."""
    if settings.gemini_daily_requests_per_model <= 0:
        return True
    for key_id in key_ids:
        for model in models:
            if gemini_model_can_call(model, reserve=reserve, key_id=key_id):
                return True
    return False


def gemini_budget_status(models: list[str], reserve: int = 0,
                         key_ids: Optional[list[str]] = None) -> dict:
    cap = settings.gemini_daily_requests_per_model
    effective = max(0, cap - max(0, reserve)) if cap > 0 else 0
    out = {}
    for model in models:
        used = gemini_requests_today(model)
        entry = {
            "used": used,
            "cap": cap if cap > 0 else None,
            "effective_cap": effective or None,
            "remaining": max(0, effective - used) if cap > 0 else None,
        }
        if key_ids:
            entry["keys"] = {
                kid: {
                    "used": gemini_requests_today(model, kid),
                    "remaining": (max(0, effective - gemini_requests_today(model, kid))
                                  if cap > 0 else None),
                } for kid in key_ids
            }
            # With rotation the usable remaining budget is the sum across keys.
            entry["remaining_total"] = (
                sum(k["remaining"] or 0 for k in entry["keys"].values())
                if cap > 0 else None)
        out[model] = entry
    return {"reset_at": gemini_reset_ts(), "reset_in_seconds":
            max(0, int(gemini_reset_ts() - db.now())), "keys": key_ids or [],
            "models": out}


def record_usage(provider: str, bucket: str, stage: str, units: int,
                 model: str = "", video_id: Optional[int] = None,
                 key_id: str = "1") -> None:
    db.execute(
        """INSERT INTO quota_events(provider, bucket, stage, video_id, model, units, created_at, key_id)
           VALUES (?,?,?,?,?,?,?,?)""",
        (provider, bucket, stage, video_id, model, int(units), db.now(), key_id or "1"))


def usage_since(provider: str, seconds: float = WINDOW_SECONDS, bucket: Optional[str] = None) -> int:
    if bucket:
        row = db.query_one(
            "SELECT COALESCE(SUM(units),0) AS u FROM quota_events WHERE provider=? AND bucket=? AND created_at>?",
            (provider, bucket, db.now() - seconds))
    else:
        row = db.query_one(
            "SELECT COALESCE(SUM(units),0) AS u FROM quota_events WHERE provider=? AND created_at>?",
            (provider, db.now() - seconds))
    return int(row["u"]) if row else 0


def breakdown() -> dict:
    """Usage by bucket over the rolling window with budget status."""
    total = usage_since("gemini")
    budgets = {
        "longform": settings.budget_longform,
        "shorts": settings.budget_shorts,
        "reserve": settings.budget_reserve,
    }
    # Internal allowance: budget% applies to the operator-configured monthly
    # allowance if set, otherwise we track share of observed usage.
    allowance_row = db.query_one("SELECT value FROM settings_kv WHERE key='gemini_allowance_units'")
    allowance = int(allowance_row["value"]) if allowance_row else 0

    out = {"window_seconds": WINDOW_SECONDS, "gemini_units_total": total,
           "allowance_units": allowance, "budgets_percent": budgets, "buckets": {}}
    for bucket in ("longform", "shorts", "reserve"):
        used = usage_since("gemini", bucket=bucket)
        share = round(used / total * 100, 1) if total else 0.0
        limit_units = int(allowance * budgets[bucket] / 100) if allowance else 0
        out["buckets"][bucket] = {
            "units": used, "share_percent": share, "budget_percent": budgets[bucket],
            "limit_units": limit_units or None,
            "exceeded": bool(limit_units and used >= limit_units),
        }
    # Low-quota warning when any bucket is at/over 90% of its internal limit
    for name, b in out["buckets"].items():
        if b["limit_units"] and b["units"] >= 0.9 * b["limit_units"]:
            b["low"] = True
    return out


def quota_sufficient(bucket: str = "longform") -> bool:
    """False when the bucket's internal limit is exhausted -> pause safely."""
    b = breakdown()["buckets"].get(bucket)
    if not b or not b.get("limit_units"):
        return True
    return b["units"] < b["limit_units"]


async def review() -> dict:
    """Periodic quota review: alert on low quota, keep reserve intact."""
    status = breakdown()
    for name, b in status["buckets"].items():
        if b.get("exceeded"):
            await notify("warning", "QUOTA_EXCEEDED",
                         f"Gemini internal budget exceeded for '{name}' "
                         f"({b['units']}/{b['limit_units']} units). Production of that bucket is paused.",
                         b)
        elif b.get("low"):
            await notify("warning", "QUOTA_LOW",
                         f"Gemini internal budget for '{name}' at {b['share_percent']}% of usage "
                         f"({b['units']}/{b['limit_units']} units).", b)
    # Reserve protection: if reserve bucket is touched at all, flag it.
    if status["buckets"]["reserve"]["units"] > 0:
        log.warning("emergency reserve bucket consumed: %s units", status["buckets"]["reserve"]["units"])
    return status


def set_allowance(units: int) -> None:
    db.execute(
        """INSERT INTO settings_kv(key, value, updated_at) VALUES ('gemini_allowance_units', ?, ?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        (str(int(units)), db.iso()))
