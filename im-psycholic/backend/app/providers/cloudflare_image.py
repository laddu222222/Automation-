"""Cloudflare Workers AI image generation provider (@cf/black-forest-labs/flux-1-schnell)."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log


def available() -> bool:
    return bool(settings.cloudflare_api_token and settings.cloudflare_account_id)


async def generate_image(prompt: str, *, out_path: str, timeout: float = 90.0) -> Optional[str]:
    if not available():
        return None
    url = (f"https://api.cloudflare.com/client/v4/accounts/"
           f"{settings.cloudflare_account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell")
    headers = {"Authorization": f"Bearer {settings.cloudflare_api_token}"}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=headers,
                                 json={"prompt": (prompt or "").strip()[:4000]})
        if resp.status_code != 200:
            log.warning("cloudflare image HTTP %s: %s", resp.status_code, resp.text[:200])
            return None
        ctype = resp.headers.get("content-type", "")
        if ctype.startswith("image/"):
            raw = resp.content
        else:
            b64 = (resp.json().get("result") or {}).get("image")
            if not b64:
                return None
            raw = base64.b64decode(b64)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(raw)
        log.info("cloudflare image generated (%d bytes)", len(raw))
        return out_path
    except Exception as e:  # noqa: BLE001
        log.warning("cloudflare image failed: %s", e)
        return None
