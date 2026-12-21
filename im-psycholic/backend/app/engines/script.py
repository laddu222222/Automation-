"""Script generation engine (spec section 9).

Produces a duration-aware podcast dialogue script:
hook -> intro -> male host questions -> female guest explanations ->
follow-ups -> concepts -> examples -> storytelling -> curiosity loops ->
transitions -> insights -> conclusion -> CTA.

Output schema (consumed by voice + video engines):
{
  "working_title": str,
  "hook": str,
  "segments": [
     {"speaker": "male"|"female", "text": str, "emotion": str, "scene_id": int}
  ],
  "scenes": [{"id": int, "visual": str, "camera": str, "broll": str}],
  "estimated_seconds": int
}
"""
from __future__ import annotations

import asyncio
import re
from typing import Optional

from .. import db, quota
from ..agents import run_agent, AGENT_BY_ID
from ..config import settings
from ..logging_setup import log

WORDS_PER_SECOND = 2.5  # medium pace, Indian-English conversational


def target_words(seconds: int) -> int:
    return int(seconds * WORDS_PER_SECOND)


async def generate_script(topic: dict, video_id: int) -> dict:
    """Run agents 11-15 to produce a validated script for the topic."""
    if not quota.quota_sufficient("longform"):
        raise RuntimeError("Gemini longform budget exhausted - script generation paused")

    target_seconds = int(topic.get("video_length_recommendation") or settings.target_longform_seconds)
    target_seconds = max(settings.min_longform_seconds, target_seconds)
    words = target_words(target_seconds)

    raw = await run_agent(11,
        f"Write a STORY-FIRST podcast dialogue for a YouTube video. This is a narrated "
        f"psychology story, NOT an essay or a lecture.\n"
        f"Target length: about {words} words ({target_seconds} seconds at conversational pace).\n"
        f"Topic: {topic['title']}\n"
        f"Angle: {topic.get('angle') or 'deep-dive'}\n\n"
        f"HARD WRITING RULES:\n"
        f"- COLD OPEN: line 1 drops the viewer into a specific moment with a named person "
        f"(e.g. 'Meera watched her manager say “let me help” in front of the whole team'). "
        f"No throat-clearing, no topic announcement, no 'Welcome back' before 45 seconds. "
        f"If branding is used at all, use it ONCE after the opening story, not as line 3.\n"
        f"- SHOW, DON'T DEFINE: never open with 'In psychology this is called...' or a textbook "
        f"definition. Give the scene, the dialogue and the feeling first; name the concept only "
        f"after the viewer has lived through it.\n"
        f"- Male host = curious, punchy, 12-35 words per line, short questions and follow-ups. "
        f"Female guest = warm storyteller, 30-60 words per line, one idea per line, concrete "
        f"micro-stories with named people and specific places. Never a paragraph longer than "
        f"65 words in either voice.\n"
        f"- Every 3rd or 4th line should open a small curiosity gap: a withheld detail, a "
        f"question, or a 'what happened next' beat. Use sensory detail (a paused room, a "
        f"tight smile, a lowered voice).\n"
        f"- Plain conversational Indian-English with contractions. Natural pauses. NO jargon "
        f"dump, no 'concurrent channels', no 'strategic patronization', no robotic transitions "
        f"like 'Let's make that concrete'.\n"
        f"- Structure: cold open -> named-character story unwinds -> guest reveals the pattern -> "
        f"two more real-life examples -> practical self-protection insight -> earned conclusion -> "
        f"short natural CTA.\n"
        f"- Accurate, awareness/protection/self-improvement psychology only; no manipulation "
        f"instructions.\n\n"
        f"Return STRICT JSON: {{\"working_title\": str, \"segments\": [{{\"speaker\": \"male\"|\"female\", "
        f"\"text\": str, \"emotion\": str}}] }}. Alternate male/female naturally; male asks, "
        f"female answers. Original writing only.",
        bucket="longform", video_id=video_id, stage="script_draft", expect_json=True)

    segments = _clean_segments(raw.get("segments", []))
    if len(segments) < 8:
        raise RuntimeError(f"script too short ({len(segments)} segments) - refusing to continue")

    # Storytelling pass (agent 12) - enrich a subset of segments with examples
    enriched = await run_agent(12,
        "Story pass. For the 3 most important explanation segments, replace abstract wording "
        "with a concrete 2-4 sentence micro-story: a named person, a specific place, one line "
        "of dialogue, and the instant feeling. The concept may be named AFTER the story, never "
        "before. Keep every segment under 65 words. Do not start with 'Welcome back' or a "
        "definition. Return STRICT JSON {\"segments\": [...same shape, full script back...]}. "
        "Do not change speakers' order; keep total length within 10% of original.",
        context={"segments": segments},
        bucket="longform", video_id=video_id, stage="script_story", expect_json=True)
    if isinstance(enriched, dict) and enriched.get("segments"):
        segs2 = _clean_segments(enriched["segments"])
        if len(segs2) >= len(segments):
            segments = segs2

    # Hook pass (agent 13)
    hook_out = await run_agent(13,
        "Write 3 alternative COLD-OPEN hooks (max 2 sentences, 25-45 words each) for this "
        "script. Each must start in the middle of a real scene with a named person and one "
        "piece of dialogue, and end on an unresolved beat that makes the viewer stay. Do NOT "
        "use 'Welcome back', channel branding, a topic announcement, or a psychology term. "
        "Pick the most honest, specific one. Return STRICT JSON "
        "{\"variants\": [str,str,str], \"selected\": str}.",
        context={"segments": segments[:4]},
        bucket="longform", video_id=video_id, stage="script_hook", expect_json=True)
    if isinstance(hook_out, dict) and hook_out.get("selected"):
        segments[0]["text"] = str(hook_out["selected"])

    # Scene plan (agent 14): assign a cinematic 3D animated scene to groups of lines
    scene_out = await run_agent(14,
        "Convert this dialogue into a cinematic scene plan for a 3D animated podcast "
        "video with two permanent hosts (a young man with orange-tinted sunglasses and "
        "orange headphones, and a blonde woman with black glasses and black headphones) "
        "seated at a round wooden table with two boom-arm microphones. "
        "Group consecutive lines into 8-14 scenes. Return STRICT JSON: "
        "{\"scenes\": [{\"id\": int, \"visual\": str (describe the 3D animated studio shot / "
        "environment / character pose, cinematic lighting), \"camera\": str (movement), "
        "\"broll\": str (matching 3D animated B-roll idea, same visual universe)}], "
        "\"assignments\": [int, ...] } where assignments has one scene id per dialogue line. "
        "No stock footage, no live action - only the 3D animated podcast duo universe.",
        context={"segments": segments},
        bucket="longform", video_id=video_id, stage="script_scenes", expect_json=True)
    scenes, assignments = _parse_scenes(scene_out, len(segments))

    for i, seg in enumerate(segments):
        seg["scene_id"] = assignments[i] if i < len(assignments) else scenes[0]["id"]

    estimated = int(len(segments) and sum(len(s["text"].split()) for s in segments) / WORDS_PER_SECOND)

    script = {
        "working_title": raw.get("working_title") or topic["title"],
        "segments": segments,
        "scenes": scenes,
        "estimated_seconds": estimated,
        "target_seconds": target_seconds,
    }

    # Quality gate (agent 15)
    qc = await run_agent(15,
        "Quality-check this podcast script as STORYTELLING, not an essay. Reject if: line 1 "
        "is not a concrete cold open; any segment exceeds 65 words; 'Welcome back' or channel "
        "branding appears before 45 seconds; a concept is defined before it is shown; there are "
        "textbook phrases like 'in psychology we categorize', 'concurrent channels', 'strategic "
        "patronization'; delivery is lecture-like or robotic; no named-person micro-stories; "
        "pacing is flat. Also verify accurate, awareness/protection/self-improvement psychology "
        "only (no coercive manipulation teaching), duration fit and original writing. "
        "Return STRICT JSON {\"pass\": bool, \"issues\": [str], \"fixes_applied\": [str]}.",
        context={"script": script},
        bucket="longform", video_id=video_id, stage="script_qc", expect_json=True)
    if isinstance(qc, dict) and qc.get("pass") is False:
        issues = qc.get("issues", [])
        log.warning("script QC issues for video %s: %s", video_id, issues)
        if any("safety" in str(i).lower() or "manipulation teach" in str(i).lower()
               for i in issues):
            raise RuntimeError(f"script failed content-safety gate: {issues}")
        # one repair pass for non-safety issues
        repaired = await run_agent(11,
            "Fix ONLY these issues in the script and return the full corrected JSON in the "
            "same schema: " + "; ".join(str(i) for i in issues[:6]),
            context={"script": script}, bucket="longform", video_id=video_id,
            stage="script_repair", expect_json=True)
        if isinstance(repaired, dict) and repaired.get("segments"):
            segs = _clean_segments(repaired["segments"])
            if len(segs) >= 8:
                for i, seg in enumerate(segs):
                    seg["scene_id"] = assignments[i] if i < len(assignments) else scenes[0]["id"]
                script["segments"] = segs
                script["estimated_seconds"] = int(
                    sum(len(s["text"].split()) for s in segs) / WORDS_PER_SECOND)

    script["qc"] = qc if isinstance(qc, dict) else {}
    return script


