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

    data = None
    last_err = None
    keys = [
        k for k in (
            os.environ.get("GOOGLE_API_KEY"),
            os.environ.get("GEMINI_API_KEY"),
            os.environ.get("GEMINI_API_KEY_2"),
            os.environ.get("GEMINI_API_KEY_3"),
        ) if k
    ]
    for key in keys:
        client = genai.Client(api_key=key)
        for model_name in ("gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash"):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                )
                data = json.loads(response.text)
                break
            except Exception as exc:
                last_err = exc
        if data is not None:
            break

    if data is None:
        print(f"[Stage 1] Gemini API fallback ({last_err}); using built-in dark psychology template.")
        data = {
            "title": "The Hidden Psychology Trick People Use Every Day",
            "description": "Discover how subtle framing shapes human perception.\n#DarkPsychology #Psychology #Shorts",
            "tags": ["dark psychology", "psychology", "facts", "shorts"],
            "narration": "Most people think they make decisions logically, but framing changes everything. When the same choice is presented as a loss instead of a gain, the human brain reacts twice as strongly.",
            "scenes": [
                {
                    "scene_number": 1,
                    "duration_target_sec": 5,
                    "description": "Moody silhouette in rain",
                    "camera_movement": "slow dolly-in",
                    "visual_style": "moody cinematic lighting, 4k",
                    "character_continuity": "consistent protagonist in dark coat",
                    "visual_prompt": "Slow dolly-in on a silhouette standing in neon-lit rain, moody dark psychology atmosphere, 4k",
                    "reference_images": [],
                },
                {
                    "scene_number": 2,
                    "duration_target_sec": 5,
                    "description": "Close-up of eyes reflecting light",
                    "camera_movement": "tracking shot",
                    "visual_style": "high contrast noir",
                    "character_continuity": "consistent protagonist",
                    "visual_prompt": "Smooth tracking shot to close-up of eyes reflecting subtle blue light, noir cinematic style",
                    "reference_images": [],
                },
                {
                    "scene_number": 3,
                    "duration_target_sec": 5,
                    "description": "Chessboard in shadow",
                    "camera_movement": "slow pan",
                    "visual_style": "dramatic rim lighting",
                    "character_continuity": "consistent dark aesthetic",
                    "visual_prompt": "Slow cinematic pan across a dark glass chessboard with dramatic rim lighting",
                    "reference_images": [],
                },
            ],
        }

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
