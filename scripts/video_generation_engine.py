#!/usr/bin/env python3
"""Standalone & Episode CLI for the ZeroGPU Video Generation Engine (Wan 2.1 + LivePortrait/SadTalker + FFmpeg)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from pipeline.core.audio_mixer import print_qc_report, run_audio_ebur128_qc
from pipeline.core.tts_client import probe_audio_duration
from pipeline.core.video_engine import (
    DEFAULT_MOTION_PROMPT,
    DEFAULT_NEGATIVE_PROMPT,
    generate_scene_video_with_engine,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate animated & lip-synced podcast video using Wan 2.1 + LivePortrait/SadTalker ZeroGPU (with FFmpeg fallback)."
    )
    parser.add_argument(
        "--image",
        type=str,
        default="character.png",
        help="Path to character or studio still image (default: character.png)",
    )
    parser.add_argument(
        "--audio",
        type=str,
        default="voiceover.mp3",
        help="Path to voiceover audio file (MP3/WAV) (default: voiceover.mp3)",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="final_youtube_video.mp4",
        help="Output MP4 path (default: final_youtube_video.mp4)",
    )
    parser.add_argument("--prompt", type=str, default=DEFAULT_MOTION_PROMPT, help="Motion prompt for Wan 2.1")
    parser.add_argument("--negative-prompt", type=str, default=DEFAULT_NEGATIVE_PROMPT, help="Negative prompt")
    parser.add_argument("--speaker", type=str, default="male_host", help="Speaker role label")
    parser.add_argument("--caption", type=str, default="", help="Optional bottom-safe-zone caption text")
    parser.add_argument("--width", type=int, default=1920, help="Output width (default: 1920)")
    parser.add_argument("--height", type=int, default=1080, help="Output height (default: 1080)")
    parser.add_argument("--no-hf", action="store_true", help="Skip HuggingFace ZeroGPU spaces and run FFmpeg engine directly")
    parser.add_argument("--no-bgm-sfx", action="store_true", help="Do not mix ambient BGM & SFX stems")

    args = parser.parse_args()
    img_path = Path(args.image)
    if not img_path.is_file():
        # Auto-fallback to studio character assets if character.png wasn't copied to CWD
        fallback_img = _ROOT / "assets" / "characters" / "male_host.jpg"
        if args.image == "character.png" and fallback_img.is_file():
            img_path = fallback_img
        else:
            print(f"Error: Character image not found: {img_path}", file=sys.stderr)
            return 1

    audio_path = Path(args.audio) if args.audio else None
    has_audio = audio_path is not None and audio_path.is_file()
    dur = probe_audio_duration(audio_path) if has_audio and audio_path is not None else 5.0
    if dur <= 0.2:
        dur = 5.0

    out_mp4 = Path(args.output)
    res = generate_scene_video_with_engine(
        character_image=img_path,
        audio_file=audio_path if has_audio else None,
        out_mp4=out_mp4,
        duration_sec=dur,
        speaker=args.speaker,
        caption_text=args.caption,
        motion_prompt=args.prompt,
        negative_prompt=args.negative_prompt,
        width=args.width,
        height=args.height,
        use_hf_zerogpu=not args.no_hf,
        master_audio_with_bgm_sfx=not args.no_bgm_sfx,
    )

    print(f"[VideoEngine] Complete: {res['output_mp4']} (engine={res['engine_used']})")
    if has_audio:
        report = run_audio_ebur128_qc(out_mp4, expected_duration=dur)
        print_qc_report(report)
        if not report.get("passed"):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
