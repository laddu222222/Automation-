"""Gemini multi-key rotation, per-key quota accounting and image routing."""
import asyncio

import pytest

from app import db, quota
from app.config import settings
from app.providers import gemini, image_router, pollinations, stock, cloudflare_image, fal_media


@pytest.fixture(autouse=True)
def _clean_state():
    db.execute("DELETE FROM quota_events WHERE provider='gemini'")
    db.execute("DELETE FROM settings_kv WHERE key LIKE 'gemini_cooldown:%'")
    db.execute("DELETE FROM settings_kv WHERE key LIKE 'gemini_key_cooldown:%'")
    gemini._COOLDOWNS.clear()
    gemini._KEY_COOLDOWNS.clear()
    yield
    db.execute("DELETE FROM quota_events WHERE provider='gemini'")
    db.execute("DELETE FROM settings_kv WHERE key LIKE 'gemini_cooldown:%'")
    db.execute("DELETE FROM settings_kv WHERE key LIKE 'gemini_key_cooldown:%'")
    gemini._COOLDOWNS.clear()
    gemini._KEY_COOLDOWNS.clear()


def _ok(text="OK"):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"totalTokenCount": 0}}


def test_rotation_to_second_key_on_daily_cap(monkeypatch):
    monkeypatch.setattr(gemini, "_api_keys", lambda: ["key-one", "key-two"])
    calls = []

    async def fake_post(url, payload, timeout=120, headers=None):
        key = (headers or {}).get("x-goog-api-key")
        keyname = {"key-one": "one", "key-two": "two"}.get(key, key)
        calls.append(keyname)
        if keyname == "one":
            raise gemini.ProviderError(
                'Gemini HTTP 429: per day limit exceeded. Please retry in 3600s',
                retryable=True, status=429)
        return _ok()

    monkeypatch.setattr(gemini, "_post", fake_post)
    assert asyncio.run(gemini.generate_text("hi", model="m1", max_retries=1)) == "OK"
    assert calls == ["one", "two"]
    # the second key's usage is recorded against its own fingerprint
    row = db.query_one(
        "SELECT COUNT(*) AS c FROM quota_events WHERE provider='gemini' "
        "AND model='m1' AND key_id=?",
        (gemini._key_id("key-two"),))
    assert row["c"] == 1


def test_rotation_to_second_key_on_auth_error(monkeypatch):
    monkeypatch.setattr(gemini, "_api_keys", lambda: ["bad-key", "good-key"])
    calls = []

    async def fake_post(url, payload, timeout=120, headers=None):
        key = (headers or {}).get("x-goog-api-key")
        calls.append(gemini._key_id(key))
        if key == "bad-key":
            raise gemini.ProviderError("Gemini HTTP 403: key revoked", status=403)
        return _ok("ROTATED")

    monkeypatch.setattr(gemini, "_post", fake_post)
    out = asyncio.run(gemini.generate_text("hi", model="m1", max_retries=1))
    assert out == "ROTATED"
    assert calls == [gemini._key_id("bad-key"), gemini._key_id("good-key")]
    assert not gemini._key_available(gemini._key_id("bad-key"))


def test_per_key_daily_cap_is_independent(monkeypatch):
    old = settings.gemini_daily_requests_per_model
    object.__setattr__(settings, "gemini_daily_requests_per_model", 1)
    try:
        kid1 = gemini._key_id("key-one")
        kid2 = gemini._key_id("key-two")
        quota.record_usage("gemini", "longform", "seed", 0, model="m1", key_id=kid1)
        assert quota.gemini_model_can_call("m1", key_id=kid1) is False
        assert quota.gemini_model_can_call("m1", key_id=kid2) is True
        assert quota.gemini_requests_today("m1") == 1  # aggregate
    finally:
        object.__setattr__(settings, "gemini_daily_requests_per_model", old)


def test_image_router_prefers_cloudflare(monkeypatch, tmp_path):
    calls = []

    async def fake_cloudflare(prompt, **kw):
        calls.append("cloudflare")
        return kw["out_path"]

    async def fake_gemini(prompt, **kw):
        calls.append("gemini")
        return kw["out_path"]

    monkeypatch.setattr(cloudflare_image, "available", lambda: True)
    monkeypatch.setattr(cloudflare_image, "generate_image", fake_cloudflare)
    monkeypatch.setattr(gemini, "generate_image", fake_gemini)
    out = asyncio.run(image_router.generate_image(
        "test", out_path=str(tmp_path / "x.png"), aspect="16:9"))
    assert out and calls == ["cloudflare"]


def test_image_router_reference_jumps_to_conditioned_providers(monkeypatch, tmp_path):
    """With a reference frame, Gemini/FAL (img2img capable) go before Cloudflare."""
    calls = []

    async def fake_gemini(prompt, **kw):
        calls.append(("gemini", kw.get("reference_path")))
        return None

    async def fake_fal(prompt, **kw):
        calls.append(("fal", kw.get("reference_path")))
        return None

    async def fake_cloudflare(prompt, **kw):
        calls.append(("cloudflare", kw.get("reference_path")))
        return kw["out_path"]

    old_order = settings.image_provider_order
    object.__setattr__(settings, "image_provider_order", ("cloudflare", "gemini", "fal"))
    monkeypatch.setattr(gemini, "generate_image", fake_gemini)
    monkeypatch.setattr(fal_media, "available", lambda: True)
    monkeypatch.setattr(fal_media, "generate_image", fake_fal)
    monkeypatch.setattr(cloudflare_image, "available", lambda: True)
    monkeypatch.setattr(cloudflare_image, "generate_image", fake_cloudflare)
    try:
        out = asyncio.run(image_router.generate_image(
            "test", out_path=str(tmp_path / "x.png"), aspect="16:9",
            reference_path="/tmp/ref.png"))
    finally:
        object.__setattr__(settings, "image_provider_order", old_order)
    assert out and [c[0] for c in calls] == ["gemini", "fal", "cloudflare"]
    # conditioned providers receive the reference, Cloudflare cannot use it
    refs = dict(calls)
    assert refs["gemini"] == refs["fal"] == "/tmp/ref.png"
    assert refs["cloudflare"] is None


def test_image_router_falls_back_to_gemini(monkeypatch, tmp_path):
    calls = []

    async def fake_cloudflare(prompt, **kw):
        calls.append("cloudflare")
        return None

    async def fake_gemini(prompt, **kw):
        calls.append("gemini")
        return kw["out_path"]

    monkeypatch.setattr(cloudflare_image, "available", lambda: True)
    monkeypatch.setattr(cloudflare_image, "generate_image", fake_cloudflare)
    monkeypatch.setattr(gemini, "generate_image", fake_gemini)
    out = asyncio.run(image_router.generate_image(
        "test", out_path=str(tmp_path / "x.png"), aspect="16:9"))
    assert out and calls == ["cloudflare", "gemini"]



def test_pollinations_rejects_non_image_payload():
    assert pollinations._looks_like_image(b"\xff\xd8\xff" + b"0" * 2000) is True
    assert pollinations._looks_like_image(b'{"error": "busy"}' * 200) is False


def test_stock_is_dormant_without_keys():
    assert stock.providers() == []
    assert stock.available() is False
