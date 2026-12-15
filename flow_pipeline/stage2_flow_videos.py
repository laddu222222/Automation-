"""Stage 2: Google Flow / Veo Video Generation & Android Clip Import."""

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

SUPPORTED_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}


def _probe_video_duration(path: Path) -> float | None:
    """Return video duration in seconds via ffprobe, or None if unreadable."""
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        return float(res.stdout.strip())
    except FileNotFoundError:
        # ffprobe not installed; fallback to size-only check
        return 1.0
    except Exception:
        return None


def import_android_clips(
    manifest_path: Path = Path("output/scene_manifest.json"),
    import_dir: Path | None = None,
    report_path: Path = Path("output/import_report.json"),
    validated_clips_path: Path = Path("output/validated_clips.json"),
) -> dict:
    """Validate and map user-imported Google Flow Android clips to manifest scenes."""
    if not manifest_path.is_file():
        raise RuntimeError(f"Scene manifest not found: {manifest_path}. Run Stage 1 first.")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    scenes = sorted(manifest.get("scenes", []), key=lambda s: s["scene_order"])
    if not scenes:
        raise RuntimeError("Scene manifest contains no scenes.")

    src_dir = import_dir or Path(os.environ.get("FLOW_IMPORT_DIR", "raw_flow_videos/android_import"))
    src_dir.mkdir(parents=True, exist_ok=True)

    all_files = [p for p in src_dir.iterdir() if p.is_file()]
    expected_names = {s["expected_filename"]: s for s in scenes}
    expected_stems = {Path(s["expected_filename"]).stem: s for s in scenes}

    # Detect duplicates by stem (e.g., scene_001.mp4 and scene_001.mov)
    stem_matches: dict[str, list[Path]] = {}
    unexpected_files: list[str] = []
    for f in all_files:
        if f.suffix.lower() not in SUPPORTED_VIDEO_EXTS:
            unexpected_files.append(f.name)
            continue
        if f.stem in expected_stems:
            stem_matches.setdefault(f.stem, []).append(f)
        else:
            unexpected_files.append(f.name)

    duplicates = {stem: [p.name for p in paths] for stem, paths in stem_matches.items() if len(paths) > 1}
    missing_scenes: list[str] = []
    invalid_clips: list[dict] = []
    validated_clips: list[str] = []

    for scene in scenes:
        sid = scene["scene_id"]
        exp_name = scene["expected_filename"]
        stem = Path(exp_name).stem
        candidates = stem_matches.get(stem, [])

        if not candidates:
            scene["import_status"] = "missing"
            scene["validation_status"] = "failed"
            missing_scenes.append(sid)
            continue

        if len(candidates) > 1:
            scene["import_status"] = "duplicate"
            scene["validation_status"] = "failed"
            invalid_clips.append({"scene_id": sid, "reason": f"Multiple files match {stem}: {[c.name for c in candidates]}"})
            continue

        clip_path = candidates[0]
        if clip_path.stat().st_size <= 0:
            scene["import_status"] = "invalid"
            scene["validation_status"] = "failed"
            invalid_clips.append({"scene_id": sid, "file": clip_path.name, "reason": "Empty file (0 bytes)"})
            continue

        duration = _probe_video_duration(clip_path)
        if duration is None or duration < 0.5:
            scene["import_status"] = "invalid"
            scene["validation_status"] = "failed"
            invalid_clips.append({"scene_id": sid, "file": clip_path.name, "reason": f"Unreadable or too short ({duration}s)"})
            continue

        scene["import_status"] = "imported"
        scene["validation_status"] = "passed"
        scene["imported_path"] = str(clip_path)
        scene["actual_duration_sec"] = round(duration, 2)
        validated_clips.append(str(clip_path))

    report = {
        "mode": "android_import",
        "episode_id": manifest.get("episode_id"),
        "import_dir": str(src_dir),
        "total_scenes": len(scenes),
        "validated_count": len(validated_clips),
        "missing_scenes": missing_scenes,
        "duplicates": duplicates,
        "invalid_clips": invalid_clips,
        "unexpected_files": unexpected_files,
        "validated_clips": validated_clips,
        "status": "passed" if (not missing_scenes and not invalid_clips and not duplicates) else "failed",
    }

    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    validated_clips_path.write_text(json.dumps(validated_clips, indent=2), encoding="utf-8")

    if report["status"] != "passed":
        raise RuntimeError(
            f"[Stage 2] Android import validation failed: missing={missing_scenes}, "
            f"duplicates={list(duplicates.keys())}, invalid={invalid_clips}. "
            f"Place clips named scene_001.mp4, scene_002.mp4, ... into {src_dir}"
        )

    print(f"[Stage 2] Android import passed: {len(validated_clips)}/{len(scenes)} clips validated.")
    return report


def _create_fallback_clip(out_path: Path, text: str, duration: int = 5) -> None:
    """Create an animated fallback MP4 clip via FFmpeg (zoom/pan + fade) if Veo API is unavailable."""
    safe_text = text[:55].replace(":", " ").replace("'", "")
    frames = duration * 30
    cmd = [
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", f"color=c=0x0f172a:s=1280x720:d={duration}",
        "-vf", (
            f"drawbox=x='iw/2+200*sin(2*PI*t/{duration})':y='ih/2+100*cos(2*PI*t/{duration})':"
            f"w=180:h=180:color=0x38bdf8@0.35:t=fill,"
            f"zoompan=z='min(zoom+0.002,1.25)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=30,"
            f"drawtext=text='{safe_text}':fontcolor=white:fontsize=30:x=(w-text_w)/2:y=(h-text_h)/2,"
            f"fade=t=in:st=0:d=0.5,fade=t=out:st={max(0, duration - 0.5)}:d=0.5"
        ),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30", str(out_path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def generate_flow_videos(
    script_path: Path = Path("output/script.json"),
    raw_root: Path = Path("raw_flow_videos"),
) -> Path:
    """Run Stage 2 in either android_import mode or Veo API mode."""
    mode = os.environ.get("FLOW_MODE", "api").strip().lower()
    if mode == "android_import":
        import_android_clips()
        return Path(os.environ.get("FLOW_IMPORT_DIR", "raw_flow_videos/android_import"))

    script_data = json.loads(script_path.read_text(encoding="utf-8"))
    scenes = script_data.get("scenes", [])
    if not scenes:
        raise RuntimeError("No scenes found in script.json.")

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    run_dir = raw_root / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    Path("output/current_run_dir.txt").write_text(str(run_dir), encoding="utf-8")

    api_key = (
        os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GEMINI_API_KEY_2")
        or os.environ.get("GEMINI_API_KEY_3")
    )
    if api_key:
        from google import genai
        client = genai.Client(api_key=api_key)
    else:
        client = None

    validated_clips: list[str] = []
    for idx, scene in enumerate(scenes, start=1):
        prompt = scene.get("visual_prompt", "")
        clip_path = run_dir / f"scene_{idx:03d}.mp4"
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
        validated_clips.append(str(clip_path))

    Path("output/validated_clips.json").write_text(json.dumps(validated_clips, indent=2), encoding="utf-8")
    print(f"[Stage 2] All {len(scenes)} clips saved to {run_dir}")
    return run_dir


if __name__ == "__main__":
    generate_flow_videos()
