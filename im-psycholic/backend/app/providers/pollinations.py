"""Pollinations.ai image generation (free tier, no paid key required).

The public endpoint (`https://image.pollinations.ai/prompt/<prompt>`) allows
roughly one image every 45 seconds per IP. Calls are serialized and wait for
a free slot instead of hammering the service. An optional
``POLLINATIONS_API_KEY`` raises the limit and is passed as ``token``.

Returns a real image file or ``None`` - it never fabricates an asset. The
caller keeps its deterministic PIL fallback for the no-network case.
"""
from __future__ import annotations

import asyncio
import time
import urllib.parse
from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log

BASE = "https://image.pollinations.ai/prompt"

_lock = asyncio.Lock()
_next_slot = 0.0


def available() -> bool:
    return bool(settings.pollinations_enabled)


async def _wait_for_slot() -> bool:
    """Reserve the next permitted request slot. False when the wait is too long."""
    global _next_slot
    async with _lock:
        now = time.monotonic()
        wait = max(0.0, _next_slot - now)
        if wait > settings.pollinations_max_wait:
            log.warning("pollinations: next free slot in %.0fs exceeds max wait", wait)
            return False
        if wait > 0:
            await asyncio.sleep(wait)
        _next_slot = time.monotonic() + max(0.0, settings.pollinations_min_interval)
        return True


def _seed(prompt: str) -> int:
    """Stable seed per prompt so the same scene reproduces across retries."""
    import hashlib
    return int(hashlib.sha256(prompt.encode()).hexdigest()[:8], 16) % 2_147_483_647


def _looks_like_image(data: bytes) -> bool:
    if len(data) < 1024:
        return False
    return (data[:3] == b"\xff\xd8\xff" or  # JPEG
            data[:8] == b"\x89PNG\r\n\x1a\n" or  # PNG
            data[:4] == b"RIFF" and data[8:12] == b"WEBP")


async def generate_image(prompt: str, *, out_path: str, width: int = 1280,
                         height: int = 720, seed: Optional[int] = None,
                         model: Optional[str] = None,
                         timeout: Optional[float] = None) -> Optional[str]:
    """Generate one image and write it to ``out_path``.

    Returns the path on success, ``None`` when Pollinations is disabled or
    unavailable. Handles the free-tier 402 rate limit with bounded retries.
    """
    if not available():
        return None
    prompt = (prompt or "").strip()
    if not prompt:
        return None
    params = {
        "width": int(width),
        "height": int(height),
        "model": model or settings.pollinations_model or "turbo",
        "nologo": "true",
        "seed": int(seed if seed is not None else _seed(prompt)),
    }
    if settings.pollinations_api_key:
        params["token"] = settings.pollinations_api_key
    url = f"{BASE}/{urllib.parse.quote(prompt, safe='')}?{urllib.parse.urlencode(params)}"
    timeout = timeout or settings.pollinations_timeout

    for attempt in range(1, 4):
        if not await _wait_for_slot():
            return None
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                resp = await client.get(url, headers={"User-Agent": "IM-PSYCHOLIC/1.0"})
            if resp.status_code == 200 and _looks_like_image(resp.content):
                Path(out_path).parent.mkdir(parents=True, exist_ok=True)
                Path(out_path).write_bytes(resp.content)
                log.info("pollinations image generated (%d bytes, model=%s)",
                         len(resp.content), params["model"])
                return out_path
            if resp.status_code in (402, 429, 503):
                log.warning("pollinations busy/limited (HTTP %s, attempt %d): %s",
                            resp.status_code, attempt, resp.text[:160])
                await asyncio.sleep(min(settings.pollinations_min_interval, 45.0)
                                    if resp.status_code != 503 else 10.0)
                continue
            log.warning("pollinations HTTP %s: %s", resp.status_code,
                        resp.text[:200])
            return None
        except Exception as e:  # noqa: BLE001 - network issue, caller may fallback
            log.warning("pollinations request failed (attempt %d): %s", attempt, e)
            await asyncio.sleep(min(5 * attempt, 15))
    return None


async def health() -> dict:
    return {"provider": "pollinations", "ok": available(),
            "detail": (f"enabled (model={settings.pollinations_model})"
                       if available() else "disabled")}
