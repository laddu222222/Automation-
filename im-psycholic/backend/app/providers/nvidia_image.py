"""NVIDIA NIM image generation provider (Flux.1-dev / SD3)."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log

_MODELS = (
    "https://nvidia.com",
    "https://nvidia.com",
)


def available() -> bool:
    return bool(settings.nvidia_api_key)


async def generate_image(prompt: str, *, out_path: str, width: int = 1280,
                         height: int = 720, timeout: float = 90.0) -> Optional[str]:
    if not available():
        return None
    headers = {
        "Authorization": f"Bearer {settings.nvidia_api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    payload = {
        "prompt": (prompt or "").strip()[:1000],
        "width": int(width),
        "height": int(height),
        "steps": 25,
        "cfg_scale": 3.5,
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        for url in _MODELS:
            try:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code != 200:
                    log.warning("nvidia image HTTP %s (%s): %s",
                                resp.status_code, url.rsplit("/", 1)[-1], resp.text[:200])
                    continue
                data = resp.json()
                b64 = None
                if isinstance(data.get("artifacts"), list) and data["artifacts"]:
                    b64 = data["artifacts"][0].get("base64")
                elif data.get("image"):
                    b64 = data["image"]
                if not b64:
                    continue
                raw = base64.b64decode(b64)
                Path(out_path).parent.mkdir(parents=True, exist_ok=True)
                Path(out_path).write_bytes(raw)
                log.info("nvidia image generated (%d bytes, %s)", len(raw), url.rsplit("/", 1)[-1])
                return out_path
            except Exception as e:  # noqa: BLE001
                log.warning("nvidia image failed (%s): %s", url.rsplit("/", 1)[-1], e)
    return None
