"""API surface: auth, status, settings, emergency stop, agent matrix."""
import asyncio

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)  # no lifespan => background scheduler/orchestrator stay off


def _login() -> dict:
    r = client.post("/api/auth/login", json={"username": "tester", "password": "tester-pass-123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_health_no_auth():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["agents"] == 50


def test_login_rejects_bad_password():
    r = client.post("/api/auth/login", json={"username": "tester", "password": "nope"})
    assert r.status_code == 401


def test_login_rate_limited_after_repeated_failures():
    from app.api import routes
    routes._login_failures.clear()
    try:
        for _ in range(5):
            r = client.post("/api/auth/login",
                            json={"username": "tester", "password": "nope"})
            assert r.status_code == 401
        # even a correct password is rejected while the lockout is active
        r = client.post("/api/auth/login",
                        json={"username": "tester", "password": "tester-pass-123"})
        assert r.status_code == 429
        assert int(r.headers["Retry-After"]) > 0
    finally:
        routes._login_failures.clear()


def test_protected_routes_require_token():
    for path in ("/api/status/overview", "/api/agents", "/api/videos", "/api/jobs"):
        assert client.get(path).status_code == 401, path


def test_overview_with_token():
    h = _login()
    r = client.get("/api/status/overview", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["project"] == "I'M PSYCHOLIC"
    assert "schedules" in body and body["schedules"]["tz"] == "Asia/Kolkata"
    assert "quota" in body and "buckets" in body["quota"]
    assert body["emergency_stop"] is False


def test_agents_endpoint_returns_exactly_50():
    h = _login()
    r = client.get("/api/agents", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 50
    assert len(body["agents"]) == 50
    ids = [a["id"] for a in body["agents"]]
    assert ids == list(range(1, 51))


def test_emergency_stop_toggle_and_reset():
    h = _login()
    r = client.put("/api/settings", json={"emergency_stop": True}, headers=h)
    assert r.status_code == 200
    ov = client.get("/api/status/overview", headers=h).json()
    assert ov["emergency_stop"] is True
    # resume so later tests/sessions are not left stopped
    r = client.put("/api/settings", json={"emergency_stop": False}, headers=h)
    assert r.status_code == 200
    ov = client.get("/api/status/overview", headers=h).json()
    assert ov["emergency_stop"] is False


def test_production_paused_toggle():
    h = _login()
    r = client.put("/api/settings", json={"production_paused": True}, headers=h)
    assert r.status_code == 200
    ov = client.get("/api/status/overview", headers=h).json()
    assert ov["production_paused"] is True
    # select_and_start must not start new production while paused
    from app import db
    from app.orchestrator import h_select
    out = asyncio.run(h_select({}, {}))
    assert "paused" in str(out.get("skipped", ""))
    # resume so later tests are not left paused
    client.put("/api/settings", json={"production_paused": False}, headers=h)
    ov = client.get("/api/status/overview", headers=h).json()
    assert ov["production_paused"] is False


def test_shorts_times_validation():
    h = _login()
    r = client.put("/api/settings", json={"shorts_publish_times": ["09:30", "bogus", "25:99"]},
                   headers=h)
    assert r.status_code == 200
    assert r.json()["changed"]["shorts_publish_times"] == ["09:30"]
    # clear afterwards
    client.put("/api/settings", json={"shorts_publish_times": []}, headers=h)


def test_providers_endpoint_reports_ffmpeg_and_chain():
    h = _login()
    r = client.get("/api/providers", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert "ffmpeg" in body and "ffmpeg version" in body["ffmpeg"]
    assert body["gemini"]["ok"] is False  # no key in test env
    chain = [c["name"] for c in body["video_chain"]]
    assert chain[0] == "local"


def test_quota_and_alerts_endpoints():
    h = _login()
    assert client.get("/api/quota", headers=h).status_code == 200
    assert client.get("/api/alerts", headers=h).status_code == 200
    assert client.get("/api/topics", headers=h).status_code == 200
    assert client.get("/api/videos", headers=h).status_code == 200
    assert client.get("/api/analytics", headers=h).status_code == 200


def test_settings_get_has_no_secret():
    h = _login()
    body = client.get("/api/settings", headers=h).json()
    assert "app_secret" not in body["kv"]
