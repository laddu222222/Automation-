"""Gemini REST client (text, image, long-running video).

Uses direct REST via httpx (no SDK dependency => fewer version risks).
Every call: records quota usage, applies retries with backoff, and never
fabricates a result - failures raise ProviderError for the orchestrator.
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import hashlib
import re as _re
import time
from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log
from .. import db, quota

BASE = "https://generativelanguage.googleapis.com/v1beta"

# Per (key, model) cooldown timestamps (unix seconds). Persisted in
# settings_kv so a restart does not re-burn a key/model whose daily quota is
# already exhausted. Key ids are short SHA-256 fingerprints (never secrets).
_COOLDOWNS: dict[str, float] = {}

# Keys that returned 401/403 (invalid or revoked) are disabled for a while.
_KEY_COOLDOWNS: dict[str, float] = {}

# Token usage of the most recent successful call, read by the agent runner so
# agent_runs can record prompt/completion tokens per execution.
_LAST_USAGE: contextvars.ContextVar[dict] = contextvars.ContextVar(
    "gemini_last_usage", default={})


def last_usage() -> dict:
    return _LAST_USAGE.get() or {}


def _record_usage(usage: dict) -> None:
    _LAST_USAGE.set({
        "prompt_tokens": int(usage.get("promptTokenCount", 0) or 0),
        "output_tokens": int(usage.get("candidatesTokenCount", 0) or 0),
        "total_tokens": int(usage.get("totalTokenCount", 0) or 0),
    })


class ProviderError(Exception):
    def __init__(self, message: str, retryable: bool = True, status: int = 0):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class QuotaExhausted(ProviderError):
    """No Gemini model has free-tier request budget left today.

    The queue schedules the job for the next quota reset instead of retrying
    and burning the little budget that remains.
    """

    def __init__(self, message: str, reset_at: float = 0.0):
        super().__init__(message, retryable=True, status=429)
        self.reset_at = reset_at or quota.gemini_reset_ts()


def _api_keys() -> list[str]:
    """Configured Gemini keys in priority order (one empty slot if none)."""
    keys = settings.gemini_api_keys
    return keys or [""]


def _key_id(key: str) -> str:
    """Stable, non-reversible id used for quota accounting and cooldowns."""
    if not key:
        return "1"
    return hashlib.sha256(key.encode()).hexdigest()[:10]


def _key_label(index: int) -> str:
    return f"key{index + 1}"


def _first_key_id() -> str:
    return _key_id(_api_keys()[0])


def _cooldown_key(model: str, key_id: str) -> str:
    return f"gemini_cooldown:{key_id}:{model}"


def _legacy_cooldown_key(model: str) -> str:
    return f"gemini_cooldown:{model}"


def _cooldown_until(model: str, key_id: Optional[str] = None) -> float:
    kid = key_id or _first_key_id()
    ck = _cooldown_key(model, kid)
    if ck in _COOLDOWNS:
        return _COOLDOWNS[ck]
    try:
        row = db.query_one("SELECT value FROM settings_kv WHERE key=?", (ck,))
        if row:
            _COOLDOWNS[ck] = float(row["value"])
            return _COOLDOWNS[ck]
        # Pre-rotation databases only stored a model-wide cooldown. Honour it
        # for the primary key so an upgrade does not immediately re-burn it.
        if kid == _first_key_id():
            row = db.query_one("SELECT value FROM settings_kv WHERE key=?",
                               (_legacy_cooldown_key(model),))
            if row:
                _COOLDOWNS[ck] = float(row["value"])
                return _COOLDOWNS[ck]
    except Exception:  # noqa: BLE001 - DB unavailable early in boot
        pass
    return 0.0


def _set_cooldown(model: str, seconds: float, key_id: Optional[str] = None) -> None:
    if seconds <= 0:
        return
    kid = key_id or _first_key_id()
    until = time.time() + seconds
    ck = _cooldown_key(model, kid)
    _COOLDOWNS[ck] = until
    try:
        db.execute(
            """INSERT INTO settings_kv(key, value, updated_at) VALUES (?,?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                              updated_at=excluded.updated_at""",
            (ck, str(until), db.iso()))
        if kid == _first_key_id():
            db.execute(
                """INSERT INTO settings_kv(key, value, updated_at) VALUES (?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                                  updated_at=excluded.updated_at""",
                (_legacy_cooldown_key(model), str(until), db.iso()))
    except Exception:  # noqa: BLE001
        pass
    log.warning("gemini %s/%s on cooldown for %.0fs (quota/unavailable)",
                kid, model, seconds)


def _key_cooldown_key(key_id: str) -> str:
    return f"gemini_key_cooldown:{key_id}"


def _key_available(key_id: str) -> bool:
    until = _KEY_COOLDOWNS.get(key_id)
    if until is None:
        try:
            row = db.query_one("SELECT value FROM settings_kv WHERE key=?",
                               (_key_cooldown_key(key_id),))
            until = float(row["value"]) if row else 0.0
            _KEY_COOLDOWNS[key_id] = until
        except Exception:  # noqa: BLE001
            until = 0.0
    return until <= time.time()


def _disable_key(key_id: str, seconds: float = 3600) -> None:
    until = time.time() + max(60.0, seconds)
    _KEY_COOLDOWNS[key_id] = until
    try:
        db.execute(
            """INSERT INTO settings_kv(key, value, updated_at) VALUES (?,?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                                              updated_at=excluded.updated_at""",
            (_key_cooldown_key(key_id), str(until), db.iso()))
    except Exception:  # noqa: BLE001
        pass
    log.warning("gemini key %s disabled for %.0fs (auth error)", key_id, seconds)


def _retry_seconds(message: str) -> float:
    """Extract the server's suggested retry delay from a 429 body."""
    m = _re.search(r"retry in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)s", message)
    if m:
        h, mi, sec = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float(sec or 0)
    m = _re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', message)
    if m:
        return float(m.group(1))
    return 0.0


def cooldown_status() -> dict:
    """Dashboard-visible per-model cooldown state (aggregated across keys)."""
    now = time.time()
    models = list(dict.fromkeys(
        [m.strip() for m in (settings.gemini_model_fast + "," + settings.gemini_model_pro).split(",") if m.strip()]))
    out: dict[str, dict] = {}
    for model in models:
        active = [_cooldown_until(model, _key_id(k)) for k in _api_keys()]
        active = [u for u in active if u > now]
        if active:
            # Runtime is only usable when every key is cooling down; report
            # the earliest moment a key frees up.
            out[model] = {"wait_seconds": int(min(active) - now),
                          "until_unix": int(min(active)),
                          "keys_cooling": len(active),
                          "keys_total": len(_api_keys())}
    for ck, until in list(_COOLDOWNS.items()):
        if until > now and ck.startswith("gemini_cooldown:"):
            model = ck.rsplit(":", 1)[-1]
            if model not in out:
                out[model] = {"wait_seconds": int(until - now),
                              "until_unix": int(until)}
    return out


def _keys_disabled() -> list[str]:
    return [kid for kid in (_key_id(k) for k in _api_keys()) if not _key_available(kid)]


def _headers(extra: dict | None = None, key: Optional[str] = None) -> dict:
    h = {"x-goog-api-key": key if key is not None else _api_keys()[0]}
    if extra:
        h.update(extra)
    return h


async def _post(url: str, payload: dict, timeout: float = 120,
                headers: Optional[dict] = None) -> dict:
    if not settings.gemini_api_keys:
        raise ProviderError("GEMINI_API_KEY not configured", retryable=False)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, json=payload, headers=headers or _headers())
    if resp.status_code >= 400:
        retryable = resp.status_code in (429, 500, 502, 503, 504) or resp.status_code >= 500
        raise ProviderError(f"Gemini HTTP {resp.status_code}: {resp.text[:2000]}",
                            retryable=retryable, status=resp.status_code)
    return resp.json()


def _extract_text(data: dict) -> str:
    try:
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts).strip()
    except (KeyError, IndexError) as e:
        raise ProviderError(f"unexpected Gemini response shape: {e} :: {str(data)[:300]}",
                            retryable=False)


async def _openai_fallback(prompt: str, *, system: str = "", json_mode: bool = False,
                           temperature: float = 0.7) -> Optional[str]:
    if not settings.openai_api_key:
        return None
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload: dict = {"model": "gpt-4o-mini", "messages": messages, "temperature": temperature}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                json=payload)
        if r.status_code == 200:
            text = r.json()["choices"][0]["message"]["content"]
            log.info("openai fallback succeeded (gpt-4o-mini)")
            return text
        log.warning("openai fallback HTTP %s: %s", r.status_code, r.text[:200])
    except Exception as e:  # noqa: BLE001
        log.warning("openai fallback failed: %s", e)
    return None


