"""Optional stock-footage adapter for the video chain.

Only active when a valid Pexels/Pixabay key is configured AND ``stock`` is
explicitly present in ``VIDEO_PROVIDER_ORDER``. It downloads a matching stock
clip, then trims/loops/scales it to the requested scene duration.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from ..config import settings
from ..logging_setup import log
from ..media import ffmpeg as ff
from . import stock
from .gemini import ProviderError


async def generate_clip(prompt: str, duration: int, out_path: Path, *,
                        bucket: str = "longform", stage: str = "scene",
                        video_id: Optional[int] = None) -> Optional[Path]:
    if not stock.available():
        return None
    candidates = await stock.search_videos(prompt, per_page=5,
                                           min_seconds=max(3, duration))
    if not candidates:
        raise ProviderError("no stock video matched the scene prompt",
                            retryable=False)
    raw = out_path.with_suffix(".stock.mp4")
    picked = candidates[0]
    if not await stock.download(picked["url"], str(raw)):
        raise ProviderError("stock video download failed", retryable=True)
    try:
        d = max(3, int(duration))
        await asyncio.to_thread(
            ff.run,
            ["-stream_loop", "-1", "-i", str(raw), "-t", str(d),
             "-vf", "scale=1280:720:force_original_aspect_ratio=increase,"
                    "crop=1280:720,setsar=1,fps=30,format=yuv420p",
             "-an", "-c:v", "libx264", "-preset", "veryfast", str(out_path)],
            600)
        return out_path if out_path.exists() and out_path.stat().st_size else None
    except Exception as e:  # noqa: BLE001
        log.warning("stock clip render failed: %s", e)
        return None
    finally:
        raw.unlink(missing_ok=True)


def available() -> bool:
    return stock.available() and "stock" in settings.video_provider_order
