"""Legitimate research sources.

Hard rule (spec section 8): NEVER fabricate trends, Reddit threads,
competitor metrics or comments. Every result carries provenance; sources
that fail are reported as unavailable and simply contribute nothing.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from ..logging_setup import log

UA = {"User-Agent": "IMPsycholicResearch/1.0 (topic research; contact via channel owner)"}


async def reddit_search(query: str, subreddits: Optional[list[str]] = None,
                        limit: int = 25) -> list[dict]:
    """Public Reddit JSON search (no API key required)."""
    subs = subreddits or ["DarkPsychology", "selfimprovement", "psychology",
                          "SocialEngineering", "decidingbetter"]
    results: list[dict] = []
    async with httpx.AsyncClient(timeout=25, headers=UA, follow_redirects=True) as client:
        for sub in subs[:4]:
            url = f"https://www.reddit.com/r/{sub}/search.json"
            try:
                r = await client.get(url, params={"q": query, "restrict_sr": 1,
                                                  "sort": "relevance", "limit": limit // 4 + 5})
                if r.status_code != 200:
                    log.info("reddit r/%s HTTP %s (source unavailable)", sub, r.status_code)
                    continue
                for child in r.json().get("data", {}).get("children", []):
                    d = child.get("data", {})
                    results.append({
                        "source": f"reddit.com/r/{sub}",
                        "title": d.get("title", ""),
                        "text": (d.get("selftext") or "")[:600],
                        "score": d.get("score", 0),
                        "num_comments": d.get("num_comments", 0),
                        "url": "https://reddit.com" + d.get("permalink", ""),
                    })
            except Exception as e:  # noqa: BLE001 - source failure = no data, not fake data
                log.info("reddit r/%s failed: %s", sub, e)
    return results


async def youtube_search_trends(query: str, limit: int = 15) -> list[dict]:
    """Real YouTube search results (YouTube Data API, with Apify scraper fallback)."""
    try:
        from .youtube import search_videos
        items = await search_videos(query, limit=limit, order="viewCount")
        if items:
            return [{"source": "youtube-search", "title": i["title"],
                     "channel": i["channel"], "video_id": i["video_id"]}
                    for i in items]
    except Exception as e:  # noqa: BLE001
        log.info("youtube search unavailable: %s", e)
    if settings.apify_api_token:
        try:
            url = ("https://api.apify.com/v2/acts/streamers~youtube-scraper/"
                   f"run-sync-get-dataset-items?token={settings.apify_api_token}")
            async with httpx.AsyncClient(timeout=60) as client:
                r = await client.post(url, json={"searchKeywords": query, "maxResults": limit})
            if r.status_code in (200, 201) and isinstance(r.json(), list):
                return [{"source": "apify-youtube", "title": i.get("title", ""),
                         "channel": i.get("channelName", ""), "video_id": i.get("id", "")}
                        for i in r.json()[:limit] if i.get("title")]
        except Exception as e:  # noqa: BLE001
            log.info("apify youtube scraper failed: %s", e)
    return []


async def google_trends(query: str) -> list[dict]:
    """Google Trends daily explore (unofficial read-only endpoint).

    Fails soft: if blocked/rate-limited, returns [] and the pipeline marks
    search-demand data as 'unavailable' rather than inventing numbers.
    """
    url = "https://trends.google.com/trends/api/dailytrends"
    params = {"hl": "en-US", "geo": "US", "ed": (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y%m%d")}
    try:
        async with httpx.AsyncClient(timeout=20, headers=UA) as client:
            r = await client.get(url, params=params)
        if r.status_code != 200:
            log.info("google trends HTTP %s (unavailable)", r.status_code)
            return []
        text = r.text
        if text.startswith(")]}'"):
            text = text.split("\n", 1)[1]
        data = json.loads(text)
        out = []
        for day in data.get("default", {}).get("timelineData", []):
            for item in day.get("formattedArticles", [])[:5]:
                out.append({"source": "google-trends", "title": item.get("title", ""),
                            "url": item.get("link", ""), "share": item.get("share", 0)})
        return out
    except Exception as e:  # noqa: BLE001
        log.info("google trends unavailable: %s", e)
        return []


# Internal knowledge library - clearly labelled as such (NOT fabricated
# external data). Used only as idea seeds that must still be validated.
PSYCHOLOGY_SEED_LIBRARY = [
    "Signs someone is manipulating you (and how to respond)",
    "Why people-pleasers get exploited - and the exit path",
    "The psychology of silent treatment and how to break free",
    "Dark empathy: when understanding people becomes a defense",
    "How gaslighting rewires your self-trust (recovery steps)",
    "Anchoring bias: the invisible price you agree to pay",
    "Why walking away is the strongest psychological move",
    "Reciprocity trap: the debt you never agreed to",
    "The sunk-cost trap in relationships and how to exit",
    "Body language cues that reveal hidden intentions",
    "How to stay calm when someone tries to provoke you",
    "Intermittent reinforcement: why the hot-and-cold cycle hooks you",
    "Grey rock method: becoming boring to a manipulator",
    "The psychology of boundaries - what healthy looks like",
    "Self-improvement that actually sticks: identity over goals",
    "Why discipline beats motivation (behavioral psychology)",
    "How to rebuild focus after chronic distraction",
    "Emotional detachment vs. healthy detachment",
    "The 100-day identity reset for self-improvement",
    "How narcissistic bait works - and the unhook script",
]
