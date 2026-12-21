"""fal.ai image & video generation provider (FLUX + Wan/Kling)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log

_FAL_IMAGE_URL = "https://fal.run/fal-ai/flux/schnell"
# Image-to-image: conditions the render on the house reference frame so the
# two hosts stay identical scene to scene (FLUX img2img with a data-URI input).
_FAL_IMAGE_I2I_URL = "https://fal.run/fal-ai/flux/dev/image-to-image"
_FAL_VIDEO_QUEUE = "https://queue.fal.run/fal-ai/wan-t2v"


def available() -> bool:
    return bool(settings.fal_key)


def _headers() -> dict[str, str]:
    return {"Authorization": f"Key {settings.fal_key}", "Content-Type": "application/json"}


def _data_uri(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        return None
    mime = {"png": "image/png", "jpg": "image/jpeg",
            "jpeg": "image/jpeg", "webp": "image/webp"}.get(
                p.suffix.lower().lstrip("."), "image/png")
    try:
        import base64
        b64 = base64.b64encode(p.read_bytes()).decode()
    except OSError as e:
        log.warning("fal reference unreadable (%s): %s", p, e)
        return None
    return f"data:{mime};base64,{b64}"


async def generate_image(prompt: str, *, out_path: str, width: int = 1280,
                         height: int = 720, timeout: float = 90.0,
                         reference_path: Optional[str] = None) -> Optional[str]:
    if not available():
        return None
    ref = _data_uri(reference_path)
    url = _FAL_IMAGE_I2I_URL if ref else _FAL_IMAGE_URL
    payload = {"prompt": (prompt or "").strip()[:4000],
               "image_size": {"width": int(width), "height": int(height)}}
    if ref:
        payload.update({
            "image_url": ref,
            # high enough to follow the prompt, low enough to keep the hosts
            "strength": 0.55,
            "num_images": 1,
        })
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=_headers(), json=payload)
            if resp.status_code != 200:
                log.warning("fal image HTTP %s: %s", resp.status_code, resp.text[:200])
                return None
            imgs = resp.json().get("images") or []
            url = imgs[0].get("url") if imgs else None
            if not url:
                return None
            img_resp = await client.get(url)
            if img_resp.status_code != 200:
                return None
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            Path(out_path).write_bytes(img_resp.content)
            log.info("fal image generated (%d bytes)", len(img_resp.content))
            return out_path
    except Exception as e:  # noqa: BLE001
        log.warning("fal image failed: %s", e)
        return None


async def generate_clip(prompt: str, duration: int, out_path: Path, *,
                        bucket: str = "longform", stage: str = "scene",
                        video_id: Optional[int] = None) -> Optional[Path]:
    if not available():
        return None
    payload = {"prompt": (prompt or "").strip()[:1000], "aspect_ratio": "16:9"}
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            sub = await client.post(_FAL_VIDEO_QUEUE, headers=_headers(), json=payload)
            if sub.status_code not in (200, 201):
                log.warning("fal video submit HTTP %s: %s", sub.status_code, sub.text[:200])
                return None
            status_url = sub.json().get("status_url")
            response_url = sub.json().get("response_url")
            if not status_url or not response_url:
                return None
            for _ in range(60):
                await asyncio.sleep(5)
                st = await client.get(status_url, headers=_headers())
                if st.status_code == 200 and st.json().get("status") == "COMPLETED":
                    res = await client.get(response_url, headers=_headers())
                    vurl = (res.json().get("video") or {}).get("url")
                    if not vurl:
                        return None
                    vdata = await client.get(vurl, timeout=180.0)
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(vdata.content)
                    log.info("fal video generated (%d bytes)", len(vdata.content))
                    return out_path
                if st.status_code == 200 and st.json().get("status") == "FAILED":
                    return None
    except Exception as e:  # noqa: BLE001
        log.warning("fal video failed: %s", e)
    return None
