"""Image-provider router: Cloudflare FLUX first, Gemini second.

The router only returns files produced by a real provider. Engines still own
their deterministic PIL fallbacks for offline operation. Pollinations is
deliberately excluded: its photorealistic stock look and visible watermark
are off-brand for I'M PSYCHOLIC.
"""
from __future__ import annotations

from typing import Optional

from ..config import settings
from ..logging_setup import log
from . import cloudflare_image, fal_media, gemini, hf_image, nvidia_image, pollinations


def _dims(aspect: str) -> tuple[int, int]:
    if aspect in ("9:16", "2:3"):
        return 720, 1280
    if aspect == "1:1":
        return 1024, 1024
    return 1280, 720


async def generate_image(prompt: str, *, out_path: str, aspect: str = "16:9",
                         bucket: str = "longform", stage: str = "image",
                         video_id: Optional[int] = None,
                         reference_path: Optional[str] = None) -> Optional[str]:
    """Try configured image providers in order. Returns a real file or None.

    ``reference_path`` conditions the render on a reference frame so the hosts
    stay identical scene to scene. Gemini and FAL can both consume it, so they
    jump the queue when a reference is configured; if they can't serve the
    request (quota/cooldown/bad key) the chain falls back to unconditioned
    renders rather than failing the scene.
    """
    order = list(settings.image_provider_order) or ["cloudflare", "gemini"]
    width, height = _dims(aspect)
    if reference_path:
        conditioned = [n for n in order
                       if (n == "gemini" and settings.gemini_image_model)
                       or (n == "fal" and fal_media.available())]
        order = conditioned + [n for n in order if n not in conditioned]
    for name in order:
        if name == "fal" and fal_media.available():
            path = await fal_media.generate_image(
                prompt, out_path=out_path, width=width, height=height,
                reference_path=reference_path)
            if path:
                return path
        elif name == "nvidia" and nvidia_image.available():
            path = await nvidia_image.generate_image(
                prompt, out_path=out_path, width=width, height=height)
            if path:
                return path
        elif name == "cloudflare" and cloudflare_image.available():
            path = await cloudflare_image.generate_image(prompt, out_path=out_path)
            if path:
                return path
        elif name == "hf" and hf_image.available():
            path = await hf_image.generate_image(prompt, out_path=out_path)
            if path:
                return path
        elif name == "pollinations" and pollinations.available():
            path = await pollinations.generate_image(
                prompt, out_path=out_path, width=width, height=height)
            if path:
                return path
        elif name == "gemini" and settings.gemini_image_model:
            path = await gemini.generate_image(
                prompt, out_path=out_path, bucket=bucket, stage=stage,
                video_id=video_id, aspect=aspect, reference_path=reference_path)
            if path:
                return path
    log.warning("no image provider produced output for stage=%s", stage)
    return None


async def health() -> dict:
    """Report the real image chain, not the disabled legacy provider."""
    return {
        "order": list(settings.image_provider_order),
        "cloudflare": cloudflare_image.available(),
        "nvidia": nvidia_image.available(),
        "fal": fal_media.available(),
        "hf": hf_image.available(),
        "pollinations": False,
        "gemini": bool(settings.gemini_image_model),
    }