async def _groq_fallback(prompt: str, *, system: str = "", json_mode: bool = False,
                         temperature: float = 0.7) -> Optional[str]:
    if not settings.groq_api_key:
        return None
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload: dict = {"model": "llama-3.1-8b-instant", "messages": messages, "temperature": temperature}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                json=payload)
        if r.status_code == 200:
            text = r.json()["choices"][0]["message"]["content"]
            log.info("groq fallback succeeded (llama-3.3-70b-versatile)")
            return text
        log.warning("groq fallback HTTP %s: %s", r.status_code, r.text[:200])
    except Exception as e:  # noqa: BLE001
        log.warning("groq fallback failed: %s", e)
    return None


async def _mistral_fallback(prompt: str, *, system: str = "", json_mode: bool = False,
                            temperature: float = 0.7) -> Optional[str]:
    if not settings.mistral_api_key:
        return None
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload: dict = {"model": "mistral-small-latest", "messages": messages, "temperature": temperature}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                "https://api.mistral.ai/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.mistral_api_key}"},
                json=payload)
        if r.status_code == 200:
            text = r.json()["choices"][0]["message"]["content"]
            log.info("mistral fallback succeeded (mistral-small-latest)")
            return text
        log.warning("mistral fallback HTTP %s: %s", r.status_code, r.text[:200])
    except Exception as e:  # noqa: BLE001
        log.warning("mistral fallback failed: %s", e)
    return None


