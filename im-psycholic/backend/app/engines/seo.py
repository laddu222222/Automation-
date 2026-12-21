"""YouTube SEO engine (spec section 12): agents 33-37 -> metadata bundle."""
from __future__ import annotations

import re

from ..agents import run_agent, log_direct
from ..config import CHANNEL_IDENTITY
from ..logging_setup import log
from ..providers import youtube_seo_plugin


_TIMESTAMP_LINE = re.compile(
    r"^\s*(?:[-*•–—]\s*|\d{1,2}[.)]\s*)?"
    r"(?:\(\s*\d{1,2}:\d{2}(?::\d{2})?\s*\)|\d{1,2}:\d{2}(?::\d{2})?)\b")

_CHAPTER_HEADING = re.compile(
    r"^\s*(?:key takeaways|takeaways|chapters|chapter list|timestamps|"
    r"outline|sections)\s*:?\s*$", re.IGNORECASE)

_EMPTY_SECTION_FOLLOW = re.compile(r"^\s*(?:disclosure\b|#|---)", re.IGNORECASE)


def _strip_timestamps(text: str) -> str:
    """Remove chapter/timestamp rows; invalid on sub-60s Shorts.

    Handles plain ``0:12 Title`` rows, bulleted ``- 0:12 Title`` rows and
    ``(0:12) Title`` rows. Chapter headings left with no content (for example
    ``Key Takeaways:`` directly before the disclosure) are dropped too.
    """
    lines = [line for line in str(text or "").splitlines()
             if not _TIMESTAMP_LINE.match(line)]
    cleaned: list[str] = []
    for i, line in enumerate(lines):
        if _CHAPTER_HEADING.match(line):
            following = next((n for n in lines[i + 1:] if n.strip()), "")
            if (not following or _CHAPTER_HEADING.match(following)
                    or _EMPTY_SECTION_FOLLOW.match(following)):
                continue
        cleaned.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned)).strip()


