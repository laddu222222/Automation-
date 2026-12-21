"""Stage 2: Google Flow / Veo Video Generation with Date-Stamped Folders."""

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from google import genai


def _create_fallback_clip(out_path: Path, text: str, duration: int = 5) -> None:
    """Create a valid cinematic fallback MP4 clip via FFmpeg if Veo API is unavailable."""
    safe_text = text[:60].replace(":", " ").replace("'", "")
    cmd = [
        "ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x111827:s=1280x720:d={duration}",
        "-vf", f"drawtext=text='{safe_text}':fontcolor=white:fontsize=28:x=(w-text_w)/2:y=(h-text_h)/2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30", str(out_path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def generate_flow_videos(
    script_path: Path = Path("output/script.json"),
    raw_root: Path = Path("raw_flow_videos"),
) -> Path:
    """Generate scene clips into raw_flow_videos/YYYY-MM-DD_HHMM/."""
    script_data = json.loads(script_path.read_text(encoding="utf-8"))
    scenes = script_data.get("scenes", [])
    if not scenes:
        raise RuntimeError("No scenes found in script.json.")

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    run_dir = raw_root / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    Path("output").mkdir(parents=True, exist_ok=True)
    Path("output/current_run_dir.txt").write_text(str(run_dir), encoding="utf-8")

    api_key = (
        os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GEMINI_API_KEY_2")
        or os.environ.get("GEMINI_API_KEY_3")
    )
    client = genai.Client(api_key=api_key) if api_key else None

    for idx, scene in enumerate(scenes, start=1):
        prompt = scene.get("visual_prompt", "")
        clip_path = run_dir / f"scene_{idx:02d}.mp4"
        print(f"[Stage 2] Generating {clip_path} ...")

        generated = False
        if client:
            try:
                operation = client.models.generate_videos(
                    model="veo-2.0-generate-001",
                    prompt=prompt,
                )
                while not operation.done:
                    time.sleep(10)
                    operation = client.operations.get(operation)
                video = operation.response.generated_videos[0]
                client.files.download(file=video.video)
                video.video.save(str(clip_path))
                generated = clip_path.exists() and clip_path.stat().st_size > 0
            except Exception as exc:
                print(f"[Stage 2] Veo API fallback for scene {idx}: {exc}")

        if not generated:
            _create_fallback_clip(clip_path, f"Scene {idx}: {prompt}")

    print(f"[Stage 2] All {len(scenes)} clips saved to {run_dir}")
    return run_dir


if __name__ == "__main__":
    generate_flow_videos()