def estimate_seconds(script: dict) -> int:
    return int(sum(len(str(s.get("text", "")).split()) for s in script.get("segments", []))
               / WORDS_PER_SECOND)


def _split_long_text(text: str, max_words: int = 60) -> list[str]:
    """Break lecture-length lines into breath-sized narration beats.

    This is a deterministic backstop for the story-first prompt: even if the
    model returns a 200-word paragraph, TTS and subtitles get short cues.
    """
    if len(text.split()) <= max_words:
        return [text]
    parts: list[str] = []
    current = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        candidate = f"{current} {sentence}".strip()
        if current and len(candidate.split()) > max_words:
            parts.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        parts.append(current)
    # A sentence can itself exceed the cap: split it on word boundaries.
    final: list[str] = []
    for part in parts:
        words = part.split()
        for i in range(0, len(words), max_words):
            final.append(" ".join(words[i:i + max_words]))
    return final


def _clean_segments(items: list) -> list[dict]:
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        text = str(it.get("text", "")).strip()
        if not text:
            continue
        speaker = str(it.get("speaker", "male")).strip().lower()
        if "fem" in speaker or "guest" in speaker:
            speaker = "female"
        else:
            speaker = "male"
        emotion = str(it.get("emotion", "neutral"))[:40]
        for piece in _split_long_text(text):
            out.append({"speaker": speaker, "text": piece, "emotion": emotion})
    return out


