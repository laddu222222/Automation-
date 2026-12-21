"""Bridge to the local AntiGem youtube-automation extension (SEO plugin).

Uses the extension's real YouTube Suggest / competitor-gap / SEO optimizer
logic via a small Node bridge. This is enrichment only: failures return None
and the existing Gemini SEO agents remain the source of truth.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Optional

from ..config import settings
from ..logging_setup import log

BRIDGE = Path(__file__).with_name("yt_seo_bridge.js")


def _plugin_js() -> Path:
    return Path(settings.youtube_seo_plugin_js)


def available() -> bool:
    return bool(settings.youtube_seo_plugin_enabled
                and BRIDGE.exists() and _plugin_js().exists())


async def _call(fn: str, payload: dict, timeout: int = 120) -> Optional[dict]:
    if not available():
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "node", str(BRIDGE), str(_plugin_js()), fn, json.dumps(payload),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except Exception as e:  # noqa: BLE001
        log.warning("youtube-seo plugin call failed (%s): %s", fn, e)
        return None
    if proc.returncode != 0:
        log.warning("youtube-seo plugin %s exited %s: %s", fn, proc.returncode,
                    (stderr or b"")[:300].decode(errors="ignore"))
        return None
    try:
        return json.loads((stdout or b"{}").decode())
    except Exception as e:  # noqa: BLE001
        log.warning("youtube-seo plugin %s bad JSON: %s", fn, e)
        return None


async def keyword_research(seed: str, *, topic: str = "", geo: str = "US",
                           language: str = "en", limit: int = 15) -> Optional[dict]:
    return await _call("ytKeywordResearch", {
        "seed": seed, "topic": topic or seed, "geo": geo, "language": language,
        "expand_az": True, "limit": limit,
    }, timeout=90)


async def competitor_analysis(query: str, *, geo: str = "US", language: str = "en",
                              limit: int = 8) -> Optional[dict]:
    return await _call("ytCompetitorAnalysis", {
        "query": query, "geo": geo, "language": language, "limit": limit,
    }, timeout=90)


async def seo_optimize(topic: str, *, primary_keyword: str = "", geo: str = "US",
                       language: str = "en", niche: str = "motivation_mindset",
                       target_surface: str = "mixed",
                       live_research: bool = True) -> Optional[dict]:
    return await _call("ytSeoOptimize", {
        "topic": topic,
        "primary_keyword": primary_keyword or topic,
        "geo": geo,
        "language": language,
        "niche": niche,
        "target_surface": target_surface,
        "live_research": live_research,
    }, timeout=150)


async def audit(title: str = "", description: str = "", tags: list[str] | None = None,
                *, primary_keyword: str = "", target_surface: str = "mixed") -> Optional[dict]:
    return await _call("auditSeoAdvanced", {
        "title": title,
        "description": description,
        "tags": tags or [],
        "primary_keyword": primary_keyword,
        "target_surface": target_surface,
    }, timeout=60)


async def health() -> dict:
    ok = available()
    detail = "plugin bridge available" if ok else "plugin not found"
    # lightweight functional probe (no network)
    if ok:
        probe = await _call("ytSeoOptimize", {
            "topic": "dark psychology signs",
            "primary_keyword": "dark psychology signs",
            "live_research": False,
            "target_surface": "mixed",
        }, timeout=30)
        if probe and probe.get("success"):
            detail = "plugin loaded (ytSeoOptimize ok)"
        else:
            ok = False
            detail = "plugin bridge present but probe failed"
    return {"provider": "youtube_seo_plugin", "ok": ok, "detail": detail,
            "plugin_js": str(_plugin_js())}
