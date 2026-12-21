"""Hugging Face Inference API image generation (FLUX.1-schnell)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log

_HF_IMAGE_URL = "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell"


def available() -> bool:
    return bool(settings.hf_token)


async def generate_image(prompt: str, *, out_path: str, timeout: float = 90.0) -> Optional[str]:
    if not available():
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                _HF_IMAGE_URL,
                headers={"Authorization": f"Bearer {settings.hf_token}"},
                json={"inputs": (prompt or "").strip()[:1000]})
        if resp.status_code != 200:
            log.warning("hf image HTTP %s: %s", resp.status_code, resp.text[:200])
            return None
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(resp.content)
        log.info("hf image generated (%d bytes)", len(resp.content))
        return out_path
    except Exception as e:  # noqa: BLE001
        log.warning("hf image failed: %s", e)
        return None
