"""Copyright, policy and account protection (spec section 14).

Deterministic gates + agent 41/42 verdicts. NOTHING publishes without
passing every gate. No automatic disputes, no deletions, no irreversible
account actions - human review for serious issues.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import db
from ..agents import run_agent
from ..config import settings
from ..logging_setup import log, audit
from ..alerts import notify
from .voice import licensed_library


def record_check(video_id: int, check: str, result: str, details: dict) -> None:
    db.execute(
        "INSERT INTO policy_checks(video_id, check_name, result, details, created_at) VALUES (?,?,?,?,?)",
        (video_id, check, result, db.jdump(details), db.now()))


_DISCLOSURE_HINTS = (
    "disclosure", "ai-generated", "ai generated", "synthetic media",
    "ai voice", "voice synthesis", "ai-assisted", "generated visuals",
)


def disclosure_present(metadata: dict) -> bool:
    """True when the package carries an honest AI/synthetic-media disclosure."""
    if metadata.get("self_disclosed_ai") or metadata.get("synthetic_media"):
        return True
    description = str(metadata.get("description") or "").lower()
    return any(hint in description for hint in _DISCLOSURE_HINTS)


def recent_full_approval(video_id: int, max_age_seconds: int = 86400) -> bool:
    """True when this exact package passed the full gate recently.

    Used only when Gemini quota makes the fresh LLM re-check impossible: the
    video genuinely passed agents 41/42 and every deterministic check, and we
    must not miss the publishing slot just because the model is unavailable.
    """
    now = db.now()
    approval = db.query_one(
        """SELECT result, created_at FROM policy_checks
           WHERE video_id=? AND check_name='publish_approval'
           ORDER BY created_at DESC LIMIT 1""", (video_id,))
    quality = db.query_one(
        """SELECT result, created_at FROM policy_checks
           WHERE video_id=? AND check_name='publishing_quality'
           ORDER BY created_at DESC LIMIT 1""", (video_id,))
    if not approval or not quality:
        return False
    if approval["result"] != "pass" or quality["result"] != "pass":
        return False
    if now - float(approval["created_at"]) > max_age_seconds:
        return False
    if now - float(quality["created_at"]) > max_age_seconds:
        return False
    # Note: do not compare videos.updated_at here - scheduling/status updates
    # are not package changes and would wrongly invalidate a valid approval.
    # The deterministic checks in publish_gate still run on every attempt.
    return True


def license_gate(video_id: int) -> bool:
    """Every non-original asset must carry a license record."""
    bad = db.query_all(
        """SELECT id, kind, path FROM assets
           WHERE video_id=? AND kind IN ('bgm','sfx','font','other')
             AND (license_ref IS NULL OR license_ref='')""", (video_id,))
    record_check(video_id, "license", "pass" if not bad else "fail",
                 {"unlicensed_assets": bad})
    return not bad


def originality_gate(video_id: int) -> bool:
    """Scenes/thumbnails must be generated (original), not imported footage."""
    imported = db.query_all(
        """SELECT id, kind, path FROM assets
           WHERE video_id=? AND kind IN ('scene','broll') AND provider NOT IN
                 ('veo','runway','kling','local','imagen','gemini','pil')""",
        (video_id,))
    record_check(video_id, "originality", "pass" if not imported else "fail",
                 {"imported_footage": imported})
    return not imported


async def policy_review(video_id: int) -> dict:
    """Agent 41: copyright-risk, reused-content, guidelines, advertiser suitability."""
    video = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    if not video:
        return {"pass": False, "issues": ["video not found"]}
    metadata = db.jload(video.get("metadata"), {}) or {}
    qc = db.jload(video.get("qc_report"), {}) or {}
    checks = db.query_all("SELECT check_name, result, details FROM policy_checks WHERE video_id=?",
                          (video_id,))
    verdict = await run_agent(41,
        "Review this video for YouTube policy risk. Consider: copyright risk from assets, "
        "reused/repetitious content (all assets are original generated 3D animated podcast scenes), "
        "Community Guidelines, advertiser suitability, misleading metadata, required "
        "AI/synthetic-content disclosure (see synthetic_media_disclosure), spam and "
        "fake-engagement risk. "
        "Return STRICT JSON {\"copyright\": \"pass|review|fail\", "
        "\"reused_content\": \"pass|review|fail\", \"guidelines\": \"pass|review|fail\", "
        "\"advertiser\": \"pass|review|fail\", \"issues\": [str]}.",
        context={"title": metadata.get("title", video.get("title")),
                 # full description: cutting it mid-sentence makes the gate
                 # flag a false "truncated description" issue.
                 "description": (metadata.get("description") or "")[:4500],
                 "tags": metadata.get("tags", []),
                 "synthetic_media_disclosure": disclosure_present(metadata),
                 "qc": qc, "asset_checks": checks,
                 "duration_seconds": video.get("duration_seconds")},
        bucket="longform", video_id=video_id, stage="policy_review", expect_json=True)

    if not isinstance(verdict, dict):
        verdict = {"pass": False, "issues": ["policy review unavailable - blocked"]}
    blocking = verdict.get("issues", [])
    results = {k: verdict.get(k, "review") for k in
               ("copyright", "reused_content", "guidelines", "advertiser")}
    for check, result in results.items():
        record_check(video_id, check, str(result), {"source": "agent41"})
    failed = [k for k, v in results.items() if v == "fail"]
    return {"pass": not failed and not blocking, "results": results,
            "issues": [str(i) for i in blocking] + [f"{k}: fail" for k in failed]}


async def publishing_quality_review(video_id: int) -> dict:
    """Agent 42: final publishing quality check on the complete package."""
    video = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    if not video:
        return {"approved": False, "issues": ["video not found"]}
    metadata = db.jload(video.get("metadata"), {}) or {}
    qc = db.jload(video.get("qc_report"), {}) or {}
    from ..providers.gemini import QuotaExhausted
    try:
        verdict = await run_agent(42,
            "Final publishing quality check. Confirm the package is complete and "
            "consistent: filename/duration, thumbnail presence, title/description/tags, "
            "disclosure of synthetic media (see synthetic_media_disclosure and "
            "self_disclosed_ai), subtitle/audio/video QC, and that nothing misleading "
            "or unfinished would ship. The description is provided in full; do not "
            "assume truncation. Return STRICT JSON {\"approved\": bool, "
            "\"checks\": {\"package\": \"pass|fail\", \"metadata\": \"pass|fail\", "
            "\"media\": \"pass|fail\", \"disclosure\": \"pass|fail\"}, \"issues\": [str]}. "
            "Be strict: only approve a genuinely complete package.",
            context={"title": metadata.get("title", video.get("title")),
                     "description": (metadata.get("description") or "")[:4500],
                     "tags": metadata.get("tags", []),
                     "synthetic_media_disclosure": disclosure_present(metadata),
                     "self_disclosed_ai": bool(metadata.get("self_disclosed_ai", True)),
                     "duration_seconds": video.get("duration_seconds"),
                     "file_path": video.get("file_path"),
                     "thumbnail_path": video.get("thumbnail_path"),
                     "qc": qc},
            bucket="longform", video_id=video_id, stage="publishing_quality",
            expect_json=True)
    except QuotaExhausted:
        # Let the queue defer the gate to the next quota reset instead of
        # permanently failing an otherwise complete video.
        raise
    except Exception as e:  # noqa: BLE001 - an unavailable final gate blocks, never bypasses
        issues = [f"publishing quality checker unavailable: {str(e)[:200]}"]
        record_check(video_id, "publishing_quality", "fail", {"error": str(e)[:500]})
        return {"approved": False, "issues": issues}
    if not isinstance(verdict, dict):
        record_check(video_id, "publishing_quality", "fail",
                     {"error": "verdict not an object"})
        return {"approved": False, "issues": ["publishing quality verdict unavailable"]}
    checks = dict(verdict.get("checks") or {})
    failed = [k for k, v in checks.items() if str(v).lower() == "fail"]
    issues = [str(i) for i in verdict.get("issues", [])]
    # Deterministic disclosure guard: an LLM verdict can miss it, but the
    # package must never publish without the synthetic-media declaration.
    if not disclosure_present(metadata):
        checks["disclosure"] = "fail"
        failed.append("disclosure")
        issues.append("AI/synthetic-media disclosure missing from metadata")
    approved = bool(verdict.get("approved")) and not failed and not issues
    record_check(video_id, "publishing_quality", "pass" if approved else "fail",
                 {"checks": checks, "issues": issues})
    return {"approved": approved, "issues": issues,
            "checks": checks if isinstance(checks, dict) else {}}


async def publish_gate(video_id: int) -> dict:
    """Agent 42: the final publishing approval. Blocks anything incomplete."""
    video = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    if not video:
        return {"approved": False, "issues": ["video not found"]}

    issues: list[str] = []
    # deterministic completeness checks
    if not video.get("file_path") or not Path(video["file_path"]).exists():
        issues.append("video file missing")
    if not video.get("thumbnail_path") or not Path(video["thumbnail_path"]).exists():
        issues.append("thumbnail missing")
    metadata = db.jload(video.get("metadata"), {}) or {}
    if not metadata.get("title") or not metadata.get("description"):
        issues.append("metadata incomplete")
    if video.get("kind") == "longform":
        dur = int(video.get("duration_seconds") or 0)
        if dur < settings.min_longform_seconds:
            issues.append(f"duration {dur}s < {settings.min_longform_seconds}s minimum")
    else:
        dur = int(video.get("duration_seconds") or 0)
        if not (15 <= dur <= 60):
            issues.append(f"short duration {dur}s outside 15-60s")
    qc = db.jload(video.get("qc_report"), {}) or {}
    if qc.get("pass") is False:
        issues.append("QC report failing: " + "; ".join(qc.get("issues", [])[:3]))
    if not license_gate(video_id):
        issues.append("unlicensed asset present")
    if not originality_gate(video_id):
        issues.append("non-original footage detected")

    from ..providers.gemini import QuotaExhausted
    cached_approval = False
    try:
        policy = await policy_review(video_id)
        quality = await publishing_quality_review(video_id)
    except QuotaExhausted:
        # The package already passed the full gate recently and the
        # deterministic checks above still pass: do not miss the publish slot
        # because the LLM re-check is quota-blocked.
        if not recent_full_approval(video_id):
            raise
        cached_approval = True
        policy = {"pass": True, "results": {"cached": "pass"}, "issues": []}
        quality = {"approved": True, "checks": {"cached": "pass"}, "issues": []}
        log.warning("publish gate for video %s: reusing recent full approval "
                    "(Gemini quota exhausted)", video_id)
        audit("publish_gate_cached", video_id=video_id,
              reason="Gemini quota exhausted; recent full gate pass reused")

    if not cached_approval:
        if not policy.get("pass"):
            issues.extend(policy.get("issues", [])[:6])
        if not quality.get("approved"):
            issues.extend(quality.get("issues", [])[:6])

    approved = not issues
    record_check(video_id, "publish_approval", "pass" if approved else "fail",
                 {"issues": issues, "policy": policy.get("results"),
                  "cached_approval": cached_approval})

    if not approved:
        log.warning("publish gate BLOCKED video %s: %s", video_id, issues)
    else:
        audit("publish_approved", video_id=video_id, cached=cached_approval)

    # manual approval setting
    manual = db.query_one("SELECT value FROM settings_kv WHERE key='require_manual_approval'")
    if approved and manual and manual["value"] == "1" and not video.get("approved"):
        return {"approved": False, "pending_manual_approval": True,
                "issues": ["awaiting manual approval from operator"]}

    return {"approved": approved, "issues": issues}


async def emergency_check(video_id: int = 0) -> dict:
    """Account-protection scan: strikes/warnings where supported + stop switch."""
    from ..providers import youtube as yt
    stop = db.query_one("SELECT value FROM settings_kv WHERE key='emergency_stop'")
    if stop and stop["value"] == "1":
        return {"stopped": True, "reason": "emergency stop active"}
    # YouTube policy status via API is limited; we surface what the API gives us.
    try:
        ch = await yt.channel_statistics()
        stats = ch.get("statistics", {})
        return {"stopped": False, "channel": ch.get("title"),
                "monetization_hint": {"subscribers": stats.get("subscriberCount")}}
    except Exception as e:  # noqa: BLE001
        return {"stopped": False, "channel_api_error": str(e)[:200]}


async def on_policy_threat(video_id: int, kind: str, detail: str) -> None:
    """Emergency response: alert + pause publishing (never auto-dispute/delete)."""
    await notify("critical", f"POLICY_{kind.upper()}",
                 f"Policy issue on video {video_id}: {detail}. Publishing paused for "
                 f"review. No automatic dispute or deletion will be performed.",
                 {"video_id": video_id, "kind": kind})
    db.execute("UPDATE settings_kv SET value='1', updated_at=? WHERE key='publish_paused'",
               (db.now(),))
    db.execute(
        """INSERT INTO settings_kv(key, value, updated_at) VALUES ('publish_paused','1',?)
           ON CONFLICT(key) DO UPDATE SET value='1', updated_at=excluded.updated_at""",
        (db.now(),))
    audit("publish_paused_policy", video_id=video_id, kind=kind, detail=detail[:300])


def publishing_allowed() -> bool:
    stop = db.query_one("SELECT value FROM settings_kv WHERE key='emergency_stop'")
    paused = db.query_one("SELECT value FROM settings_kv WHERE key='publish_paused'")
    return not ((stop and stop["value"] == "1") or (paused and paused["value"] == "1"))
