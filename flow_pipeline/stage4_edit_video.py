"""Stage 4: Automated Video Editing (FFmpeg + Edge-TTS Voiceover)."""

import asyncio
import json
import subprocess
from pathlib import Path


async def _synthesize_voiceover(text: str, out_audio: Path) -> None:
    import edge_tts
    communicate = edge_tts.Communicate(text, voice="en-US-AndrewNeural")
    await communicate.save(str(out_audio))


def resolve_ordered_clips(
    validated_clips_path: Path = Path("output/validated_clips.json"),
    manifest_path: Path = Path("output/scene_manifest.json"),
    run_dir_file: Path = Path("output/current_run_dir.txt"),
) -> list[Path]:
    """Resolve clips in manifest scene order."""
    if validated_clips_path.is_file():
        paths = [Path(p) for p in json.loads(validated_clips_path.read_text(encoding="utf-8"))]
        if paths and all(p.is_file() for p in paths):
            return paths

    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        scenes = sorted(manifest.get("scenes", []), key=lambda s: s["scene_order"])
        paths = [Path(s["imported_path"]) for s in scenes if s.get("imported_path")]
        if paths and len(paths) == len(scenes) and all(p.is_file() for p in paths):
            return paths

    if run_dir_file.is_file():
        run_dir = Path(run_dir_file.read_text(encoding="utf-8").strip())
        clips = sorted(run_dir.glob("scene_*.mp4"))
        if clips:
            return clips

    raise RuntimeError("No validated clips found in manifest order or current_run_dir.")


def edit_and_render_video(
    script_path: Path = Path("output/script.json"),
    output_video: Path = Path("output/final_edited_video.mp4"),
) -> Path:
    """Concatenate ordered scene clips, sync voiceover, and render YouTube-ready MP4."""
    script_data = json.loads(script_path.read_text(encoding="utf-8"))
    clips = resolve_ordered_clips()

    voiceover_path = Path("output/voiceover.mp3")
    asyncio.run(_synthesize_voiceover(script_data["narration"], voiceover_path))

    concat_list = Path("output/concat.txt")
    concat_list.write_text(
        "\n".join(f"file '{c.resolve()}'" for c in clips),
        encoding="utf-8",
    )

    cmd = [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_list),
        "-i", str(voiceover_path),
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest",
        "-movflags", "+faststart",
        str(output_video),
    ]
    subprocess.run(cmd, check=True)

    if not output_video.exists() or output_video.stat().st_size == 0:
        raise RuntimeError("Final edited video is missing or empty.")

    print(f"[Stage 4] Rendered {output_video} ({output_video.stat().st_size} bytes)")
    return output_video


if __name__ == "__main__":
    edit_and_render_video()
