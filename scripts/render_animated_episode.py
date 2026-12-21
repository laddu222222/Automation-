#!/usr/bin/env python3
"""Render animated, audio-reactive podcast scene clips + real BGM & SFX stems for build_video.sh."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from pipeline.core.audio_designer import ensure_episode_audio_stems
from pipeline.core.lipsync_engine import (
    render_audio_reactive_scene_clip,
    resolve_lipsync_backend,
    resolve_studio_frame_for_scene,
    try_external_lipsync_api,
)
from pipeline.core.video_engine import generate_body_animation_hf, has_gradio_client


def _slice_voiceover_segment(
    voiceover_wav: Path,
    start_sec: float,
    dur_sec: float,
    out_wav: Path,
) -> Path | None:
    if not voiceover_wav.is_file():
        return None
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-ss",
            f"{start_sec:.3f}",
            "-t",
            f"{dur_sec:.3f}",
            "-i",
            str(voiceover_wav),
            "-ar",
            "48000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        check=False,
    )
    return out_wav if proc.returncode == 0 and out_wav.is_file() else None


def _load_scenes(ep_dir: Path) -> list[dict[str, Any]]:
    ep_json = ep_dir / "episode.json"
    if ep_json.is_file():
        data = json.loads(ep_json.read_text(encoding="utf-8"))
        scenes = data.get("scenes", [])
        if scenes:
            return scenes

    # Fallback default 10-scene structure matching root build_video.sh
    default_durs = [4.0, 5.0, 6.0, 7.0, 7.0, 6.0, 7.0, 7.0, 6.0, 5.0]
    return [
        {
            "frame": idx + 1,
            "scene_index": idx + 1,
            "duration": dur,
            "speaker": "male_host" if idx % 2 == 0 else "female_guest",
            "text": "",
        }
        for idx, dur in enumerate(default_durs)
    ]


def main() -> int:
    import os

    parser = argparse.ArgumentParser(
        description="Render animated studio clips (Wan 2.1 ZeroGPU + LivePortrait/SadTalker or FFmpeg audio-reactive fallback + BGM/SFX stems)."
    )
    parser.add_argument("ep_dir", help="Episode directory or root workspace containing audio/ and frames/")
    parser.add_argument("--assets-dir", type=str, default=str(_ROOT / "assets" / "characters"))
    parser.add_argument("--silent-video-out", type=str, default=None)
    args = parser.parse_args()

    ep_dir = Path(args.ep_dir).resolve()
    frames_dir = ep_dir / "frames"
    frames_ready_dir = ep_dir / "frames_ready"
    audio_dir = ep_dir / "audio"
    build_dir = ep_dir / "build"
    assets_dir = Path(args.assets_dir).resolve()

    frames_ready_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)
    build_dir.mkdir(parents=True, exist_ok=True)

    scenes = _load_scenes(ep_dir)
    scene_durations = [max(0.5, float(sc.get("duration", 4.0))) for sc in scenes]
    total_dur = sum(scene_durations)

    # 1. Replace silent (-91 dB) BGM / SFX placeholders with real ambient BGM & scene-synced SFX
    stem_status = ensure_episode_audio_stems(
        audio_dir=audio_dir,
        total_duration=total_dur,
        scene_durations=scene_durations,
        search_dirs=[audio_dir, ep_dir, ep_dir.parent, _ROOT / "audio", _ROOT / "assets", _ROOT],
        force_replace_silent=True,
    )
    print(
        f"[animate] Audio stems ready (bgm_generated={stem_status['bgm_generated']}, "
        f"sfx_generated={stem_status['sfx_generated']}, extracted_sfx={stem_status['extracted_sfx_count']})"
    )

    voiceover_wav = audio_dir / "voiceover.wav"
    backend = resolve_lipsync_backend("auto")
    use_hf_wan = (
        os.environ.get("ENABLE_HF_VIDEO", "").strip() == "1" or bool(os.environ.get("HF_TOKEN", "").strip())
    ) and has_gradio_client()
    wan_cache: dict[str, Path] = {}
    wan_cache_dir = build_dir / "hf_wan_cache"
    print(f"[animate] Rendering {len(scenes)} animated clips via '{backend}' (hf_wan={use_hf_wan})...")

    clips_txt = build_dir / "clips.txt"
    clip_lines: list[str] = []
    cursor = 0.0

    for idx, sc in enumerate(scenes):
        frame_num = int(sc.get("frame") or sc.get("scene_index") or (idx + 1))
        dur = max(0.5, float(sc.get("duration", 4.0)))
        speaker = str(sc.get("speaker") or sc.get("role") or ("male_host" if idx % 2 == 0 else "female_guest"))
        caption = str(sc.get("text") or "").strip()

        raw_frame = frames_dir / f"frame_{frame_num:03d}.png"
        ready_plate = frames_ready_dir / f"plate_{frame_num:03d}.png"
        visual_plate = resolve_studio_frame_for_scene(
            frame_path=raw_frame,
            speaker=speaker,
            scene_index=frame_num,
            assets_dir=assets_dir,
            out_plate=ready_plate,
        )

        # Optional Step 1: Wan 2.1 ZeroGPU character body animation (cached per plate)
        visual_input = visual_plate
        is_video_in = False
        if use_hf_wan:
            cache_key = str(visual_plate.resolve())
            if cache_key not in wan_cache:
                wan_mp4 = wan_cache_dir / f"wan_{frame_num:03d}.mp4"
                if not wan_mp4.is_file():
                    res = generate_body_animation_hf(visual_plate, wan_mp4)
                    if res.get("ok") and wan_mp4.is_file():
                        wan_cache[cache_key] = wan_mp4
                else:
                    wan_cache[cache_key] = wan_mp4
            if cache_key in wan_cache:
                visual_input = wan_cache[cache_key]
                is_video_in = True

        vo_slice = _slice_voiceover_segment(
            voiceover_wav=voiceover_wav,
            start_sec=cursor,
            dur_sec=dur,
            out_wav=build_dir / f"vo_slice_{idx + 1:02d}.wav",
        )
        cursor += dur

        clip_out = build_dir / f"clip_{idx + 1:02d}.mp4"
        is_last = idx == len(scenes) - 1

        used_external = False
        if backend in ("hf_zerogpu", "custom_http", "synclabs") and vo_slice is not None:
            api_clip = build_dir / f"api_clip_{idx + 1:02d}.mp4"
            if try_external_lipsync_api(backend, visual_input, vo_slice, api_clip):
                render_audio_reactive_scene_clip(
                    visual_input=api_clip,
                    audio_path=vo_slice,
                    out_mp4=clip_out,
                    duration_sec=dur,
                    speaker=speaker,
                    scene_index=frame_num,
                    caption_text=caption,
                    width=1920,
                    height=1080,
                    fps=30,
                    is_video_input=True,
                    fade_out_final=is_last,
                )
                api_clip.unlink(missing_ok=True)
                used_external = True

        if not used_external:
            render_audio_reactive_scene_clip(
                visual_input=visual_input,
                audio_path=vo_slice,
                out_mp4=clip_out,
                duration_sec=dur,
                speaker=speaker,
                scene_index=frame_num,
                caption_text=caption,
                width=1920,
                height=1080,
                fps=30,
                is_video_input=is_video_in,
                fade_out_final=is_last,
            )

        escaped = str(clip_out.resolve()).replace("'", "'\\''")
        clip_lines.append(f"file '{escaped}'")

    clips_txt.write_text("\n".join(clip_lines) + "\n", encoding="utf-8")

    silent_out = Path(args.silent_video_out) if args.silent_video_out else (build_dir / "video_silent.mp4")
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(clips_txt),
            "-c",
            "copy",
            str(silent_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        print(f"[animate] Error concatenating clips: {proc.stderr[-300:]}", file=sys.stderr)
        return 1

    print(f"[animate] Built animated silent video: {silent_out} ({total_dur:.2f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
