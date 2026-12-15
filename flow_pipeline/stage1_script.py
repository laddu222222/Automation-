"""Stage 1: Automated Script & Scene Prompt Generation using Google Gemini API."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def build_scene_manifest(data: dict, episode_id: str | None = None) -> dict:
    """Build a structured scene manifest from generated script data."""
    ep_id = episode_id or datetime.now(timezone.utc).strftime("ep_%Y%m%d_%H%M%S")
    scenes = []
    for idx, scene in enumerate(data.get("scenes", []), start=1):
        scene_id = f"scene_{idx:03d}"
        scenes.append({
            "scene_id": scene_id,
            "scene_order": idx,
            "duration_target_sec": scene.get("duration_target_sec", 5),
            "description": scene.get("description", scene.get("visual_prompt", "")),
            "camera_movement": scene.get("camera_movement", "smooth cinematic pan"),
            "visual_style": scene.get("visual_style", "cinematic dark psychology, moody lighting"),
            "character_continuity": scene.get("character_continuity", "consistent protagonist appearance"),
            "visual_prompt": scene.get("visual_prompt", ""),
            "reference_images": scene.get("reference_images", []),
            "expected_filename": f"{scene_id}.mp4",
            "import_status": "pending",
            "validation_status": "pending",
        })
    return {
        "episode_id": ep_id,
        "episode_title": data.get("title", "Untitled Episode"),
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "scenes": scenes,
    }


def generate_script_and_prompts(topic: str = "", output_dir: Path = Path("output")) -> dict:
    """Generate narration script, Google Flow scene prompts, scene manifest, and YouTube metadata."""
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
Create a short, engaging YouTube video plan about: {topic_prompt}.
Return ONLY valid JSON with this exact structure:
{{
  "title": "Catchy YouTube Title (max 70 chars)",
  "description": "Compelling YouTube description with hashtags",
  "tags": ["psychology", "shorts", "facts", "ai"],
  "narration": "Full 30-45 second voiceover narration script, natural spoken tone.",
  "scenes": [
    {{
      "scene_number": 1,
      "duration_target_sec": 5,
      "description": "Brief scene action description",
      "camera_movement": "slow dolly-in",
      "visual_style": "moody cinematic lighting, 4k",
      "character_continuity": "consistent character appearance",
      "visual_prompt": "Detailed Google Flow prompt with camera movement, lighting, and animation details.",
      "reference_images": []
    }}
  ]
}}
Generate 3 scenes.
"""
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    data = json.loads(response.text)

    metadata = {
        "title": data["title"],
        "description": data["description"],
        "tags": data.get("tags", []),
    }
    manifest = build_scene_manifest(data)

    (output_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    (output_dir / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    (output_dir / "scene_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"[Stage 1] Saved metadata.json, script.json, and scene_manifest.json ({len(manifest['scenes'])} scenes).")
    return data


if __name__ == "__main__":
    generate_script_and_prompts(os.environ.get("CUSTOM_TOPIC", ""))
