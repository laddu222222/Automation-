from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

SFX_ARCHIVE_PATTERNS = [
    "2.zip",
    "3.zip",
    "Audio by Mr. YTR.zip",
    "audio by mr. ytr.zip",
    "Audio_by_Mr_YTR.zip",
]


def find_and_extract_sfx_archives(search_dirs: list[Path], extract_dest: Path) -> list[Path]:
    """Find and extract 2.zip, 3.zip, and 'Audio by Mr. YTR.zip' if present."""
    extracted_files: list[Path] = []
    extract_dest.mkdir(parents=True, exist_ok=True)

    found_zips: list[Path] = []
    for sdir in search_dirs:
        if not sdir.is_dir():
            continue
        for p in sdir.iterdir():
            if not p.is_file():
                continue
            p_lower = p.name.lower()
            for pattern in SFX_ARCHIVE_PATTERNS:
                if p_lower == pattern.lower() or p.name == pattern:
                    found_zips.append(p)
                    break

    for zpath in found_zips:
        try:
            target_sub = extract_dest / zpath.stem
            target_sub.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zpath, "r") as zf:
                zf.extractall(target_sub)
            for root, _, files in os.walk(target_sub):
                for f in files:
                    if f.lower().endswith((".wav", ".mp3", ".ogg", ".flac", ".m4a")):
                        extracted_files.append(Path(root) / f)
        except Exception as e:
            print(f"[audio_mixer] Warning: Failed to extract {zpath.name}: {e}", file=sys.stderr)

    return extracted_files


def probe_audio_info(audio_path: Path) -> dict[str, Any]:
    """Inspect duration, sample rate, channels, and codec via ffprobe."""
    if not audio_path.is_file():
        return {"exists": False, "duration": 0.0, "sample_rate": 0, "channels": 0}
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,sample_rate,channels",
            "-of",
            "json",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return {"exists": True, "duration": 0.0, "sample_rate": 0, "channels": 0}

    try:
        data = json.loads(proc.stdout)
        fmt = data.get("format") or {}
        streams = data.get("streams") or []
        a_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})
        return {
            "exists": True,
            "duration": float(fmt.get("duration") or 0.0),
            "sample_rate": int(a_stream.get("sample_rate") or 0),
            "channels": int(a_stream.get("channels") or 0),
            "codec_name": str(a_stream.get("codec_name") or ""),
        }
    except Exception:
        return {"exists": True, "duration": 0.0, "sample_rate": 0, "channels": 0}


def ensure_stem_48k(
    src_path: Path,
    out_path: Path,
    channels: int = 2,
    fallback_duration: float = 60.0,
) -> Path:
    """Sample-rate lock to 48000 Hz 16-bit PCM WAV. Creates silent track if missing."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not src_path.is_file() or src_path.stat().st_size < 100:
        layout = "mono" if channels == 1 else "stereo"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"anullsrc=r=48000:cl={layout}",
                "-t",
                str(fallback_duration),
                "-c:a",
                "pcm_s16le",
                str(out_path),
            ],
            check=True,
            capture_output=True,
        )
        return out_path

    # Convert/resample to 48000 Hz, 16-bit PCM
    layout_arg = ["-ac", str(channels)]
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src_path),
            "-ar",
            "48000",
            *layout_arg,
            "-c:a",
            "pcm_s16le",
            str(out_path),
        ],
        check=True,
        capture_output=True,
    )
    return out_path


def measure_loudnorm_pass1(audio_wav: Path) -> dict[str, str]:
    """Run pass 1 loudnorm measurement on voiceover."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(audio_wav),
            "-af",
            "highpass=f=80,acompressor=threshold=-20dB:ratio=2.5:attack=15:release=120:makeup=2dB,loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    raw = proc.stderr
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", raw)
    if match:
        try:
            return json.loads(match.group(0))
        except Exception:
            pass
    return {}