async def generate_metadata(title_hint: str, script: dict, keywords: list[str],
                            video_id: int, kind: str = "longform") -> dict:
    """Produce validated title/description/tags/hashtags. Honest metadata only."""
    transcript_sample = " ".join(s["text"] for s in script.get("segments", [])[:12])[:1500]
    primary_kw = (keywords or [title_hint])[0]
    plugin = {}
    if youtube_seo_plugin.available():
        try:
            # ytSeoOptimize already performs live YouTube Suggest keyword
            # research + competitor gap analysis in one pass.
            plugin["optimize"] = await youtube_seo_plugin.seo_optimize(
                title_hint,
                primary_keyword=str(primary_kw),
                geo="US",
                language="en",
                niche="motivation_mindset",
                target_surface="shorts" if kind == "short" else "mixed",
                live_research=True,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("youtube-seo plugin optimize failed: %s", e)

    plugin_titles = []
    plugin_keywords = []
    plugin_competitors = []
    opt = plugin.get("optimize") or {}
    if isinstance(opt, dict):
        plugin_titles = [t.get("title") for t in opt.get("surface_titles", [])
                         if isinstance(t, dict) and t.get("title")]
        plugin_keywords = [k.get("keyword") for k in opt.get("live_search_keywords", [])
                           if isinstance(k, dict) and k.get("keyword")]
        comp = opt.get("competitor_analysis") or {}
        if isinstance(comp, dict):
            plugin_competitors = comp.get("competitor_keywords") or []

    ctx = {"working_title": title_hint, "transcript_sample": transcript_sample,
           "keywords": keywords[:30], "kind": kind,
           "channel_identity": CHANNEL_IDENTITY.get("niche"),
           "plugin_seo": {
               "available": youtube_seo_plugin.available(),
               "suggested_titles": plugin_titles[:8],
               "suggest_keywords": plugin_keywords[:20],
               "competitor_keywords": plugin_competitors[:20],
               "hook_script_15s": (opt.get("hook_script_15s") if isinstance(opt, dict) else None),
           }}

    titles = await run_agent(33,
        "Generate 5 honest YouTube title options (<=70 chars, keyword-front where natural, "
        "curiosity without deception). Use plugin_seo.suggested_titles/keywords only as "
        "evidence; keep titles natural for a Dark Psychology/Self-Improvement podcast "
        "(no generic AI-automation phrasing). Return STRICT JSON {\"titles\": [str...], "
        "\"selected\": str}.",
        context=ctx, bucket="longform", video_id=video_id, stage="seo_titles", expect_json=True)
    selected = title_hint
    if isinstance(titles, dict):
        selected = str(titles.get("selected") or (titles.get("titles") or [""])[0] or title_hint)

    if kind == "short":
        desc_instruction = (
            "Write a YouTube Shorts description: a strong first 100 chars, 1-2 short "
            "sentences, an honest AI-content disclosure line, and NO chapter timestamps "
            "(the clip is under 60 seconds). No fake claims. "
            "Return STRICT JSON {\"description\": str}.")
    else:
        desc_instruction = (
            "Write a YouTube description: strong first 150 chars, summary, 5-8 chapters "
            "or key takeaways, and an honest AI-content disclosure line. No fake claims. "
            "Return STRICT JSON {\"description\": str}.")
    desc = await run_agent(34, desc_instruction,
        context={**ctx, "title": selected},
        bucket="longform", video_id=video_id, stage="seo_description", expect_json=True)

    tags = await run_agent(35,
        "Return relevant YouTube tags (broad + exact match, total <=480 chars). "
        "Return STRICT JSON {\"tags\": [str...]}.",
        context={**ctx, "title": selected},
        bucket="longform", video_id=video_id, stage="seo_tags", expect_json=True)

    hashtags = await run_agent(36,
        "Return 3-5 niche-relevant hashtags for this video"
        + (" (Shorts: include #shorts)" if kind == "short" else "") +
        ". Return STRICT JSON {\"hashtags\": [str...]}.",
        context={**ctx, "title": selected},
        bucket="longform", video_id=video_id, stage="seo_hashtags", expect_json=True)

    metadata = {
        "title": selected[:100],
        "description": str((desc or {}).get("description", ""))[:4900]
        if isinstance(desc, dict) else str(desc or "")[:4900],
        "tags": [str(t) for t in (tags or {}).get("tags", [])][:50]
        if isinstance(tags, dict) else [],
        "hashtags": [str(h) for h in (hashtags or {}).get("hashtags", [])][:5]
        if isinstance(hashtags, dict) else [],
        # YouTube synthetic-content declaration + audit trail for final gates.
        "self_disclosed_ai": True,
        "synthetic_media": True,
        "made_for_kids": False,
    }

    final = await run_agent(37,
        "Final SEO validation: keyword present in title, description useful in first 150 "
        "chars, tags within limits, audience fit, no misleading claims. If fixes are needed, "
        "return the corrected fields. Return STRICT JSON {\"pass\": bool, \"title\": str, "
        "\"description\": str, \"tags\": [str], \"hashtags\": [str], \"issues\": [str]}.",
        context={**metadata, "plugin_seo": ctx.get("plugin_seo")},
        bucket="longform", video_id=video_id, stage="seo_validate",
        expect_json=True)
    if isinstance(final, dict):
        metadata["title"] = str(final.get("title", metadata["title"]))[:100]
        metadata["description"] = str(final.get("description", metadata["description"]))[:4900]
        if final.get("tags"):
            metadata["tags"] = [str(t) for t in final["tags"]][:50]
        if final.get("hashtags"):
            metadata["hashtags"] = [str(h) for h in final["hashtags"]][:5]
        metadata["seo_pass"] = bool(final.get("pass", True))
        metadata["seo_issues"] = [str(i) for i in final.get("issues", [])]
    else:
        metadata["seo_pass"] = True
        metadata["seo_issues"] = []

    # Optional AntiGem youtube-seo plugin audit (fail-soft).
    if youtube_seo_plugin.available():
        try:
            audit = await youtube_seo_plugin.audit(
                metadata["title"], metadata["description"], metadata.get("tags", []),
                primary_keyword=str(primary_kw),
                target_surface="shorts" if kind == "short" else "mixed")
            if isinstance(audit, dict):
                metadata["plugin_seo_audit"] = {
                    "score": audit.get("seo_score", audit.get("score")),
                    "grade": audit.get("tier", audit.get("grade")),
                    "ready": audit.get("ready"),
                    "issues": ((audit.get("penalties") or [])
                               + (audit.get("issues") or []))[:10],
                }
        except Exception as e:  # noqa: BLE001
            log.warning("youtube-seo plugin audit failed: %s", e)

    if kind == "short" and "#shorts" not in [h.lower() for h in metadata["hashtags"]]:
        metadata["hashtags"].append("#shorts")

    if kind == "short":
        metadata["description"] = _strip_timestamps(metadata["description"])

    # Guarantee an explicit synthetic-media disclosure even if a model drops it.
    if "disclosure" not in metadata["description"].lower():
        disclosure = (
            "Disclosure: This content is produced for educational and awareness "
            "purposes using 3D animated visual characters and AI-assisted voice "
            "synthesis.")
        metadata["description"] = (metadata["description"].rstrip()
                                   + "\n\n---\n" + disclosure)[:4900]

    # assemble final description with hashtags
    tags_line = " ".join(metadata["hashtags"])
    if tags_line and tags_line not in metadata["description"]:
        metadata["description"] = (metadata["description"].rstrip() + "\n\n" + tags_line)[:4900]

    log_direct(33, "ok", f"title: {metadata['title']}", video_id=video_id)
    log_direct(34, "ok", "description written", video_id=video_id)
    log_direct(35, "ok", f"{len(metadata['tags'])} tags", video_id=video_id)
    log_direct(36, "ok", f"hashtags: {tags_line}", video_id=video_id)
    log_direct(37, "ok", f"metadata validated pass={metadata.get('seo_pass')}",
               video_id=video_id)
    return metadata
