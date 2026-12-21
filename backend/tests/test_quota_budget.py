"""Free-tier Gemini request budget: cap, model rotation, deferral."""
import asyncio
import time

import pytest

from app import db, quota
from app.config import settings
from app.providers import gemini


@pytest.fixture(autouse=True)
def _clean_quota():
    db.execute("DELETE FROM quota_events WHERE provider='gemini'")
    db.execute("DELETE FROM settings_kv WHERE key LIKE 'gemini_cooldown:%'")
    gemini._COOLDOWNS.clear()
    yield
    db.execute("DELETE FROM quota_events WHERE provider='gemini'")
    db.execute("DELETE FROM settings_kv WHERE key LIKE 'gemini_cooldown:%'")
    gemini._COOLDOWNS.clear()


def _ok():
    return {"candidates": [{"content": {"parts": [{"text": "OK"}]}}],
            "usageMetadata": {"totalTokenCount": 0}}


def test_daily_cap_rotates_to_next_model(monkeypatch):
    old = settings.gemini_daily_requests_per_model
    object.__setattr__(settings, "gemini_daily_requests_per_model", 1)
    try:
        quota.record_usage("gemini", "longform", "seed", 0, model="m1")
        calls = []

        async def fake_post(url, payload, timeout=120, headers=None):
            calls.append(url.rsplit("/", 1)[-1].split(":")[0])
            return _ok()

        monkeypatch.setattr(gemini, "_post", fake_post)
        out = asyncio.run(gemini.generate_text("hi", model="m1,m2", max_retries=1))
        assert out == "OK"
        assert calls == ["m2"]  # m1 is at its daily cap
        assert quota.gemini_requests_today("m2") == 1
    finally:
        object.__setattr__(settings, "gemini_daily_requests_per_model", old)


def test_all_models_at_cap_raise_quota_exhausted(monkeypatch):
    old = settings.gemini_daily_requests_per_model
    object.__setattr__(settings, "gemini_daily_requests_per_model", 1)
    calls = []

    async def fake_post(url, payload, timeout=120, headers=None):
        calls.append(url)
        return _ok()

    async def _no_fallback(*args, **kwargs):
        return None

    monkeypatch.setattr(gemini, "_post", fake_post)
    for name in ("_openai_fallback", "_groq_fallback", "_cloudflare_fallback",
                 "_hf_fallback", "_sambanova_fallback", "_mistral_fallback"):
        monkeypatch.setattr(gemini, name, _no_fallback)
    try:
        quota.record_usage("gemini", "longform", "seed", 0, model="m1")
        quota.record_usage("gemini", "longform", "seed", 0, model="m2")
        with pytest.raises(gemini.QuotaExhausted) as ei:
            asyncio.run(gemini.generate_text("hi", model="m1,m2", max_retries=1))
        assert calls == []  # no network calls were spent
        assert ei.value.reset_at > time.time()
        assert "free-tier" in str(ei.value).lower()
    finally:
        object.__setattr__(settings, "gemini_daily_requests_per_model", old)


def test_optional_reserve_leaves_budget_for_critical_calls():
    old_cap = settings.gemini_daily_requests_per_model
    old_res = settings.gemini_critical_reserve
    object.__setattr__(settings, "gemini_daily_requests_per_model", 2)
    object.__setattr__(settings, "gemini_critical_reserve", 1)
    try:
        quota.record_usage("gemini", "longform", "seed", 0, model="m1")
        # one call left: normal agents may take it, optional agents may not
        assert quota.gemini_model_can_call("m1") is True
        assert quota.gemini_model_can_call("m1", reserve=1) is False
    finally:
        object.__setattr__(settings, "gemini_daily_requests_per_model", old_cap)
        object.__setattr__(settings, "gemini_critical_reserve", old_res)


def test_budget_status_reports_reset_and_remaining():
    old = settings.gemini_daily_requests_per_model
    object.__setattr__(settings, "gemini_daily_requests_per_model", 20)
    try:
        quota.record_usage("gemini", "longform", "seed", 0, model="m1")
        status = quota.gemini_budget_status(["m1", "m2"])
        assert status["models"]["m1"]["used"] == 1
        assert status["models"]["m1"]["remaining"] == 19
        assert status["models"]["m2"]["remaining"] == 20
        assert status["reset_in_seconds"] >= 0
    finally:
        object.__setattr__(settings, "gemini_daily_requests_per_model", old)