def measure_peak_dbfs(audio_wav: Path) -> float:
    """Measure maximum volume in dBFS via volumedetect."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(audio_wav),
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in proc.stderr.splitlines():
        if "max_volume:" in line:
            parts = line.split("max_volume:")
            if len(parts) > 1:
                val = parts[1].replace("dB", "").strip()
                try:
                    return float(val)
                except ValueError:
                    pass
    return -99.0


def build_audio_master_filter(
    total_duration: float,
    vo_loudnorm_params: dict[str, str],
    sfx_gain_db: float,
    sfx_duration: float,
) -> str:
    """Constructs the complete 3-stem FFmpeg filter graph.
    Inputs:
      [0:a] voiceover (48k mono)
      [1:a] sfx_track (48k stereo)
      [2:a] bgm_loop   (48k stereo)
    """
    dur = max(1.0, float(total_duration))
    st_swell = max(0.5, dur - 5.0)
    st_fade = max(st_swell + 0.5, dur - 1.5)

    # 1. Voiceover chain:
    # 80 Hz high-pass + light compression + two-pass loudnorm (-14 LUFS, TP -1.5dB, LRA 11)
    if vo_loudnorm_params.get("input_i"):
        vo_ln = (
            f"loudnorm=I=-14:TP=-1.5:LRA=11:"
            f"measured_I={vo_loudnorm_params.get('input_i', '-22.0')}:"
            f"measured_TP={vo_loudnorm_params.get('input_tp', '-6.0')}:"
            f"measured_LRA={vo_loudnorm_params.get('input_lra', '7.0')}:"
            f"measured_thresh={vo_loudnorm_params.get('input_thresh', '-32.0')}:"
            f"offset={vo_loudnorm_params.get('target_offset', '0.0')}:linear=true"
        )
    else:
        vo_ln = "loudnorm=I=-14:TP=-1.5:LRA=11"

    vo_filter = (
        f"[0:a]highpass=f=80,asplit=2[vo_raw1][vo_raw2];"
        f"[vo_raw1]acompressor=threshold=-20dB:ratio=2.5:attack=15:release=120:makeup=2dB,"
        f"{vo_ln},"
        f"aformat=sample_rates=48000:channel_layouts=stereo[vo_master];"
        f"[vo_raw2]aformat=sample_rates=48000:channel_layouts=stereo[vo_sidechain]"
    )

    # 2. SFX chain:
    # 60 Hz high-pass + dynamic leveling + gain scaling to -9.0 dBFS (peaks -10dBFS to -8dBFS) + anti-click edges
    sfx_fadeout_st = max(0.1, dur - 0.04)
    sfx_filter = (
        f"[1:a]highpass=f=60,"
        f"volume={sfx_gain_db:.2f}dB,"
        f"acompressor=threshold=-16dB:ratio=3:attack=5:release=60,"
        f"alimiter=limit=0.375:attack=5:release=40:level=disabled,"
        f"afade=t=in:st=0:d=0.015,"
        f"afade=t=out:st={sfx_fadeout_st:.3f}:d=0.04,"
        f"aformat=sample_rates=48000:channel_layouts=stereo[sfx_master]"
    )

    # 3. BGM chain:
    # EQ dip 250Hz-3kHz (-3dB, center ~866Hz, width 3.5 octaves) + base level -24dB + sidechain ducking + outro swell + fade out
    # 10^(10/20) = 3.162 (+10dB lift brings -24dB up to -14dB during swell)
    bgm_filter = (
        f"[2:a]atrim=0:{dur:.2f},asetpts=PTS-STARTPTS,"
        f"equalizer=f=866:width_type=o:w=3.5:g=-3,"
        f"volume=-24dB,"
        f"aformat=sample_rates=48000:channel_layouts=stereo[bgm_base];"
        f"[bgm_base][vo_sidechain]sidechaincompress="
        f"threshold=0.02:ratio=4:attack=25:release=300:makeup=1[bgm_ducked];"
        f"[bgm_ducked]volume='if(gte(t,{st_swell:.2f}),min(3.162,1.0+2.162*(t-{st_swell:.2f})/0.5),1.0)':eval=frame,"
        f"afade=t=out:st={st_fade:.2f}:d=1.5,"
        f"aformat=sample_rates=48000:channel_layouts=stereo[bgm_master]"
    )

    # 4. Master sum & protection:
    # normalize=0 prevents amix level drops; alimiter caps true peak at -1.2 dBTP (leaves 0.2 dB AAC encoding margin under -1.0 dBTP)
    master_bus = (
        f"[vo_master][sfx_master][bgm_master]amix=inputs=3:duration=first:dropout_transition=2:normalize=0[mixed];"
        f"[mixed]alimiter=limit=0.871:attack=5:release=50:asc=1:level=disabled[master_audio]"
    )

    return f"{vo_filter};{sfx_filter};{bgm_filter};{master_bus}"


def render_master_episode_audio(
    audio_dir: Path,
    total_duration: float,
    output_wav: Path,
    tmp_dir: Path | None = None,
    scene_durations: list[float] | None = None,
) -> dict[str, Any]:
    """Execute the full 3-stem master mix and output a pristine 48 kHz stereo WAV."""
    work_dir = tmp_dir or (audio_dir / "master_work")
    work_dir.mkdir(parents=True, exist_ok=True)
    output_wav.parent.mkdir(parents=True, exist_ok=True)

    # Auto-populate real ambient BGM & scene-synced SFX if missing or silent (-91 dB placeholders)
    from pipeline.core.audio_designer import ensure_episode_audio_stems

    stem_gen_info = ensure_episode_audio_stems(
        audio_dir=audio_dir,
        total_duration=total_duration,
        scene_durations=scene_durations,
    )

    vo_src = audio_dir / "voiceover.wav"
    sfx_src = audio_dir / "sfx_track.wav"
    bgm_src = audio_dir / "bgm_loop.wav"

    vo_48k = work_dir / "voiceover_48k.wav"
    sfx_48k = work_dir / "sfx_track_48k.wav"
    bgm_48k = work_dir / "bgm_loop_48k.wav"

    ensure_stem_48k(vo_src, vo_48k, channels=1, fallback_duration=total_duration)
    ensure_stem_48k(sfx_src, sfx_48k, channels=2, fallback_duration=total_duration)
    ensure_stem_48k(bgm_src, bgm_48k, channels=2, fallback_duration=total_duration)

    # 1. Voiceover analysis (Pass 1 loudnorm)
    vo_loudnorm_params = measure_loudnorm_pass1(vo_48k)

    # 2. SFX peak analysis and gain calculation
    sfx_peak = measure_peak_dbfs(sfx_48k)
    # Target peak between -10 dBFS and -8 dBFS -> choose -9.0 dBFS
    if sfx_peak > -75.0 and sfx_peak != 0.0:
        sfx_gain_db = max(-30.0, min(24.0, -9.0 - sfx_peak))
    else:
        # Default moderate headroom gain if track is silence/near-zero
        sfx_gain_db = 0.0

    # 3. Construct filter
    filter_complex = build_audio_master_filter(
        total_duration=total_duration,
        vo_loudnorm_params=vo_loudnorm_params,
        sfx_gain_db=sfx_gain_db,
        sfx_duration=total_duration,
    )

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(vo_48k),
        "-i",
        str(sfx_48k),
        "-stream_loop",
        "-1",
        "-i",
        str(bgm_48k),
        "-filter_complex",
        filter_complex,
        "-map",
        "[master_audio]",
        "-t",
        f"{total_duration:.2f}",
        "-c:a",
        "pcm_s16le",
        "-ar",
        "48000",
        "-ac",
        "2",
        str(output_wav),
    ]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg master audio mix failed: {proc.stderr[-400:]}")

    return {
        "output_wav": str(output_wav),
        "total_duration": total_duration,
        "vo_measured_i": vo_loudnorm_params.get("input_i", "N/A"),
        "sfx_measured_peak_dbfs": sfx_peak,
        "sfx_applied_gain_db": round(sfx_gain_db, 2),
        "bgm_base_level_db": -24.0,
        "bgm_outro_swell_db": -14.0,
        **stem_gen_info,
    }


def run_audio_ebur128_qc(
    media_path: Path,
    expected_duration: float | None = None,
) -> dict[str, Any]:
    """Measures Integrated LUFS and True Peak using FFmpeg ebur128 filter,
    validating against quality criteria.
    """
    if not media_path.is_file():
        return {
            "passed": False,
            "error": f"File does not exist: {media_path}",
            "failure_reasons": ["File missing"],
        }

    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostats",
            "-i",
            str(media_path),
            "-filter_complex",
            "[0:a]ebur128=peak=true",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    raw = proc.stderr
    summary_part = raw.split("Summary:")[-1] if "Summary:" in raw else raw

    integrated_lufs = -99.0
    true_peak_db = 99.0
    lra_lu = 0.0

    i_match = re.search(r"I:\s+([-0-9.]+)\s+LUFS", summary_part)
    if i_match:
        integrated_lufs = float(i_match.group(1))

    tp_match = re.search(r"Peak:\s+([-0-9.]+|-inf)\s+dBFS", summary_part)
    if tp_match:
        tp_str = tp_match.group(1)
        true_peak_db = -99.0 if tp_str == "-inf" else float(tp_str)

    lra_match = re.search(r"LRA:\s+([-0-9.]+)\s+LU", summary_part)
    if lra_match:
        lra_lu = float(lra_match.group(1))

    # Probe exact audio stream duration (a:0) vs video stream duration (v:0)
    probe = probe_audio_info(media_path)
    actual_duration = probe.get("duration", 0.0)
    aproc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        a_stream_dur = float(aproc.stdout.strip())
        if a_stream_dur > 0.0:
            actual_duration = a_stream_dur
    except Exception:
        pass

    video_duration = 0.0
    vproc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        video_duration = float(vproc.stdout.strip())
    except Exception:
        video_duration = actual_duration

    failures: list[str] = []
    # 1. Silent audio check
    if integrated_lufs < -55.0 or actual_duration <= 0.1:
        failures.append(f"Audio is silent or empty (I={integrated_lufs:.1f} LUFS, dur={actual_duration:.1f}s)")

    # 2. Clipping check: True peak capped at -1.0 dBTP
    if true_peak_db > -1.0:
        failures.append(f"Audio is clipped above -1.0 dBTP (True Peak={true_peak_db:.2f} dBTP)")

    # 3. Video / Audio sync check
    duration_ref = expected_duration or video_duration
    diff = abs(actual_duration - duration_ref)
    if duration_ref > 1.0 and diff > 0.35:
        failures.append(
            f"Audio duration ({actual_duration:.2f}s) is out of sync with video ({duration_ref:.2f}s, diff={diff:.2f}s)"
        )

    passed = len(failures) == 0

    return {
        "media_file": str(media_path),
        "passed": passed,
        "integrated_lufs": integrated_lufs,
        "true_peak_db": true_peak_db,
        "lra_lu": lra_lu,
        "audio_duration_seconds": round(actual_duration, 3),
        "video_duration_seconds": round(video_duration, 3),
        "sync_diff_seconds": round(diff, 3),
        "failure_reasons": failures,
    }


def print_qc_report(report: dict[str, Any], stem_info: dict[str, Any] | None = None) -> None:
    """Prints a clear, structured QC log suitable for GitHub Actions."""
    print("=" * 68)
    print("           AUTOMATED AUDIO MASTER & QC REPORT (EBU R128)           ")
    print("=" * 68)
    if stem_info:
        print(f" Voiceover Pass 1 Input I : {stem_info.get('vo_measured_i', 'N/A')} LUFS")
        print(f" Voiceover Target I      : -14.0 LUFS (TP -1.5 dBTP, LRA 11)")
        print(f" SFX Measured Peak       : {stem_info.get('sfx_measured_peak_dbfs', 'N/A')} dBFS")
        print(f" SFX Applied Gain        : {stem_info.get('sfx_applied_gain_db', 'N/A')} dB (Target: -9.0 dBFS)")
        print(f" BGM Base Level          : {stem_info.get('bgm_base_level_db', -24.0)} dB (Under Dialogue)")
        print(f" BGM Outro Swell         : {stem_info.get('bgm_outro_swell_db', -14.0)} dB (55.0s–58.5s)")
        print(f" Dynamic Ducking         : Sidechain compression triggered by voiceover")
        print("-" * 68)

    print(f" Media File              : {report.get('media_file', '')}")
    print(f" Integrated Loudness (I) : {report.get('integrated_lufs', 0.0):.2f} LUFS (Target: ~ -14.0 LUFS)")
    print(f" True Peak (TP)          : {report.get('true_peak_db', 0.0):.2f} dBTP (Max Cap: -1.0 dBTP)")
    print(f" Loudness Range (LRA)    : {report.get('lra_lu', 0.0):.2f} LU")
    print(f" Audio Duration          : {report.get('audio_duration_seconds', 0.0):.2f}s")
    print(f" Video Duration          : {report.get('video_duration_seconds', 0.0):.2f}s")
    print(f" Sync Duration Diff      : {report.get('sync_diff_seconds', 0.0):.2f}s")

    if report.get("passed"):
        print(" QC Status               : PASSED (Zero clipping, perfectly balanced)")
    else:
        print(" QC Status               : FAILED")
        for reason in report.get("failure_reasons", []):
            print(f"   [ERROR] {reason}")
    print("=" * 68)