async def _sambanova_fallback(prompt: str, *, system: str = "", json_mode: bool = False,
                              temperature: float = 0.7) -> Optional[str]:
    if not settings.sambanova_api_key:
        return None
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    if json_mode:
        prompt = prompt + "\nReturn ONLY valid JSON, no markdown."
    messages.append({"role": "user", "content": prompt})
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                "https://api.sambanova.ai/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.sambanova_api_key}"},
                json={"model": "Meta-Llama-3.1-8B-Instruct", "messages": messages, "temperature": temperature})
        if r.status_code == 200:
            text = r.json()["choices"][0]["message"]["content"]
            log.info("sambanova fallback succeeded (Meta-Llama-3.1-8B-Instruct)")
            return text
        log.warning("sambanova fallback HTTP %s: %s", r.status_code, r.text[:200])
    except Exception as e:  # noqa: BLE001
        log.warning("sambanova fallback failed: %s", e)
    return None


async def _hf_fallback(prompt: str, *, system: str = "", json_mode: bool = False,
                       temperature: float = 0.7) -> Optional[str]:
    if not settings.hf_token:
        return None
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload: dict = {"model": "Qwen/Qwen2.5-72B-Instruct", "messages": messages, "temperature": temperature}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                "https://router.huggingface.co/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.hf_token}"},
                json=payload)
        if r.status_code == 200:
            text = r.json()["choices"][0]["message"]["content"]
            log.info("hf fallback succeeded (Qwen2.5-72B-Instruct)")
            return text
        log.warning("hf fallback HTTP %s: %s", r.status_code, r.text[:200])
    except Exception as e:  # noqa: BLE001
        log.warning("hf fallback failed: %s", e)
    return None


