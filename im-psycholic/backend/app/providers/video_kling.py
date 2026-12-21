"""Kling adapter - text-to-video via the Kling Open API (JWT signed with AK/SK)."""
from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log
from .gemini import ProviderError


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt() -> str:
    """Kling API auth: HS256 JWT with iss=access_key."""
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    now = int(time.time())
    payload = _b64url(json.dumps({
        "iss": settings.kling_access_key,
        "exp": now + 1800,
        "nbf": now - 5,
    }).encode())
    import hmac, hashlib
    sig = hmac.new(settings.kling_secret_key.encode(), f"{header}.{payload}".encode(),
                   hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(sig)}"


def _headers() -> dict:
    # Direct bearer key (KLING_API_KEY) takes priority; otherwise sign a JWT
    # from the AK/SK pair the way the Kling Open API expects.
    if settings.kling_api_key:
        auth = settings.kling_api_key
    else:
        auth = make_jwt()
    return {"Authorization": f"Bearer {auth}",
            "Content-Type": "application/json"}


async def generate_clip(prompt: str, duration: int, out_path: Path, *,
                        bucket: str = "longform", stage: str = "scene",
                        video_id: Optional[int] = None) -> Optional[Path]:
    dur = "5" if duration <= 5 else "10"
    body = {"model_name": "kling-v1", "prompt": prompt, "mode": "std",
            "duration": dur, "cfg_scale": 0.5}
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(f"{settings.kling_base_url}/v1/videos/text2video",
                              json=body, headers=_headers())
    if r.status_code >= 400:
        raise ProviderError(f"Kling HTTP {r.status_code}: {r.text[:400]}",
                            retryable=r.status_code in (429, 500, 502, 503, 504),
                            status=r.status_code)
    data = r.json()
    task_id = ((data.get("data") or {}).get("task_id"))
    if not task_id:
        raise ProviderError(f"Kling no task_id: {r.text[:300]}", retryable=False)

    deadline = time.time() + 600
    while time.time() < deadline:
        await asyncio.sleep(8)
        async with httpx.AsyncClient(timeout=30) as client:
            t = await client.get(
                f"{settings.kling_base_url}/v1/videos/text2video/{task_id}",
                headers=_headers())
        tdata = t.json().get("data", {})
        status = tdata.get("task_status")
        if status == "succeed":
            videos = ((tdata.get("task_result") or {}).get("videos") or [])
            url = videos[0].get("url") if videos else None
            if not url:
                raise ProviderError("Kling succeeded without video url", retryable=False)
            async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
                d = await client.get(url)
            if d.status_code == 200:
                out_path.write_bytes(d.content)
                return out_path
            raise ProviderError(f"Kling download HTTP {d.status_code}", retryable=True)
        if status == "failed":
            raise ProviderError(f"Kling task failed: {str(tdata.get('task_status_msg'))[:300]}",
                                retryable=False)
    raise ProviderError("Kling task timed out", retryable=True)
