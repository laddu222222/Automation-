"""Deterministic policy gates (the LLM review path is exercised in integration)."""
import asyncio

from app import db
from app.engines import policy


def _mk_video(status="ready_to_publish", kind="longform") -> int:
    return db.execute(
        """INSERT INTO videos(kind, status, stage, title, file_path, thumbnail_path,
               duration_seconds, metadata, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (kind, status, "ready", "Test", "/nonexistent.mp4", "/nonexistent.png",
         600, '{"title":"T","description":"D"}', db.now(), db.now()))


def _clear_emergency():
    db.execute("DELETE FROM settings_kv WHERE key IN "
               "('emergency_stop','publish_paused','require_manual_approval')")


def test_license_gate_pass_with_recorded_asset():
    vid = _mk_video()
    db.execute(
        "INSERT INTO assets(video_id, kind, path, provider, license_ref, created_at) "
        "VALUES (?,?,?,?,?,?)", (vid, "bgm", "/x/track.mp3", "local-licensed",
                                 "CC0-1.0", db.now()))
    assert policy.license_gate(vid) is True
    row = db.query_one("SELECT result FROM policy_checks WHERE video_id=? AND check_name='license'",
                       (vid,))
    assert row["result"] == "pass"


def test_license_gate_fails_without_license_record():
    vid = _mk_video()
    db.execute(
        "INSERT INTO assets(video_id, kind, path, provider, license_ref, created_at) "
        "VALUES (?,?,?,?,?,?)", (vid, "bgm", "/x/track.mp3", "local-licensed",
                                 None, db.now()))
    assert policy.license_gate(vid) is False


def test_originality_gate_rejects_imported_footage():
    vid = _mk_video()
    db.execute(
        "INSERT INTO assets(video_id, kind, path, provider, license_ref, created_at) "
        "VALUES (?,?,?,?,?,?)", (vid, "scene", "/x/clip.mp4", "random-stock",
                                 None, db.now()))
    assert policy.originality_gate(vid) is False


def test_originality_gate_accepts_generated_scenes():
    vid = _mk_video()
    db.execute(
        "INSERT INTO assets(video_id, kind, path, provider, license_ref, created_at) "
        "VALUES (?,?,?,?,?,?)", (vid, "scene", "/x/clip.mp4", "veo", None, db.now()))
    assert policy.originality_gate(vid) is True


def test_emergency_stop_blocks_publishing():
    _clear_emergency()
    assert policy.publishing_allowed() is True
    db.execute(
        """INSERT INTO settings_kv(key, value, updated_at) VALUES ('emergency_stop','1',?)
           ON CONFLICT(key) DO UPDATE SET value='1'""", (db.iso(),))
    assert policy.publishing_allowed() is False
    _clear_emergency()
    assert policy.publishing_allowed() is True


def test_policy_pause_blocks_publishing():
    _clear_emergency()
    db.execute(
        """INSERT INTO settings_kv(key, value, updated_at) VALUES ('publish_paused','1',?)
           ON CONFLICT(key) DO UPDATE SET value='1'""", (db.iso(),))
    assert policy.publishing_allowed() is False
    _clear_emergency()


def test_disclosure_present_accepts_flag_or_description_line():
    assert policy.disclosure_present({"self_disclosed_ai": True}) is True
    assert policy.disclosure_present(
        {"description": "Disclosure: AI-assisted voice synthesis."}) is True
    assert policy.disclosure_present({"description": "plain description"}) is False


def test_publishing_review_sees_full_description_not_a_cut(monkeypatch):
    full = ("Real opening. " + "Sentence about the topic. " * 60
            + "Disclosure: AI-assisted voice and 3D visuals.")
    vid = db.execute(
        """INSERT INTO videos(kind, status, stage, title, duration_seconds, metadata,
               created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)""",
        ("longform", "producing", "gates", "T", 600,
         db.jdump({"title": "T", "description": full, "tags": ["x"],
                   "self_disclosed_ai": True}), db.now(), db.now()))
    seen = {}

    async def fake_agent(agent_id, prompt, *, context=None, **kw):
        seen["context"] = context
        return {"approved": True,
                "checks": {"package": "pass", "metadata": "pass",
                           "media": "pass", "disclosure": "pass"},
                "issues": []}

    monkeypatch.setattr(policy, "run_agent", fake_agent)
    result = asyncio.run(policy.publishing_quality_review(vid))
    assert result["approved"] is True
    assert seen["context"]["description"] == full
    assert seen["context"]["synthetic_media_disclosure"] is True


def test_publishing_review_blocks_missing_disclosure(monkeypatch):
    vid = _mk_video()

    async def fake_agent(agent_id, prompt, *, context=None, **kw):
        return {"approved": True,
                "checks": {"package": "pass", "metadata": "pass",
                           "media": "pass", "disclosure": "pass"},
                "issues": []}

    monkeypatch.setattr(policy, "run_agent", fake_agent)
    result = asyncio.run(policy.publishing_quality_review(vid))
    assert result["approved"] is False
    assert result["checks"]["disclosure"] == "fail"


def test_publishing_review_propagates_quota_for_deferral(monkeypatch):
    from app.providers.gemini import QuotaExhausted

    vid = _mk_video()

    async def exhausted(agent_id, prompt, *, context=None, **kw):
        raise QuotaExhausted("all keys/model budgets exhausted", reset_at=1.0)

    monkeypatch.setattr(policy, "run_agent", exhausted)
    try:
        asyncio.run(policy.publishing_quality_review(vid))
    except QuotaExhausted:
        pass
    else:  # pragma: no cover - explicit failure message
        raise AssertionError("QuotaExhausted must propagate so the job defers")


def test_publish_gate_reuses_recent_approval_when_quota_exhausted(monkeypatch, tmp_path):
    from app.providers.gemini import QuotaExhausted

    video_file = tmp_path / "final.mp4"
    video_file.write_bytes(b"mp4")
    thumb = tmp_path / "thumb.png"
    thumb.write_bytes(b"png")
    vid = db.execute(
        """INSERT INTO videos(kind, status, stage, title, file_path, thumbnail_path,
               duration_seconds, metadata, qc_report, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        ("longform", "ready_to_publish", "ready", "T", str(video_file), str(thumb),
         600,
         db.jdump({"title": "T", "description": "D\nDisclosure: AI-assisted voice.",
                   "self_disclosed_ai": True}),
         db.jdump({"pass": True, "issues": [], "measurements": {}}),
         db.now(), db.now()))
    policy.record_check(vid, "publishing_quality", "pass",
                        {"checks": {"disclosure": "pass"}})
    policy.record_check(vid, "publish_approval", "pass", {"issues": []})

    async def exhausted(agent_id, prompt, *, context=None, **kw):
        raise QuotaExhausted("quota", reset_at=1.0)

    monkeypatch.setattr(policy, "run_agent", exhausted)
    result = asyncio.run(policy.publish_gate(vid))
    assert result["approved"] is True
    row = db.query_one(
        "SELECT details FROM policy_checks WHERE video_id=? AND check_name='publish_approval' "
        "ORDER BY created_at DESC LIMIT 1", (vid,))
    assert '"cached_approval": true' in row["details"]


def test_publish_gate_does_not_reuse_stale_approval(monkeypatch, tmp_path):
    from app.providers.gemini import QuotaExhausted

    video_file = tmp_path / "final.mp4"
    video_file.write_bytes(b"mp4")
    thumb = tmp_path / "thumb.png"
    thumb.write_bytes(b"png")
    vid = db.execute(
        """INSERT INTO videos(kind, status, stage, title, file_path, thumbnail_path,
               duration_seconds, metadata, qc_report, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        ("longform", "ready_to_publish", "ready", "T", str(video_file), str(thumb),
         600, db.jdump({"title": "T", "description": "D"}),
         db.jdump({"pass": True, "issues": []}), db.now(), db.now()))
    old = db.now() - 2 * 86400
    db.execute(
        """INSERT INTO policy_checks(video_id, check_name, result, details, created_at)
           VALUES (?,?,?,?,?)""",
        (vid, "publishing_quality", "pass", "{}", old))
    db.execute(
        """INSERT INTO policy_checks(video_id, check_name, result, details, created_at)
           VALUES (?,?,?,?,?)""",
        (vid, "publish_approval", "pass", "{}", old))

    async def exhausted(agent_id, prompt, *, context=None, **kw):
        raise QuotaExhausted("quota", reset_at=1.0)

    monkeypatch.setattr(policy, "run_agent", exhausted)
    try:
        asyncio.run(policy.publish_gate(vid))
    except QuotaExhausted:
        pass
    else:  # pragma: no cover
        raise AssertionError("stale gate approval must not be reused")


def test_emergency_check_reports_stop_state():
    _clear_emergency()
    res = asyncio.run(policy.emergency_check())
    assert res["stopped"] is False
    db.execute(
        """INSERT INTO settings_kv(key, value, updated_at) VALUES ('emergency_stop','1',?)
           ON CONFLICT(key) DO UPDATE SET value='1'""", (db.iso(),))
    res = asyncio.run(policy.emergency_check())
    assert res["stopped"] is True
    _clear_emergency()