async def _cloudflare_fallback(prompt: str, *, system: str = "", json_mode: bool = False,
                               temperature: float = 0.7) -> Optional[str]:
    if not (settings.cloudflare_api_token and settings.cloudflare_account_id):
        return None
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    if json_mode:
        prompt = prompt + "\nReturn ONLY valid JSON, no markdown."
    messages.append({"role": "user", "content": prompt})
    url = (f"https://api.cloudflare.com/client/v4/accounts/"
           f"{settings.cloudflare_account_id}/ai/run/@cf/meta/llama-3.1-8b-instruct")
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                url,
                headers={"Authorization": f"Bearer {settings.cloudflare_api_token}"},
                json={"messages": messages, "temperature": temperature, "max_tokens": 2048})
        if r.status_code == 200:
            text = (r.json().get("result") or {}).get("response")
            if text is not None:
                import json
                log.info("cloudflare text fallback succeeded (@cf/meta/llama-3.1-8b-instruct)")
                return text if isinstance(text, str) else json.dumps(text)
        log.warning("cloudflare text fallback HTTP %s: %s", r.status_code, r.text[:200])
    except Exception as e:  # noqa: BLE001
        log.warning("cloudflare text fallback failed: %s", e)
    return None


async def generate_text(prompt: str, *, system: str = "", model: str = "",
                        json_mode: bool = False, bucket: str = "longform",
                        stage: str = "text", video_id: Optional[int] = None,
                        max_retries: int = 5, temperature: float = 0.8,
                        reserve: int = 0) -> str:
    """Chat-completions style text generation with usage accounting.

    `model` (or GEMINI_MODEL_FAST) may be a comma-separated fallback list:
    attempts cycle through the models with exponential backoff so a demand
    spike on one model does not fail the whole agent run.

    `reserve` protects that many daily requests per model for critical work;
    optional agents pass settings.gemini_critical_reserve. When no model has
    budget left, QuotaExhausted is raised so the job can be deferred to the
    next free-tier reset instead of failing.
    """
    models = [m.strip() for m in (model or settings.gemini_model_fast).split(",")
              if m.strip()] or [settings.gemini_model_fast]
    keys = _api_keys()
    key_ids = [_key_id(k) for k in keys]
    payload: dict = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    cfg: dict = {"temperature": temperature}
    if json_mode:
        cfg["responseMimeType"] = "application/json"
    payload["generationConfig"] = cfg

    last_err: Optional[Exception] = None
    attempted = 0
    only_quota_failures = True
    for attempt in range(max(1, max_retries)):
        # Model outer loop, key inner loop: use the best model on every key
        # before dropping to a weaker model. Each key has its own free-tier
        # 20 requests/day/model, so rotation multiplies the usable budget.
        for active in models:
            for index, key in enumerate(keys):
                kid = key_ids[index]
                if not _key_available(kid):
                    continue
                until = _cooldown_until(active, kid)
                if until and until > time.time():
                    continue
                if not quota.gemini_model_can_call(active, reserve=reserve,
                                                   key_id=kid):
                    log.info("gemini %s/%s at daily request cap - skipped",
                             _key_label(index), active)
                    continue
                attempted += 1
                url = f"{BASE}/models/{active}:generateContent"
                try:
                    data = await _post(url, payload, headers=_headers(key=key))
                    usage = data.get("usageMetadata", {})
                    _record_usage(usage)
                    units = int(usage.get("totalTokenCount", 0))
                    # count successful requests even if the provider omits usage
                    quota.record_usage("gemini", bucket, stage, units,
                                       model=active, video_id=video_id,
                                       key_id=kid)
                    return _extract_text(data)
                except ProviderError as e:
                    last_err = e
                    msg = str(e)
                    if e.status == 400:
                        raise  # payload problem: every key fails the same way
                    if e.status in (401, 403):
                        # Revoked/invalid key: with another key configured,
                        # disable it and rotate; otherwise fail immediately.
                        if len(keys) == 1:
                            raise
                        _disable_key(kid)
                        log.warning("gemini key %s rejected (HTTP %s), rotating",
                                    _key_label(index), e.status)
                        continue
                    if e.status == 404:
                        _set_cooldown(active, 24 * 3600, kid)  # retired model
                    elif e.status == 429:
                        secs = _retry_seconds(msg)
                        # "per day" limits are long; per-minute spikes are short
                        daily = "per day" in msg or "PerDay" in msg
                        if not daily:
                            only_quota_failures = False
                        _set_cooldown(active, secs if daily else (secs or 120), kid)
                    else:
                        only_quota_failures = False
                    log.warning("gemini text (%s/%s) unavailable, trying next: %s",
                                _key_label(index), active,
                                msg[:140].replace("\n", " "))
                    continue
        # Every configured key was rejected outright: retrying cannot help.
        if attempted and all(not _key_available(kid) for kid in key_ids):
            raise last_err or ProviderError("all Gemini API keys rejected",
                                            retryable=False, status=403)
        if attempt < max_retries - 1:
            wait = min(2 ** attempt * 2, 30)
            log.warning("gemini text: all fallback models unavailable; retry in %ss", wait)
            await asyncio.sleep(wait)

    now = time.time()
    ends = [_cooldown_until(m, kid) for m in models for kid in key_ids]
    active_ends = [e for e in ends if e > now]
    if attempted == 0:
        fb = (await _openai_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
              or await _groq_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
              or await _cloudflare_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
              or await _hf_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature))
        if fb is not None:
            return fb
        # Resume at the earliest moment ANY key/model becomes available; the
        # daily reset is only the fallback when no cooldown is recorded.
        reset_at = min(active_ends) if active_ends else quota.gemini_reset_ts()
        reset_in = max(0, int(reset_at - now))
        raise QuotaExhausted(
            "Gemini free-tier request cap reached for every key/model "
            f"({len(keys)} key(s); earliest availability in {reset_in}s). "
            "Job deferred; enable billing or add another key to remove the cap.",
            reset_at=reset_at)
    # Every key/model is currently on cooldown. A long cooldown (daily quota
    # or a retired model) means the day is over for these models: defer the
    # job until the earliest key/model becomes available again (rotation then
    # picks whatever is usable). A short cooldown (per-minute spike) is
    # temporary - let the caller retry later instead of deferring the job.
    if ends and all(e > now for e in ends):
        earliest = min(ends)
        is_daily = (earliest - now >= 1800) or only_quota_failures
        if is_daily:
            fb = (await _openai_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
                  or await _groq_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
                  or await _cloudflare_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
                  or await _sambanova_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
                  or await _mistral_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
                  or await _hf_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature))
            if fb is not None:
                return fb
            reset_at = earliest
            raise QuotaExhausted(
                "all Gemini key/model combinations are on quota cooldown/retired "
                f"(earliest availability in {int(max(0, reset_at - now))}s). "
                f"Job deferred. Last error: {str(last_err)[:200]}",
                reset_at=reset_at)
    fb = (await _openai_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
          or await _groq_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
          or await _cloudflare_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
          or await _sambanova_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
          or await _mistral_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature)
          or await _hf_fallback(prompt, system=system, json_mode=json_mode, temperature=temperature))
    if fb is not None:
        return fb
    raise last_err  # short cooldowns expire; caller retries