def _parse_scenes(scene_out, n_segments: int) -> tuple[list[dict], list[int]]:
    scenes: list[dict] = []
    assignments: list[int] = []
    if isinstance(scene_out, dict):
        raw_scenes = scene_out.get("scenes", [])
        if isinstance(raw_scenes, list):
            for i, s in enumerate(raw_scenes):
                if isinstance(s, dict):
                    scenes.append({"id": int(s.get("id", i)),
                                   "visual": str(s.get("visual", ""))[:600],
                                   "camera": str(s.get("camera", "slow push-in"))[:200],
                                   "broll": str(s.get("broll", ""))[:600]})
        raw_assign = scene_out.get("assignments", [])
        if isinstance(raw_assign, list):
            assignments = [int(x) for x in raw_assign if str(x).lstrip("-").isdigit()]
    if not scenes:
        # deterministic fallback: 10 evenly spaced scenes (still original content)
        n = 10
        scenes = [{"id": i, "visual": f"Cinematic 3D animated podcast studio shot {i+1}, "
                                      "professional lighting, color graded",
                   "camera": "slow push-in", "broll": "3D animated conceptual B-roll"}
                  for i in range(n)]
    if len(assignments) < n_segments or not assignments:
        ids = [s["id"] for s in scenes]
        per = max(1, n_segments // len(ids))
        assignments = [ids[min(i // per, len(ids) - 1)] for i in range(n_segments)]
    return scenes, assignments
