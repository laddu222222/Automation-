"""Optional stock video/photo lookup (Pexels / Pixabay).

Disabled unless ``PEXELS_API_KEY`` or ``PIXABAY_API_KEY`` is configured.
These are generic stock assets; the brand's default visual universe is the
original 3D stickman art. Stock is only used when the operator explicitly
adds ``stock`` to ``VIDEO_PROVIDER_ORDER`` or requests a stock lookup.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log

PEXELS_VIDEO = "https://api.pexels.com/videos/search"
PEXELS_PHOTO = "https://api.pexels.com/v1/search"
PIXABAY_VIDEO = "https://pixabay.com/api/videos/"
PIXABAY_PHOTO = "https://pixabay.com/api/"


def available() -> bool:
    return bool(settings.pexels_api_key or settings.pixabay_api_key)


def providers() -> list[str]:
    out = []
    if settings.pexels_api_key:
        out.append("pexels")
    if settings.pixabay_api_key:
        out.append("pixabay")
    return out


async def search_videos(query: str, *, per_page: int = 5,
                        min_seconds: float = 4.0) -> list[dict]:
    """Return downloadable landscape video candidates from configured sources."""
    query = (query or "").strip()
    if not query:
        return []
    out: list[dict] = []
    async with httpx.AsyncClient(timeout=30) as client:
        if settings.pexels_api_key:
            try:
                r = await client.get(
                    PEXELS_VIDEO,
                    headers={"Authorization": settings.pexels_api_key},
                    params={"query": query, "per_page": per_page,
                            "orientation": "landscape", "size": "medium"})
                if r.status_code == 200:
                    for v in r.json().get("videos", []):
                        files = [f for f in v.get("video_files", [])
                                 if (f.get("width") or 0) >= 960
                                 and f.get("file_type") == "video/mp4"]
                        if not files:
                            continue
                        files.sort(key=lambda f: abs((f.get("width") or 0) - 1920))
                        out.append({"provider": "pexels", "url": files[0]["link"],
                                    "width": files[0].get("width"),
                                    "height": files[0].get("height"),
                                    "duration": v.get("duration") or 0,
                                    "page": v.get("url")})
                else:
                    log.warning("pexels video search HTTP %s: %s",
                                r.status_code, r.text[:160])
            except Exception as e:  # noqa: BLE001
                log.warning("pexels video search failed: %s", e)
        if settings.pixabay_api_key and len(out) < per_page:
            try:
                r = await client.get(
                    PIXABAY_VIDEO,
                    params={"key": settings.pixabay_api_key, "q": query,
                            "per_page": max(3, per_page), "safesearch": "true",
                            "video_type": "film"})
                if r.status_code == 200:
                    for v in r.json().get("hits", []):
                        variants = v.get("videos") or {}
                        chosen = variants.get("medium") or variants.get("small")
                        if not chosen or not chosen.get("url"):
                            continue
                        out.append({"provider": "pixabay", "url": chosen["url"],
                                    "width": chosen.get("width"),
                                    "height": chosen.get("height"),
                                    "duration": v.get("duration") or 0,
                                    "page": v.get("pageURL")})
                else:
                    log.warning("pixabay video search HTTP %s: %s",
                                r.status_code, r.text[:160])
            except Exception as e:  # noqa: BLE001
                log.warning("pixabay video search failed: %s", e)
    return [c for c in out if (c.get("duration") or 0) >= min_seconds][:per_page]


async def search_photos(query: str, *, per_page: int = 5,
                        orientation: str = "landscape") -> list[dict]:
    query = (query or "").strip()
    if not query:
        return []
    out: list[dict] = []
    async with httpx.AsyncClient(timeout=30) as client:
        if settings.pexels_api_key:
            try:
                r = await client.get(
                    PEXELS_PHOTO,
                    headers={"Authorization": settings.pexels_api_key},
                    params={"query": query, "per_page": per_page,
                            "orientation": orientation})
                if r.status_code == 200:
                    for p in r.json().get("photos", []):
                        src = p.get("src") or {}
                        url = src.get("large2x") or src.get("large") or src.get("original")
                        if url:
                            out.append({"provider": "pexels", "url": url,
                                        "width": p.get("width"),
                                        "height": p.get("height"),
                                        "page": p.get("url")})
                else:
                    log.warning("pexels photo search HTTP %s: %s",
                                r.status_code, r.text[:160])
            except Exception as e:  # noqa: BLE001
                log.warning("pexels photo search failed: %s", e)
        if settings.pixabay_api_key and len(out) < per_page:
            try:
                r = await client.get(
                    PIXABAY_PHOTO,
                    params={"key": settings.pixabay_api_key, "q": query,
                            "per_page": max(3, per_page), "image_type": "photo",
                            "orientation": "horizontal", "safesearch": "true"})
                if r.status_code == 200:
                    for p in r.json().get("hits", []):
                        url = p.get("largeImageURL") or p.get("webformatURL")
                        if url:
                            out.append({"provider": "pixabay", "url": url,
                                        "width": p.get("imageWidth"),
                                        "height": p.get("imageHeight"),
                                        "page": p.get("pageURL")})
                else:
                    log.warning("pixabay photo search HTTP %s: %s",
                                r.status_code, r.text[:160])
            except Exception as e:  # noqa: BLE001
                log.warning("pixabay photo search failed: %s", e)
    return out[:per_page]


async def download(url: str, out_path: str, timeout: float = 180) -> Optional[str]:
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            r = await client.get(url)
        if r.status_code != 200 or len(r.content) < 1024:
            log.warning("stock download failed HTTP %s (%d bytes)",
                        r.status_code, len(r.content))
            return None
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(r.content)
        return out_path
    except Exception as e:  # noqa: BLE001
        log.warning("stock download error: %s", e)
        return None


async def health() -> list[dict]:
    return [{"provider": p, "ok": True, "detail": "key configured"}
            for p in providers()]
