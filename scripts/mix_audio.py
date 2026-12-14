#!/usr/bin/env python3
"""CLI utility for per-track cleanup, sidechain ducking, and audio master mixing with automated EBU R128 QC."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

# Add project root to sys.path
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from pipeline.core.audio_mixer import (
    ensure_stem_48k,
    print_qc_report,
    render_master_episode_audio,
    run_audio_ebur128_qc,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Master 3-stem podcast audio with sidechain ducking and EBU R128 QC.")
    parser.add_argument("target", help="Episode directory or audio directory (e.g. podcast-pipeline/episodes/ep001)")
    parser.add_argument("--duration", type=float, default=None, help="Episode duration in seconds (default: probed from video or voiceover)")
    parser.add_argument("--video-in", type=str, default=None, help="Path to silent or draft video MP4 to mux with audio")
    parser.add_argument("--output-mp4", type=str, default=None, help="Destination path for final mastered MP4")
    parser.add_argument("--output-wav", type=str, default=None, help="Destination path for master mixed WAV")
    parser.add_argument("--check-only", action="store_true", help="Only run EBU R128 QC on the target file without re-rendering")

    args = parser.parse_args()
    target_path = Path(args.target).resolve()

    if args.check_only:
        report = run_audio_ebur128_qc(target_path, expected_duration=args.duration)
        print_qc_report(report)
        return 0 if report.get("passed") else 1

    # Locate audio directory
    if (target_path / "audio").is_dir():
        audio_dir = target_path / "audio"
        ep_dir = target_path
    elif target_path.is_dir() and (target_path / "voiceover.wav").is_file():
        audio_dir = target_path
        ep_dir = target_path.parent
    else:
        audio_dir = target_path
        ep_dir = target_path

    # Determine duration
    duration = args.duration
    if duration is None:
        if args.video_in and Path(args.video_in).is_file():
            # Probe from video
            vproc = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    args.video_in,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            try:
                duration = float(vproc.stdout.strip())
            except Exception:
                pass

        if duration is None and (audio_dir / "voiceover.wav").is_file():
            # Probe from voiceover
            aproc = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(audio_dir / "voiceover.wav"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            try:
                duration = float(aproc.stdout.strip())
            except Exception:
                pass

        if duration is None or duration <= 1.0:
            duration = 60.0

    out_wav = Path(args.output_wav) if args.output_wav else (audio_dir / "master_audio.wav")
    print(f"[mix_audio] Mastering 3 stems in {audio_dir} for {duration:.2f}s...")
    stem_info = render_master_episode_audio(
        audio_dir=audio_dir,
        total_duration=duration,
        output_wav=out_wav,
    )

    final_qc_target = out_wav
    # If video muxing requested, combine video + mastered audio
    if args.video_in and Path(args.video_in).is_file():
        out_mp4 = Path(args.output_mp4) if args.output_mp4 else (ep_dir / "final_60s.mp4")
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        print(f"[mix_audio] Muxing video {args.video_in} with mastered audio into {out_mp4}...")
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            args.video_in,
            "-i",
            str(out_wav),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-t",
            f"{duration:.2f}",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            print(f"[mix_audio] Error: FFmpeg video mux failed: {proc.stderr[-300:]}", file=sys.stderr)
            return 1
        final_qc_target = out_mp4

    # Run automated EBU R128 QC
    report = run_audio_ebur128_qc(final_qc_target, expected_duration=duration)
    print_qc_report(report, stem_info=stem_info)

    if not report.get("passed"):
        print("[mix_audio] FAILED: Audio QC validation did not pass.", file=sys.stderr)
        return 1

    print("[mix_audio] SUCCESS: Audio mixed, mastered, and QC verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
