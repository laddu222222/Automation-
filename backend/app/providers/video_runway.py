"""Runway adapter - text-to-video via the Runway Dev API."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log
from .gemini import ProviderError

API_VERSION = "2024-11-06"


def _headers() -> dict:
    return {"Authorization": f"Bearer {settings.runway_api_key}",
            "X-Runway-Version": API_VERSION,
            "Content-Type": "application/json"}


async def generate_clip(prompt: str, duration: int, out_path: Path, *,
                        bucket: str = "longform", stage: str = "scene",
                        video_id: Optional[int] = None) -> Optional[Path]:
    dur = 5 if duration <= 5 else 10
    body = {"model": "gen4_turbo", "promptText": prompt,
            "ratio": "1280:720", "duration": dur}
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(f"{settings.runway_base_url}/text_to_video",
                              json=body, headers=_headers())
    if r.status_code >= 400:
        raise ProviderError(f"Runway HTTP {r.status_code}: {r.text[:400]}",
                            retryable=r.status_code in (429, 500, 502, 503, 504),
                            status=r.status_code)
    task_id = r.json().get("id")
    if not task_id:
        raise ProviderError(f"Runway no task id: {r.text[:300]}", retryable=False)

    deadline = asyncio.get_event_loop().time() + 600
    while asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(6)
        async with httpx.AsyncClient(timeout=30) as client:
            t = await client.get(f"{settings.runway_base_url}/tasks/{task_id}",
                                 headers=_headers())
        data = t.json()
        status = data.get("status")
        if status == "SUCCEEDED":
            url = (data.get("output") or [None])[0]
            if not url:
                raise ProviderError("Runway succeeded without output", retryable=False)
            async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
                d = await client.get(url)
            if d.status_code == 200:
                out_path.write_bytes(d.content)
                return out_path
            raise ProviderError(f"Runway download HTTP {d.status_code}", retryable=True)
        if status == "FAILED":
            raise ProviderError(f"Runway task failed: {data.get('failure', '')[:300]}",
                                retryable=False)
    raise ProviderError("Runway task timed out", retryable=True)
