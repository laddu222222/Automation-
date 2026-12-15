"""Stage 1: Automated Script & Scene Prompt Generation using Google Gemini API."""

import json
import os
from pathlib import Path
from google import genai
from google.genai import types


def generate_script_and_prompts(topic: str = "", output_dir: Path = Path("output")) -> dict:
    """Generate narration script, Google Flow scene prompts, and YouTube metadata."""
    output_dir.mkdir(parents=True, exist_ok=True)
    api_key = (
        os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GEMINI_API_KEY_2")
        or os.environ.get("GEMINI_API_KEY_3")
    )
    if not api_key:
        raise RuntimeError("Missing GOOGLE_API_KEY or GEMINI_API_KEY environment variable.")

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
      "visual_prompt": "Detailed Google Flow prompt with camera movement (e.g., slow dolly-in, tracking shot, pan), lighting, and animation details."
    }},
    {{
      "scene_number": 2,
      "visual_prompt": "Detailed Google Flow prompt with camera movement, lighting, and animation details."
    }},
    {{
      "scene_number": 3,
      "visual_prompt": "Detailed Google Flow prompt with camera movement, lighting, and animation details."
    }}
  ]
}}
"""
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    data = json.loads(response.text)

    metadata = {
        "title": data["title"],
        "description": data["description"],
        "tags": data.get("tags", []),
    }
    (output_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    (output_dir / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"[Stage 1] Saved metadata.json and script.json ({len(data.get('scenes', []))} scenes).")
    return data


if __name__ == "__main__":
    generate_script_and_prompts(os.environ.get("CUSTOM_TOPIC", ""))
