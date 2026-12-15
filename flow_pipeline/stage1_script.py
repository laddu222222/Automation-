"""Stage 1: Automated Script, Viral Hook & Scene Prompt Generation using Google Gemini API."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

_IMPACT_KEYWORDS = (
    "secret",
    "never",
    "control",
    "brain",
    "mind",
    "trick",
    "psychology",
    "hidden",
    "manipulat",
    "silent",
    "shock",
    "truth",
    "danger",
    "dark",
    "weapon",
    "realize",
    "notice",
    "why",
)


def extract_viral_hook(script_data: dict[str, Any]) -> str:
    """Extract the most suspenseful 1-sentence 5-second viral hook from script data."""
    explicit = str(script_data.get("hook", "")).strip()
    if explicit:
        return explicit

    narration = str(script_data.get("narration", "")).strip()
    if not narration:
        return "Most people never notice when their own mind is being quietly steered."

    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+", narration)
        if s.strip()
    ]
    if not sentences:
        return narration[:120]

    def _score(sentence: str) -> float:
        low = sentence.lower()
        words = sentence.split()
        wc = len(words)
        kw_hits = sum(2.5 for kw in _IMPACT_KEYWORDS if kw in low)
        punct_bonus = 2.0 if ("?" in sentence or "—" in sentence or ":" in sentence) else 0.0
        # Ideal 5-second hook is ~9-18 words
        len_score = 3.0 if 8 <= wc <= 18 else max(0.0, 2.0 - abs(wc - 13) * 0.2)
        return kw_hits + punct_bonus + len_score

    best = max(sentences, key=_score)
    # Keep concise enough for ~4-5s delivery
    words = best.split()
    if len(words) > 20:
        best = " ".join(words[:18]).rstrip(",;:") + "."
    return best


def generate_script_and_prompts(topic: str = "", output_dir: Path = Path("output")) -> dict[str, Any]:
    """Generate viral hook, narration script, Google Flow scene prompts, and YouTube metadata."""
    output_dir.mkdir(parents=True, exist_ok=True)
    api_key = (
        os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GEMINI_API_KEY_2")
        or os.environ.get("GEMINI_API_KEY_3")
    )
    if not api_key:
        raise RuntimeError("Missing GOOGLE_API_KEY or GEMINI_API_KEY environment variable.")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    topic_prompt = topic.strip() or "a mind-blowing dark psychology fact about human perception"

    prompt = f"""
Create a high-retention Dark Psychology Podcast episode plan about: {topic_prompt}.
Return ONLY valid JSON with this exact structure:
{{
  "title": "Catchy Dark Psychology YouTube Title (max 70 chars)",
  "short_title": "Punchy YouTube Shorts Title #Shorts (max 65 chars)",
  "description": "Compelling YouTube description with dark psychology insights and hashtags",
  "tags": ["dark psychology", "psychology", "mindset", "human behavior", "podcast"],
  "hook": "One chilling, suspenseful 10-16 word sentence designed to hook viewers in the first 5 seconds.",
  "narration": "Full 45-90 second dark psychology podcast narration script, natural spoken tone with suspenseful pacing.",
  "scenes": [
    {{
      "scene_number": 1,
      "scene_title": "Short 2-5 Word Chapter Title",
      "emotion": "suspense",
      "visual_prompt": "Detailed Google Flow cinematic dark studio prompt with camera movement (e.g., slow dolly-in, tracking shot, pan), dramatic teal and amber lighting, and animation details."
    }},
    {{
      "scene_number": 2,
      "scene_title": "Short 2-5 Word Chapter Title",
      "emotion": "revelation",
      "visual_prompt": "Detailed Google Flow cinematic dark studio prompt with camera movement, dramatic chiaroscuro lighting, and animation details."
    }},
    {{
      "scene_number": 3,
      "scene_title": "Short 2-5 Word Chapter Title",
      "emotion": "warning",
      "visual_prompt": "Detailed Google Flow cinematic dark studio prompt with camera movement, atmospheric shadows, and animation details."
    }}
  ]
}}
"""
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    data: dict[str, Any] = json.loads(response.text)

    if not data.get("hook"):
        data["hook"] = extract_viral_hook(data)

    for idx, scene in enumerate(data.get("scenes", []), start=1):
        if not scene.get("scene_title"):
            scene["scene_title"] = f"Part {idx}"

    short_title = str(data.get("short_title") or data["title"]).strip()
    if "#shorts" not in short_title.lower():
        short_title = f"{short_title[:85]} #Shorts".strip()

    metadata = {
        "title": data["title"],
        "short_title": short_title,
        "description": data["description"],
        "short_description": f"{data['hook']}\n\n{data['description']}\n#Shorts #DarkPsychology",
        "tags": data.get("tags", []),
        "hook": data["hook"],
    }
    (output_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    (output_dir / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"[Stage 1] Saved metadata.json and script.json ({len(data.get('scenes', []))} scenes, hook ready).")
    return data


if __name__ == "__main__":
    generate_script_and_prompts(os.environ.get("CUSTOM_TOPIC", ""))