async def generate_json(prompt: str, **kw) -> dict:
    import json
    raw = await generate_text(prompt, json_mode=True, **kw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # salvage common cases: model wrapped JSON in code fences
        s = raw.strip()
        if "```" in s:
            s = s.split("```")[1]
            s = s[4:] if s.startswith("json") else s
        return json.loads(s)


# ------------------------------ images -------------------------------
def _reference_pair(reference_path: Optional[str]) -> Optional[tuple[str, str]]:
    """(mime, base64) for a scene reference image, or None when unusable.

    Reference conditioning is what keeps the two hosts identical across every
    scene; a missing file simply degrades to text-only generation.
    """
    if not reference_path:
        return None
    p = Path(reference_path)
    if not p.is_file() or p.stat().st_size == 0:
        return None
    mime = {"png": "image/png", "jpg": "image/jpeg",
            "jpeg": "image/jpeg", "webp": "image/webp"}.get(
                p.suffix.lower().lstrip("."), "image/png")
    try:
        return mime, base64.b64encode(p.read_bytes()).decode()
    except OSError as e:
        log.warning("scene reference unreadable (%s): %s", p, e)
        return None


async def generate_image(prompt: str, *, out_path: str, bucket: str = "longform",
                         stage: str = "image", video_id: Optional[int] = None,
                         aspect: str = "16:9",
                         reference_path: Optional[str] = None) -> Optional[str]:
    """Image generation. Returns file path or None (caller may fallback).

    Two API shapes exist:
    - imagen-* models use the :predict (instances/predictions) protocol
    - gemini-*-image models (Nano Banana family) use :generateContent with
      responseModalities IMAGE and return inline base64 parts
    Failures never raise: the engines have their own original-art fallbacks.
    """
    if not settings.gemini_api_keys:
        return None
    models = [m.strip() for m in settings.gemini_image_model.split(",") if m.strip()]
    if not models:
        return None
    for index, key in enumerate(_api_keys()):
        kid = _key_id(key)
        if not _key_available(kid):
            continue
        for model in models:
            if not quota.gemini_model_can_call(model, key_id=kid):
                continue
            try:
                if model.startswith("imagen"):
                    payload = {"instances": [{"prompt": prompt}],
                               "parameters": {"sampleCount": 1, "aspectRatio": aspect}}
                    data = await _post(f"{BASE}/models/{model}:predict", payload,
                                       timeout=180, headers=_headers(key=key))
                    usage = data.get("usageMetadata", {})
                    b64 = data["predictions"][0]["bytesBase64Encoded"]
                else:
                    parts = []
                    ref = _reference_pair(reference_path)
                    if ref:
                        parts.append({"inlineData": {"mimeType": ref[0],
                                                     "data": ref[1]}})
                        text = (f"{prompt} (composition: {aspect}, 16:9 landscape "
                                f"framing). Keep the exact same two hosts, wardrobe, "
                                f"hairstyles and studio as the reference image; only "
                                f"the pose, expression and camera may change.")
                    else:
                        text = f"{prompt} (composition: {aspect}, 16:9 landscape framing)"
                    parts.append({"text": text})
                    payload = {
                        "contents": [{"parts": parts}],
                        "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
                    }
                    data = await _post(f"{BASE}/models/{model}:generateContent", payload,
                                       timeout=180, headers=_headers(key=key))
                    usage = data.get("usageMetadata", {})
                    parts = data["candidates"][0]["content"]["parts"]
                    inline = next((p["inlineData"] for p in parts if "inlineData" in p), None)
                    if not inline:
                        log.warning("image model returned no image part: %s", str(data)[:200])
                        continue
                    b64 = inline["data"]
            except ProviderError as e:
                if e.status in (401, 403):
                    if len(_api_keys()) > 1:
                        _disable_key(kid)
                    continue
                if e.status == 429:
                    _set_cooldown(model, _retry_seconds(str(e)) or 3600, kid)
                log.warning("image generation failed (%s/%s): %s",
                            _key_label(index), model, e)
                continue
            except (KeyError, IndexError, TypeError) as e:
                log.warning("image response unusable: %s", e)
                continue
            quota.record_usage("gemini", bucket, stage,
                               int(usage.get("totalTokenCount", 0) or 0),
                               model=model, video_id=video_id, key_id=kid)
            try:
                with open(out_path, "wb") as f:
                    f.write(base64.b64decode(b64))
                return out_path
            except (OSError, ValueError) as e:
                log.warning("image write failed: %s", e)
                return None
    return None


# ------------------------------ video (Veo) --------------------------
async def generate_video(prompt: str, *, out_path: str, duration: int = 8,
                         bucket: str = "longform", stage: str = "scene",
                         video_id: Optional[int] = None,
                         poll_interval: int = 10, timeout: int = 600) -> Optional[str]:
    """Veo long-running video generation -> mp4 file. Returns path or None."""
    if not settings.gemini_api_keys:
        return None
    model = settings.gemini_video_model
    if not model:
        return None
    payload = {"instances": [{"prompt": prompt}],
               "parameters": {"durationSeconds": duration, "aspectRatio": "16:9"}}
    for index, key in enumerate(_api_keys()):
        kid = _key_id(key)
        if not _key_available(kid):
            continue
        if not quota.gemini_model_can_call(model, key_id=kid):
            continue
        try:
            data = await _post(f"{BASE}/models/{model}:predictLongRunning", payload,
                               timeout=60, headers=_headers(key=key))
        except ProviderError as e:
            if e.status in (401, 403) and len(_api_keys()) > 1:
                _disable_key(kid)
            log.warning("veo start failed (%s): %s", _key_label(index), e)
            continue
        op_name = data.get("name")
        if not op_name:
            log.warning("veo no operation name: %s", str(data)[:300])
            continue

        deadline = time.time() + timeout
        while time.time() < deadline:
            await asyncio.sleep(poll_interval)
            try:
                op = await _post(
                    f"{BASE}/models/{model}/operations/{op_name.split('/')[-1]}",
                    {}, headers=_headers(key=key))
            except ProviderError as e:
                log.warning("veo poll error: %s", e)
                continue
            if op.get("done"):
                if "error" in op:
                    log.warning("veo operation error: %s", str(op["error"])[:300])
                    break
                try:
                    uri = (op["response"]["generateVideoResponse"]["generatedSamples"][0]
                           ["video"]["uri"])
                except (KeyError, IndexError, TypeError):
                    log.warning("veo done but no sample: %s", str(op)[:300])
                    break
                async with httpx.AsyncClient(timeout=180, follow_redirects=True) as client:
                    r = await client.get(uri, headers=_headers(key=key))
                if r.status_code == 200:
                    with open(out_path, "wb") as f:
                        f.write(r.content)
                    quota.record_usage("gemini", bucket, stage, 1, model=model,
                                       video_id=video_id, key_id=kid)
                    return out_path
                log.warning("veo download failed: HTTP %s", r.status_code)
                break
        else:
            log.warning("veo timed out after %ss", timeout)
        # this key did not produce a video; try the next configured key
        continue
    return None


async def health() -> dict:
    """Lightweight provider probe used by the dashboard (all keys probed)."""
    keys = settings.gemini_api_keys
    if not keys:
        return {"provider": "gemini", "ok": False, "keys_configured": 0,
                "detail": "API key not configured"}

    async def probe(index: int, key: str) -> dict:
        kid = _key_id(key)
        if not _key_available(kid):
            return {"index": index + 1, "id": kid, "ok": False,
                    "detail": "temporarily disabled after auth error"}
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.get(f"{BASE}/models", headers=_headers(key=key),
                                     params={"pageSize": 1})
            return {"index": index + 1, "id": kid, "ok": r.status_code == 200,
                    "detail": "connected" if r.status_code == 200 else f"HTTP {r.status_code}"}
        except Exception as e:  # noqa: BLE001
            return {"index": index + 1, "id": kid, "ok": False, "detail": str(e)}

    results = await asyncio.gather(*(probe(i, k) for i, k in enumerate(keys)))
    ok_count = sum(1 for r in results if r["ok"])
    return {
        "provider": "gemini",
        "ok": ok_count > 0,
        "keys_configured": len(keys),
        "keys_ok": ok_count,
        "keys": results,
        "detail": (f"connected ({ok_count}/{len(keys)} keys)" if ok_count
                   else f"no usable key ({len(keys)} configured)"),
    }
