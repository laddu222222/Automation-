"""Local renderer - guaranteed fallback path.

Generates a cinematic still for the scene (Imagen), then animates it with
ffmpeg camera movement (slow push-in / pan) + color grade. This is a real
rendering path used when cloud video APIs are unavailable or over budget -
it produces an actual mp4, never a placeholder file.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from ..config import settings
from ..logging_setup import log
from . import image_router
from ..media import ffmpeg as ff


async def generate_clip(prompt: str, duration: int, out_path: Path, *,
                        bucket: str = "longform", stage: str = "scene",
                        video_id: Optional[int] = None) -> Optional[Path]:
    still = out_path.with_suffix(".still.png")
    # The caller (video engine) already appends the house STYLE_SUFFIX; adding a
    # second, conflicting style block here made scenes drift from the reference.
    img = await image_router.generate_image(
        prompt, out_path=str(still), bucket=bucket, stage=stage, video_id=video_id,
        reference_path=settings.scene_reference_image or None)
    if not img:
        ref = settings.assets_dir / "branding" / "studio_ref.jpg"
        if ref.exists():
            still = ref
        else:
            still = await _procedural_still(still, prompt)
            if not still:
                return None
    try:
        await asyncio.to_thread(ff.animate_still, str(still), str(out_path), duration)
        return out_path
    except Exception as e:  # noqa: BLE001
        log.warning("local animate failed: %s", e)
        return None


async def _procedural_still(path: Path, prompt: str) -> Optional[Path]:
    """Last-resort original artwork drawn with PIL (brand-styled scene card)."""
    try:
        from PIL import Image, ImageDraw
        w, h = 1280, 720
        img = Image.new("RGB", (w, h), (12, 14, 20))
        d = ImageDraw.Draw(img)
        # cinematic gradient + vignette-ish bands
        for y in range(h):
            v = int(12 + 26 * (y / h))
            d.line([(0, y), (w, y)], fill=(v, v + 3, v + 9))
        d.ellipse([w * 0.3, h * 0.15, w * 0.7, h * 0.85], outline=(90, 120, 200), width=3)
        # two host silhouettes + round table (original vector art, brand identity)
        table = [int(w * 0.34), int(h * 0.58), int(w * 0.66), int(h * 0.72)]
        for cx in (int(w * 0.42), int(w * 0.58)):
            cy = int(h * 0.42)
            d.ellipse([cx - 26, cy - 26, cx + 26, cy + 26], fill=(235, 238, 245),
                      outline=(20, 20, 26), width=3)
            d.line([(cx, cy + 26), (cx, cy + 110)], fill=(235, 238, 245), width=6)
            d.line([(cx - 34, cy + 70), (cx + 34, cy + 70)], fill=(235, 238, 245), width=6)
        d.ellipse(table, outline=(90, 120, 200), width=4)
        d.text((30, h - 60), "I'M PSYCHOLIC", fill=(210, 215, 230))
        img.save(path)
        return path
    except Exception as e:  # noqa: BLE001
        log.warning("procedural still failed: %s", e)
        return None
