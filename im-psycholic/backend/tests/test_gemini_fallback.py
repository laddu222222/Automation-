"""Gemini model fallback + quota cooldown circuit breaker (mocked transport)."""
import time

import pytest

from app import db
from app.providers import gemini


@pytest.fixture(autouse=True)
def _clean_state():
    db.execute("DELETE FROM settings_kv WHERE key LIKE 'gemini_cooldown:%'")
    gemini._COOLDOWNS.clear()
    yield
    db.execute("DELETE FROM settings_kv WHERE key LIKE 'gemini_cooldown:%'")
    gemini._COOLDOWNS.clear()


async def _no_fallback(*args, **kwargs):
    return None


_FALLBACK_NAMES = [
    "_openai_fallback", "_groq_fallback", "_cloudflare_fallback",
    "_hf_fallback", "_sambanova_fallback", "_mistral_fallback",
]


def _disable_external_fallbacks(monkeypatch):
    """Patch all non-Gemini fallback providers to return None."""
    for name in _FALLBACK_NAMES:
        monkeypatch.setattr(gemini, name, _no_fallback)


def _ok(text="OK"):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"totalTokenCount": 0}}


def test_falls_through_on_daily_quota(monkeypatch):
    calls = []

    async def fake_post(url, payload, timeout=120, headers=None):
        name = url.rsplit("/", 1)[-1].split(":")[0]
        calls.append(name)
        if name == "m1":
            raise gemini.ProviderError(
                'Gemini HTTP 429: {"error": {"message": "per day limit exceeded. '
                'Please retry in 3600s", "status": "RESOURCE_EXHAUSTED"}}',
                retryable=True, status=429)
        return _ok()

    monkeypatch.setattr(gemini, "_post", fake_post)
    out = gemini.generate_text
    import asyncio
    assert asyncio.run(gemini.generate_text("hi", model="m1,m2", max_retries=1)) == "OK"
    assert calls == ["m1", "m2"]
    # m1 must now be on cooldown (persisted), m2 not
    assert gemini._cooldown_until("m1") > time.time()
    row = db.query_one("SELECT value FROM settings_kv WHERE key='gemini_cooldown:m1'")
    assert row is not None


def test_cooldown_model_is_skipped_without_network(monkeypatch):
    calls = []

    async def fake_post(url, payload, timeout=120, headers=None):
        calls.append(url.rsplit("/", 1)[-1].split(":")[0])
        return _ok()

    monkeypatch.setattr(gemini, "_post", fake_post)
    gemini._set_cooldown("m1", 600)
    import asyncio
    asyncio.run(gemini.generate_text("hi", model="m1,m2", max_retries=1))
    assert calls == ["m2"]  # m1 skipped entirely


def test_retired_model_gets_24h_cooldown(monkeypatch):
    async def fake_post(url, payload, timeout=120, headers=None):
        raise gemini.ProviderError("Gemini HTTP 404: model retired", status=404)

    monkeypatch.setattr(gemini, "_post", fake_post)
    _disable_external_fallbacks(monkeypatch)
    import asyncio
    with pytest.raises(gemini.ProviderError):
        asyncio.run(gemini.generate_text("hi", model="m1", max_retries=1))
    remaining = gemini._cooldown_until("m1") - time.time()
    assert remaining > 23 * 3600


def test_auth_error_raises_immediately(monkeypatch):
    calls = []

    async def fake_post(url, payload, timeout=120, headers=None):
        calls.append(url)
        raise gemini.ProviderError("Gemini HTTP 403: key invalid", status=403)

    monkeypatch.setattr(gemini, "_post", fake_post)
    import asyncio
    with pytest.raises(gemini.ProviderError):
        asyncio.run(gemini.generate_text("hi", model="m1,m2,m3", max_retries=3))
    assert len(calls) == 1  # no pointless retries across models


def test_all_models_exhausted_reports_cooldown(monkeypatch):
    async def fake_post(url, payload, timeout=120, headers=None):
        raise gemini.ProviderError(
            'Gemini HTTP 429: per day limit exceeded. Please retry in 120s',
            retryable=True, status=429)

    monkeypatch.setattr(gemini, "_post", fake_post)
    _disable_external_fallbacks(monkeypatch)
    import asyncio
    with pytest.raises(gemini.ProviderError) as ei:
        asyncio.run(gemini.generate_text("hi", model="m1,m2", max_retries=1))
    assert "cooldown" in str(ei.value)


def test_run_agent_records_job_id_and_tokens(monkeypatch):
    """agent_runs must carry job_id and token counts for each execution."""
    import asyncio

    from app import agents

    async def fake_post(url, payload, timeout=120, headers=None):
        return {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}],
                "usageMetadata": {"promptTokenCount": 11,
                                  "candidatesTokenCount": 7,
                                  "totalTokenCount": 18}}

    monkeypatch.setattr(gemini, "_post", fake_post)
    token = agents.current_job_id.set(4321)
    try:
        out = asyncio.run(agents.run_agent(3, "unit token test", expect_json=True,
                                           stage="unit_tokens"))
    finally:
        agents.current_job_id.reset(token)
    assert out == {"ok": True}
    row = db.query_one(
        "SELECT job_id, tokens_in, tokens_out FROM agent_runs "
        "WHERE agent_id=3 AND input_summary LIKE 'unit token test%' "
        "ORDER BY id DESC LIMIT 1")
    assert row is not None
    assert row["job_id"] == 4321
    assert row["tokens_in"] == 11
    assert row["tokens_out"] == 7
