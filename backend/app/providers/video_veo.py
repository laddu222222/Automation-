"""Veo adapter - video via the Gemini API (primary provider)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from . import gemini


async def generate_clip(prompt: str, duration: int, out_path: Path, *,
                        bucket: str = "longform", stage: str = "scene",
                        video_id: Optional[int] = None) -> Optional[Path]:
    result = await gemini.generate_video(prompt, out_path=str(out_path),
                                         duration=min(duration, 8),
                                         bucket=bucket, stage=stage, video_id=video_id)
    return Path(result) if result else None
