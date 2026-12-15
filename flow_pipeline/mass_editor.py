"""Cinematic Mass Editing Engine for Dark Psychology Podcast Automation.

Features:
1. 5-Second Viral Hook Intro with fast zoom cuts, glitch transition, and bass drop.
2. Word-by-word Hormozi-style pop-up ASS captions via faster-whisper (CPU int8).
3. Dynamic Ken Burns motion + Dark Psychology teal/amber grading + vignette + fadeblack transitions.
4. Pro audio mastering (pydub/FFmpeg): whoosh & bass impact SFX, auto-ducked dark ambient BGM, -14 LUFS.
5. Animated golden/white audio waveform overlay reacting to edge-tts voiceover.
6. Auto YouTube chapter timestamps injected into output/metadata.json.
7. Automatic 9:16 vertical YouTube Short spin-off (output/final_short.mp4).
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from flow_pipeline.stage1_script import extract_viral_hook
from pipeline.core.audio_designer import (
    _add_low_boom,
    _add_whoosh,
    _clamp_s16,
    generate_ambient_bgm_wav,
)
from pipeline.core.audio_mixer import (
    build_audio_master_filter,
    ensure_stem_48k,
    measure_loudnorm_pass1,
    measure_peak_dbfs,
)

# Optional heavy media libraries (graceful fallback when running in lean test envs)
try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    HAS_CV2 = True
except ImportError:
    cv2 = None  # type: ignore
    np = None  # type: ignore
    HAS_CV2 = False

try:
    from pydub import AudioSegment  # type: ignore

    HAS_PYDUB = True
except ImportError:
    AudioSegment = None  # type: ignore
    HAS_PYDUB = False

try:
    from faster_whisper import WhisperModel  # type: ignore

    HAS_FASTER_WHISPER = True
except ImportError:
    WhisperModel = None  # type: ignore
    HAS_FASTER_WHISPER = False

try:
    import moviepy.editor as mpy  # type: ignore

    HAS_MOVIEPY = True
except ImportError:
    mpy = None  # type: ignore
    HAS_MOVIEPY = False


SAMPLE_RATE = 48000
TARGET_FPS = 30
WIDTH_16X9 = 1920
HEIGHT_16X9 = 1080
WIDTH_9X16 = 1080
HEIGHT_9X16 = 1920


@dataclass
class WordTiming:
    word: str
    start: float
    end: float


def probe_media_duration(media_path: Path) -> float:
    """Return exact duration in seconds using ffprobe."""
    if not media_path.is_file():
        return 0.0
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return max(0.0, float(proc.stdout.strip()))
    except ValueError:
        return 0.0


def apply_dark_psychology_grade_frame(frame_bgr: Any) -> Any:
    """OpenCV frame processor: deep shadows, cool teal lows, warm amber highs, vignette."""
    if not HAS_CV2 or np is None:
        return frame_bgr
    img = frame_bgr.astype(np.float32) / 255.0
    # Contrast S-curve & deeper shadows
    img = np.clip((img - 0.5) * 1.16 + 0.47, 0.0, 1.0)
    # Split tone (BGR order): push shadows toward teal (B+, G+, R-), highlights toward amber (R+, G+, B-)
    lum = 0.114 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.299 * img[:, :, 2]
    shadow_w = np.clip(1.0 - lum * 1.6, 0.0, 1.0)[:, :, None]
    high_w = np.clip((lum - 0.45) * 1.8, 0.0, 1.0)[:, :, None]
    # BGR adjustments
    img[:, :, 0] = np.clip(img[:, :, 0] + 0.055 * shadow_w[:, :, 0] - 0.05 * high_w[:, :, 0], 0.0, 1.0)
    img[:, :, 1] = np.clip(img[:, :, 1] + 0.015 * shadow_w[:, :, 0] + 0.015 * high_w[:, :, 0], 0.0, 1.0)
    img[:, :, 2] = np.clip(img[:, :, 2] - 0.035 * shadow_w[:, :, 0] + 0.065 * high_w[:, :, 0], 0.0, 1.0)

    # Radial dark edge vignette
    h, w = img.shape[:2]
    y_idx, x_idx = np.ogrid[:h, :w]
    cx, cy = w / 2.0, h / 2.0
    dist2 = ((x_idx - cx) / max(1.0, cx)) ** 2 + ((y_idx - cy) / max(1.0, cy)) ** 2
    vig = np.clip(1.0 - 0.34 * dist2, 0.42, 1.0)[:, :, None]
    img = np.clip(img * vig * 255.0, 0, 255).astype(np.uint8)
    return img


def _ffmpeg_dark_grade_filter() -> str:
    """Fast FFmpeg Dark Psychology grade: deeper shadows, contrast, teal/amber split, vignette."""
    return (
        "eq=contrast=1.14:brightness=-0.035:saturation=0.88,"
        "colorbalance=rs=-0.04:gs=0.01:bs=0.07:rm=-0.02:gm=0.00:bm=0.03:rh=0.07:gh=0.02:bh=-0.06,"
        "vignette=PI/4.2"
    )


def _build_ken_burns_filter(preset_idx: int, duration_sec: float, width: int, height: int) -> str:
    """Build smooth non-static Ken Burns motion filter at TARGET_FPS."""
    frames = max(TARGET_FPS, int(round(duration_sec * TARGET_FPS)))
    denom = max(1, frames - 1)
    preset = preset_idx % 4
    if preset == 0:
        # Smooth slow zoom-in
        zp = f"zoompan=z='min(1.0+0.10*on/{denom},1.10)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={TARGET_FPS}"
    elif preset == 1:
        # Smooth slow zoom-out
        zp = f"zoompan=z='max(1.10-0.09*on/{denom},1.01)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={TARGET_FPS}"
    elif preset == 2:
        # Subtle pan left-to-right with slight zoom
        zp = f"zoompan=z='1.07':d={frames}:x='min(iw-iw/zoom,(iw-iw/zoom)*(on/{denom}))':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={TARGET_FPS}"
    else:
        # Subtle pan right-to-left with slight zoom
        zp = f"zoompan=z='1.07':d={frames}:x='max(0,(iw-iw/zoom)*(1.0-on/{denom}))':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={TARGET_FPS}"

    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height},{zp},{_ffmpeg_dark_grade_filter()},setsar=1,format=yuv420p"
    )


def _create_fallback_clip(out_path: Path, label: str, duration: float = 5.0) -> Path:
    """Deterministic moody studio plate fallback if raw clips are short/missing."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    safe = label[:48].replace(":", " ").replace("'", "")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x0B1320:s={WIDTH_16X9}x{HEIGHT_16X9}:d={duration:.2f}",
            "-vf",
            f"drawtext=text='{safe}':fontcolor=0xFFB000@0.25:fontsize=34:x=(w-text_w)/2:y=(h-text_h)/2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(TARGET_FPS),
            str(out_path),
        ],
        check=True,
        capture_output=True,
    )
    return out_path


def _prepare_looped_motion_clip(
    src_clip: Path,
    out_clip: Path,
    duration_sec: float,
    preset_idx: int,
    fast_hook: bool = False,
) -> Path:
    """Apply Ken Burns motion + Dark Psychology grading onto a Google Flow clip."""
    out_clip.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.8, float(duration_sec))
    src_dur = probe_media_duration(src_clip)

    # First ensure we have enough base frames by looping cleanly if source is shorter than target
    base_loop = out_clip.with_suffix(".loop_tmp.mp4")
    if src_dur < dur + 0.1:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-stream_loop",
                "-1",
                "-i",
                str(src_clip),
                "-t",
                f"{dur:.3f}",
                "-an",
                "-r",
                str(TARGET_FPS),
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                str(base_loop),
            ],
            check=True,
            capture_output=True,
        )
        motion_input = base_loop
    else:
        motion_input = src_clip

    # Sample still or moving frames with smooth zoom/pan expression on scaled video
    # Using crop-based animated Ken Burns over video stream preserves underlying Google Flow motion!
    frames = max(TARGET_FPS, int(round(dur * TARGET_FPS)))
    denom = max(1, frames - 1)
    if fast_hook:
        # Punchy rapid zoom-in / zoom-out for 0:00-0:05 viral hook
        z_expr = (
            f"1.02+0.16*(on/{denom})" if preset_idx % 2 == 0 else f"1.18-0.15*(on/{denom})"
        )
        vf = (
            f"scale=2304:1296:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=2304:1296,"
            f"zoompan=z='{z_expr}':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={WIDTH_16X9}x{HEIGHT_16X9}:fps={TARGET_FPS},"
            f"{_ffmpeg_dark_grade_filter()},setsar=1,format=yuv420p"
        )
    else:
        # Smooth Ken Burns over existing Google Flow motion (d=1 preserves every video frame!)
        preset = preset_idx % 4
        if preset == 0:
            vf_zp = f"zoompan=z='min(1.0+0.09*in/{denom},1.09)':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={WIDTH_16X9}x{HEIGHT_16X9}:fps={TARGET_FPS}"
        elif preset == 1:
            vf_zp = f"zoompan=z='max(1.09-0.08*in/{denom},1.01)':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={WIDTH_16X9}x{HEIGHT_16X9}:fps={TARGET_FPS}"
        elif preset == 2:
            vf_zp = f"zoompan=z='1.06':d=1:x='min(iw-iw/zoom,(iw-iw/zoom)*(in/{denom}))':y='ih/2-(ih/zoom/2)':s={WIDTH_16X9}x{HEIGHT_16X9}:fps={TARGET_FPS}"
        else:
            vf_zp = f"zoompan=z='1.06':d=1:x='max(0,(iw-iw/zoom)*(1.0-in/{denom}))':y='ih/2-(ih/zoom/2)':s={WIDTH_16X9}x{HEIGHT_16X9}:fps={TARGET_FPS}"

        vf = (
            f"scale=2240:1260:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=2240:1260,{vf_zp},{_ffmpeg_dark_grade_filter()},setsar=1,format=yuv420p"
        )

    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(motion_input),
            "-t",
            f"{dur:.3f}",
            "-an",
            "-vf",
            vf,
            "-r",
            str(TARGET_FPS),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            str(out_clip),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    base_loop.unlink(missing_ok=True)
    if proc.returncode != 0:
        # Fallback if zoompan with 'in' behaves differently on older ffmpeg builds
        fallback_vf = _build_ken_burns_filter(preset_idx, dur, WIDTH_16X9, HEIGHT_16X9)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(src_clip),
                "-t",
                f"{dur:.3f}",
                "-an",
                "-vf",
                fallback_vf,
                "-r",
                str(TARGET_FPS),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                str(out_clip),
            ],
            check=True,
            capture_output=True,
        )
    return out_clip


def build_viral_hook_visual(
    clips: list[Path],
    hook_duration: float,
    out_hook_mp4: Path,
    work_dir: Path,
) -> Path:
    """Build 0:00-0:05 viral hook visual with fast zoom cuts and subtle glitch transition."""
    work_dir.mkdir(parents=True, exist_ok=True)
    dur = max(2.0, float(hook_duration))
    num_cuts = min(4, max(2, len(clips) + 1))
    cut_dur = dur / num_cuts

    micro_clips: list[Path] = []
    for i in range(num_cuts):
        src = clips[i % len(clips)]
        mc = work_dir / f"hook_cut_{i:02d}.mp4"
        _prepare_looped_motion_clip(src, mc, cut_dur, preset_idx=i, fast_hook=True)
        # Apply subtle RGB glitch shift + flash on the final micro-cut right before main intro
        if i == num_cuts - 1:
            glitched = work_dir / f"hook_cut_{i:02d}_glitch.mp4"
            glitch_start = max(0.0, cut_dur - 0.30)
            proc = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(mc),
                    "-vf",
                    (
                        f"rgbashift=rh=-10:bv=10:gh=4:enable='gte(t,{glitch_start:.2f})',"
                        f"eq=brightness=0.12:contrast=1.25:enable='gte(t,{glitch_start:.2f})'"
                    ),
                    "-an",
                    "-r",
                    str(TARGET_FPS),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "20",
                    "-pix_fmt",
                    "yuv420p",
                    str(glitched),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0 and glitched.is_file():
                mc = glitched
        micro_clips.append(mc)

    concat_txt = work_dir / "hook_concat.txt"
    concat_txt.write_text(
        "\n".join(f"file '{c.resolve()}'" for c in micro_clips) + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_txt),
            "-t",
            f"{dur:.3f}",
            "-an",
            "-r",
            str(TARGET_FPS),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            str(out_hook_mp4),
        ],
        check=True,
        capture_output=True,
    )
    return out_hook_mp4


def stitch_with_dip_transitions(
    clip_paths: list[Path],
    out_mp4: Path,
    fade_duration: float = 0.40,
) -> Path:
    """Combine scene clips with smooth crossfade / dip-to-black transitions via FFmpeg xfade."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    if len(clip_paths) == 1:
        shutil.copy2(clip_paths[0], out_mp4)
        return out_mp4

    durations = [max(0.8, probe_media_duration(p)) for p in clip_paths]
    effective_fade = min(fade_duration, min(durations) * 0.35)

    # Try MoviePy crossfade/dip composition first only if explicitly enabled, else fast FFmpeg xfade
    inputs: list[str] = []
    for p in clip_paths:
        inputs.extend(["-i", str(p)])

    filter_parts: list[str] = []
    for idx in range(len(clip_paths)):
        filter_parts.append(f"[{idx}:v]fps={TARGET_FPS},format=yuv420p,setpts=PTS-STARTPTS[v{idx}]")

    cur_label = "[v0]"
    cur_dur = durations[0]
    for idx in range(1, len(clip_paths)):
        offset = max(0.1, cur_dur - effective_fade)
        out_label = f"[xf{idx}]" if idx < len(clip_paths) - 1 else "[vout]"
        filter_parts.append(
            f"{cur_label}[v{idx}]xfade=transition=fadeblack:duration={effective_fade:.3f}:offset={offset:.3f}{out_label}"
        )
        cur_label = out_label
        cur_dur = offset + durations[idx]

    cmd = [
        "ffmpeg",
        "-y",
        *inputs,
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[vout]",
        "-an",
        "-r",
        str(TARGET_FPS),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        str(out_mp4),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0 and out_mp4.is_file() and out_mp4.stat().st_size > 1024:
        return out_mp4

    # Fallback concat if xfade encounters mismatched streams
    concat_file = out_mp4.parent / "xfade_fallback_concat.txt"
    concat_file.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in clip_paths) + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_file),
            "-an",
            "-r",
            str(TARGET_FPS),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            str(out_mp4),
        ],
        check=True,
        capture_output=True,
    )
    return out_mp4


def transcribe_word_timestamps(
    audio_path: Path,
    fallback_text: str,
    time_offset: float = 0.0,
) -> list[WordTiming]:
    """Transcribe word-level timestamps using faster-whisper (tiny/base CPU) with safe fallback."""
    duration = max(0.5, probe_media_duration(audio_path))
    words_out: list[WordTiming] = []

    if HAS_FASTER_WHISPER and WhisperModel is not None and audio_path.is_file():
        model_size = os.environ.get("WHISPER_MODEL_SIZE", "tiny").strip() or "tiny"
        try:
            model = WhisperModel(model_size, device="cpu", compute_type="int8")
            segments, _info = model.transcribe(
                str(audio_path),
                word_timestamps=True,
                vad_filter=True,
            )
            for seg in segments:
                for w in getattr(seg, "words", []) or []:
                    token = str(getattr(w, "word", "")).strip()
                    if not token:
                        continue
                    w_start = max(0.0, float(getattr(w, "start", 0.0))) + time_offset
                    w_end = max(w_start + 0.06, float(getattr(w, "end", w_start + 0.15)) + time_offset)
                    words_out.append(WordTiming(word=token, start=w_start, end=w_end))
        except Exception as exc:
            print(f"[mass_editor] faster-whisper fallback to proportional alignment: {exc}")

    if words_out:
        return words_out

    # Deterministic proportional character-weighted word alignment fallback
    tokens = [t.strip() for t in re.split(r"\s+", fallback_text.strip()) if t.strip()]
    if not tokens:
        return []
    weights = [max(2.0, float(len(re.sub(r"[^a-zA-Z0-9]", "", t))) + (1.5 if t.endswith((".", "!", "?")) else 0.0)) for t in tokens]
    total_w = sum(weights) or 1.0
    cursor = time_offset
    for token, w in zip(tokens, weights):
        seg_dur = max(0.08, duration * (w / total_w))
        words_out.append(WordTiming(word=token, start=cursor, end=cursor + seg_dur))
        cursor += seg_dur
    return words_out


def _ass_time(seconds: float) -> str:
    sec = max(0.0, seconds)
    hrs = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    rem = sec % 60.0
    whole = int(rem)
    cs = min(99, int(round((rem - whole) * 100)))
    return f"{hrs}:{mins:02d}:{whole:02d}.{cs:02d}"


def _escape_ass(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\n", " ")
        .strip()
    )


def generate_hormozi_ass(
    words: list[WordTiming],
    ass_path: Path,
    width: int = WIDTH_16X9,
    height: int = HEIGHT_16X9,
    is_vertical: bool = False,
) -> Path:
    """Generate Hormozi-style bold pop-up ASS captions with active amber/gold (#FFB000) word highlight."""
    font_size = 76 if is_vertical else 60
    alignment = 5 if is_vertical else 2  # Center-screen for 9:16 Shorts; bottom safe-zone above waveform for 16:9
    margin_v = 40 if is_vertical else 142
    margin_lr = 64 if is_vertical else 110
    max_phrase_words = 3 if is_vertical else 4

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hormozi,Montserrat ExtraBold,{font_size},&H00FFFFFF,&H0000B0FF,&H00090C10,&HAA05070B,-1,0,0,0,100,100,1,0,1,5,3,{alignment},{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    phrases: list[list[WordTiming]] = []
    cur: list[WordTiming] = []
    for wt in words:
        if cur:
            gap = wt.start - cur[-1].end
            prev_ended_clause = cur[-1].word.endswith((".", "!", "?", ",", ";", ":"))
            if len(cur) >= max_phrase_words or gap > 0.45 or (prev_ended_clause and len(cur) >= 2):
                phrases.append(cur)
                cur = []
        cur.append(wt)
    if cur:
        phrases.append(cur)

    events: list[str] = []
    prev_end = 0.0
    for phrase in phrases:
        for idx, active_wt in enumerate(phrase):
            start_s = max(prev_end, active_wt.start)
            if idx + 1 < len(phrase):
                end_s = max(start_s + 0.05, phrase[idx + 1].start)
            else:
                end_s = max(start_s + 0.08, active_wt.end)
            prev_end = end_s

            parts: list[str] = []
            for j, item in enumerate(phrase):
                clean = _escape_ass(item.word.upper())
                if j == idx:
                    # Active word in bright Amber/Gold #FFB000 (&H0000B0FF& in ASS BGR)
                    parts.append(r"{\c&H0000B0FF&\fscx108\fscy108}" + clean + r"{\c&H00FFFFFF&\fscx100\fscy100}")
                else:
                    parts.append(r"{\c&H00FFFFFF&}" + clean)

            pop_anim = r"{\fscx116\fscy116\t(0,85,\fscx100\fscy100)}" if idx == 0 else ""
            events.append(
                f"Dialogue: 0,{_ass_time(start_s)},{_ass_time(end_s)},Hormozi,,0,0,0,,{pop_anim}{' '.join(parts)}"
            )

    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return ass_path


def _generate_contextual_sfx_stem(
    out_wav: Path,
    total_duration: float,
    hook_duration: float,
    scene_cut_times: list[float],
) -> Path:
    """Create 48kHz stereo SFX stem with bass drop after 5s hook + scene transition whooshes."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    dur = max(4.0, float(total_duration))
    total_samples = int(round(dur * SAMPLE_RATE))
    buf_l = [0.0] * total_samples
    buf_r = [0.0] * total_samples

    # 1. Opening subtle sub-hit at 0:00
    _add_low_boom(buf_l, buf_r, start_sec=0.02, dur_sec=0.65, amp=0.28, sample_rate=SAMPLE_RATE)

    # 2. Deep cinematic bass drop right at the 5s viral hook glitch transition
    hook_drop_t = max(0.5, hook_duration - 0.16)
    _add_whoosh(buf_l, buf_r, start_sec=max(0.0, hook_drop_t - 0.15), dur_sec=0.35, amp=0.26, sample_rate=SAMPLE_RATE, seed=3)
    _add_low_boom(buf_l, buf_r, start_sec=hook_drop_t, dur_sec=0.95, amp=0.42, sample_rate=SAMPLE_RATE)

    # 3. Whoosh + subtle low punch at every major scene transition
    for idx, t_cut in enumerate(scene_cut_times):
        if t_cut <= hook_duration + 0.3:
            continue
        _add_whoosh(
            buf_l,
            buf_r,
            start_sec=max(0.0, t_cut - 0.22),
            dur_sec=0.48,
            amp=0.28,
            sample_rate=SAMPLE_RATE,
            seed=20 + idx,
        )
        if idx % 2 == 0:
            _add_low_boom(buf_l, buf_r, start_sec=max(0.0, t_cut - 0.05), dur_sec=0.60, amp=0.22, sample_rate=SAMPLE_RATE)

    max_amp = max(max((abs(x) for x in buf_l), default=0.0), max((abs(x) for x in buf_r), default=0.0))
    gain = (0.3548 / max_amp) if max_amp > 1e-5 else 1.0
    raw_frames = bytearray(total_samples * 4)
    for i in range(total_samples):
        struct.pack_into("<hh", raw_frames, i * 4, _clamp_s16(buf_l[i] * gain), _clamp_s16(buf_r[i] * gain))

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(raw_frames)
    return out_wav


def _combine_hook_and_main_voice(
    hook_mp3: Path,
    main_mp3: Path,
    out_voice_wav: Path,
    gap_seconds: float = 0.35,
) -> tuple[Path, float, float]:
    """Combine hook + pause + main narration into 48kHz mono WAV (using pydub if present, else FFmpeg)."""
    out_voice_wav.parent.mkdir(parents=True, exist_ok=True)
    hook_dur = max(0.5, probe_media_duration(hook_mp3))

    # Fit hook cleanly inside ~5.0s if slightly longer via subtle atempo
    fitted_hook = out_voice_wav.parent / "hook_fitted.wav"
    if hook_dur > 5.0:
        tempo = min(1.35, hook_dur / 4.85)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(hook_mp3),
                "-af",
                f"atempo={tempo:.3f}",
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(fitted_hook),
            ],
            check=True,
            capture_output=True,
        )
        hook_dur = max(0.5, probe_media_duration(fitted_hook))
    else:
        ensure_stem_48k(hook_mp3, fitted_hook, channels=1, fallback_duration=hook_dur)

    main_wav = out_voice_wav.parent / "main_48k.wav"
    ensure_stem_48k(main_mp3, main_wav, channels=1)

    if HAS_PYDUB and AudioSegment is not None:
        seg_hook = AudioSegment.from_wav(str(fitted_hook))
        seg_gap = AudioSegment.silent(duration=int(round(gap_seconds * 1000)), frame_rate=SAMPLE_RATE)
        seg_main = AudioSegment.from_wav(str(main_wav))
        combined = (seg_hook + seg_gap + seg_main).set_channels(1).set_frame_rate(SAMPLE_RATE)
        combined.export(str(out_voice_wav), format="wav")
    else:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(fitted_hook),
                "-f",
                "lavfi",
                "-t",
                f"{gap_seconds:.3f}",
                "-i",
                f"anullsrc=r={SAMPLE_RATE}:cl=mono",
                "-i",
                str(main_wav),
                "-filter_complex",
                "[0:a][1:a][2:a]concat=n=3:v=0:a=1[vo]",
                "-map",
                "[vo]",
                "-c:a",
                "pcm_s16le",
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "1",
                str(out_voice_wav),
            ],
            check=True,
            capture_output=True,
        )

    total_vo_dur = probe_media_duration(out_voice_wav)
    return out_voice_wav, round(hook_dur + gap_seconds, 3), round(total_vo_dur, 3)


def master_podcast_audio(
    voiceover_wav: Path,
    total_duration: float,
    hook_duration: float,
    scene_cut_times: list[float],
    audio_work_dir: Path,
    output_master_wav: Path,
) -> dict[str, Any]:
    """Master 3-stem audio: voiceover + contextual SFX + auto-ducked dark ambient BGM at -14 LUFS."""
    audio_work_dir.mkdir(parents=True, exist_ok=True)
    output_master_wav.parent.mkdir(parents=True, exist_ok=True)

    vo_48k = audio_work_dir / "voiceover_48k.wav"
    sfx_48k = audio_work_dir / "sfx_track_48k.wav"
    bgm_48k = audio_work_dir / "bgm_loop_48k.wav"

    ensure_stem_48k(voiceover_wav, vo_48k, channels=1, fallback_duration=total_duration)
    _generate_contextual_sfx_stem(sfx_48k, total_duration, hook_duration, scene_cut_times)
    generate_ambient_bgm_wav(bgm_48k, duration=max(16.0, total_duration), sample_rate=SAMPLE_RATE)

    vo_loudnorm_params = measure_loudnorm_pass1(vo_48k)
    sfx_peak = measure_peak_dbfs(sfx_48k)
    sfx_gain_db = max(-30.0, min(24.0, -9.0 - sfx_peak)) if sfx_peak > -75.0 and sfx_peak != 0.0 else 0.0

    filter_complex = build_audio_master_filter(
        total_duration=total_duration,
        vo_loudnorm_params=vo_loudnorm_params,
        sfx_gain_db=sfx_gain_db,
        sfx_duration=total_duration,
    )

    pre_norm_wav = audio_work_dir / "pre_norm_master.wav"
    subprocess.run(
        [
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
            f"{total_duration:.3f}",
            "-c:a",
            "pcm_s16le",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "2",
            str(pre_norm_wav),
        ],
        check=True,
        capture_output=True,
    )

    # Final bus -14 LUFS loudness normalization for exact YouTube spec
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(pre_norm_wav),
            "-af",
            "loudnorm=I=-14:TP=-1.5:LRA=11,alimiter=limit=0.871:attack=5:release=50:asc=1:level=disabled",
            "-c:a",
            "pcm_s16le",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "2",
            str(output_master_wav),
        ],
        check=True,
        capture_output=True,
    )

    return {
        "master_wav": str(output_master_wav),
        "target_lufs": -14.0,
        "hook_duration": hook_duration,
        "sfx_transitions": len(scene_cut_times),
    }


def render_final_with_waveform_and_captions(
    silent_video: Path,
    voice_for_waveform: Path,
    master_audio: Path,
    ass_path: Path,
    output_mp4: Path,
    width: int = WIDTH_16X9,
    height: int = HEIGHT_16X9,
    waveform_height: int = 104,
) -> Path:
    """Overlay dynamic golden/white audio waveform reacting to voiceover + burn Hormozi ASS captions."""
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    ass_escaped = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")

    wave_y = height - waveform_height - (52 if height > width else 14)
    # Semi-transparent dark bottom strip + golden/white voice-reactive showwaves + ASS captions above
    filter_complex = (
        f"[1:a]aformat=channel_layouts=stereo,"
        f"showwaves=s={width}x{waveform_height}:mode=cline:rate={TARGET_FPS}:"
        f"colors=0xFFB000@0.80|0xFFFFFF@0.50:scale=sqrt,format=rgba,"
        f"colorchannelmixer=aa=0.82[wave];"
        f"[0:v]drawbox=x=0:y={wave_y - 6}:w={width}:h={waveform_height + 16}:color=0x05080F@0.38:t=fill[bg];"
        f"[bg][wave]overlay=0:{wave_y}:eof_action=pass,"
        f"ass='{ass_escaped}',"
        f"scale={width}:{height},setsar=1,format=yuv420p[vout]"
    )

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(silent_video),
            "-i",
            str(voice_for_waveform),
            "-i",
            str(master_audio),
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "2:a:0",
            "-r",
            str(TARGET_FPS),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "2",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output_mp4),
        ],
        check=True,
        capture_output=True,
    )
    return output_mp4


def format_youtube_timestamp(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    hrs = sec // 3600
    mins = (sec % 3600) // 60
    rem = sec % 60
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{rem:02d}"
    return f"{mins:02d}:{rem:02d}"


def inject_youtube_chapters(
    metadata_path: Path,
    chapters: list[dict[str, Any]],
) -> dict[str, Any]:
    """Calculate and inject exact 00:00 YouTube chapter timestamps into output/metadata.json."""
    if metadata_path.is_file():
        meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    else:
        meta = {"title": "Dark Psychology Podcast", "description": "", "tags": []}

    chapter_lines = ["Chapters:"]
    formatted_chapters: list[dict[str, Any]] = []
    for ch in chapters:
        ts = format_youtube_timestamp(float(ch["start_sec"]))
        title = str(ch["title"]).strip()
        chapter_lines.append(f"{ts} - {title}")
        formatted_chapters.append({"timestamp": ts, "start_sec": round(float(ch["start_sec"]), 2), "title": title})

    chapter_block = "\n".join(chapter_lines)
    raw_desc = str(meta.get("description", "")).strip()
    # Remove any previous Chapters block to stay idempotent
    clean_desc = re.sub(r"\n*Chapters:\n(?:\d{1,2}:\d{2}(?::\d{2})? - .+\n?)+", "", raw_desc).strip()
    new_desc = f"{clean_desc}\n\n{chapter_block}".strip() if clean_desc else chapter_block

    meta["description"] = new_desc[:5000]
    meta["chapters"] = formatted_chapters
    metadata_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def select_best_short_window(
    words: list[WordTiming],
    total_duration: float,
    hook_duration: float,
    min_len: float = 30.0,
    max_len: float = 48.0,
) -> tuple[float, float]:
    """Pick the highest-retention 30-50s slice from the episode (or full video if shorter)."""
    if total_duration <= max_len:
        return 0.0, max(1.0, total_duration)

    target_len = min(max_len, max(min_len, min(42.0, total_duration * 0.65)))
    start_floor = min(hook_duration, max(0.0, total_duration - target_len))
    best_start = start_floor
    best_score = -1.0

    # Slide by 2s increments to maximize high-impact keyword + spoken word density
    impact = {"secret", "never", "mind", "control", "brain", "trick", "dark", "manipulat", "hidden", "truth"}
    cursor = start_floor
    while cursor + target_len <= total_duration + 0.25:
        win_end = min(total_duration, cursor + target_len)
        win_words = [w for w in words if w.start >= cursor and w.end <= win_end]
        kw_score = sum(2.0 for w in win_words if any(k in w.word.lower() for k in impact))
        score = len(win_words) + kw_score
        if score > best_score:
            best_score = score
            best_start = cursor
        cursor += 2.0

    return round(best_start, 3), round(min(total_duration, best_start + target_len), 3)


def render_vertical_short(
    source_silent_video: Path,
    source_voice_wav: Path,
    source_master_wav: Path,
    all_words: list[WordTiming],
    total_duration: float,
    hook_duration: float,
    work_dir: Path,
    output_short_mp4: Path,
) -> dict[str, Any]:
    """Extract 30-50s high-retention slice, center-crop 1080x1920, add waveform + center pop-up captions."""
    work_dir.mkdir(parents=True, exist_ok=True)
    output_short_mp4.parent.mkdir(parents=True, exist_ok=True)
    win_start, win_end = select_best_short_window(all_words, total_duration, hook_duration)
    win_dur = max(1.0, win_end - win_start)

    short_silent = work_dir / "short_silent_9x16.mp4"
    short_voice = work_dir / "short_voice.wav"
    short_master = work_dir / "short_master.wav"
    short_ass = output_short_mp4.parent / "short_captions.ass"

    # Center-crop 16:9 -> 1080x1920 vertical
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-ss",
            f"{win_start:.3f}",
            "-t",
            f"{win_dur:.3f}",
            "-i",
            str(source_silent_video),
            "-vf",
            f"scale={WIDTH_9X16}:{HEIGHT_9X16}:force_original_aspect_ratio=increase:flags=lanczos,crop={WIDTH_9X16}:{HEIGHT_9X16},setsar=1,format=yuv420p",
            "-an",
            "-r",
            str(TARGET_FPS),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            str(short_silent),
        ],
        check=True,
        capture_output=True,
    )

    for src_a, dst_a in ((source_voice_wav, short_voice), (source_master_wav, short_master)):
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{win_start:.3f}",
                "-t",
                f"{win_dur:.3f}",
                "-i",
                str(src_a),
                "-af",
                "afade=t=in:st=0:d=0.05,loudnorm=I=-14:TP=-1.5:LRA=11",
                "-c:a",
                "pcm_s16le",
                "-ar",
                str(SAMPLE_RATE),
                str(dst_a),
            ],
            check=True,
            capture_output=True,
        )

    short_words = [
        WordTiming(
            word=w.word,
            start=max(0.0, w.start - win_start),
            end=min(win_dur, w.end - win_start),
        )
        for w in all_words
        if w.end > win_start and w.start < win_end
    ]
    generate_hormozi_ass(
        words=short_words,
        ass_path=short_ass,
        width=WIDTH_9X16,
        height=HEIGHT_9X16,
        is_vertical=True,
    )

    render_final_with_waveform_and_captions(
        silent_video=short_silent,
        voice_for_waveform=short_voice,
        master_audio=short_master,
        ass_path=short_ass,
        output_mp4=output_short_mp4,
        width=WIDTH_9X16,
        height=HEIGHT_9X16,
        waveform_height=84,
    )

    return {
        "output_short": str(output_short_mp4),
        "subtitle_file": str(short_ass),
        "window_start_sec": win_start,
        "window_end_sec": win_end,
        "duration_sec": round(probe_media_duration(output_short_mp4), 3),
    }


def run_mass_editing_pipeline(
    script_path: Path = Path("output/script.json"),
    metadata_path: Path = Path("output/metadata.json"),
    run_dir_file: Path = Path("output/current_run_dir.txt"),
    output_video: Path = Path("output/final_podcast_episode.mp4"),
    output_short: Path = Path("output/final_short.mp4"),
) -> dict[str, Any]:
    """Full Mass Editing execution for Dark Psychology Podcast Automation."""
    import asyncio
    import edge_tts

    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise RuntimeError("ffmpeg and ffprobe are required for Stage 4 mass editing.")

    script_data = json.loads(script_path.read_text(encoding="utf-8"))
    output_dir = output_video.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir / ".mass_edit_work"
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    # Locate raw Google Flow scene clips
    clips: list[Path] = []
    if run_dir_file.is_file():
        raw_dir = Path(run_dir_file.read_text(encoding="utf-8").strip())
        if raw_dir.is_dir():
            clips = sorted(raw_dir.glob("scene_*.mp4"))
    if not clips:
        raw_root = Path("raw_flow_videos")
        if raw_root.is_dir():
            latest_dirs = sorted([d for d in raw_root.iterdir() if d.is_dir()])
            if latest_dirs:
                clips = sorted(latest_dirs[-1].glob("scene_*.mp4"))
    if not clips:
        fallback = work_dir / "fallback_scene_01.mp4"
        _create_fallback_clip(fallback, script_data.get("title", "Dark Psychology"), duration=6.0)
        clips = [fallback]

    hook_text = extract_viral_hook(script_data)
    narration_text = str(script_data.get("narration", "")).strip() or hook_text

    hook_mp3 = output_dir / "hook_voiceover.mp3"
    main_mp3 = output_dir / "voiceover.mp3"

    async def _synth_all() -> None:
        await edge_tts.Communicate(hook_text, voice="en-US-AndrewNeural", rate="+6%").save(str(hook_mp3))
        await edge_tts.Communicate(narration_text, voice="en-US-AndrewNeural", rate="+0%").save(str(main_mp3))

    asyncio.run(_synth_all())

    combined_voice_wav = work_dir / "combined_voice.wav"
    _, hook_total_dur, total_dur = _combine_hook_and_main_voice(hook_mp3, main_mp3, combined_voice_wav)
    main_dur = max(1.0, total_dur - hook_total_dur)

    # 1. Word-level transcription via faster-whisper
    hook_words = transcribe_word_timestamps(work_dir / "hook_fitted.wav", hook_text, time_offset=0.0)
    main_words = transcribe_word_timestamps(work_dir / "main_48k.wav", narration_text, time_offset=hook_total_dur)
    all_words = hook_words + main_words

    long_ass = output_dir / "captions.ass"
    generate_hormozi_ass(all_words, long_ass, width=WIDTH_16X9, height=HEIGHT_16X9, is_vertical=False)

    # 2. Build 5-second viral hook + Ken Burns / graded scene clips
    hook_clip = work_dir / "00_viral_hook.mp4"
    build_viral_hook_visual(clips, hook_total_dur, hook_clip, work_dir / "hook_cuts")

    scenes_meta = script_data.get("scenes") or []
    num_scenes = max(len(clips), len(scenes_meta), 1)
    fade_d = 0.40
    # Compensate xfade overlap across num_scenes transitions so total video >= total audio
    compensated_scene_dur = (main_dur + fade_d * num_scenes) / num_scenes

    scene_clips_graded: list[Path] = [hook_clip]
    chapters: list[dict[str, Any]] = [{"start_sec": 0.0, "title": "Viral Hook"}]
    scene_cut_times: list[float] = []
    cursor_t = hook_total_dur

    for idx in range(num_scenes):
        src = clips[idx % len(clips)]
        graded_clip = work_dir / f"scene_graded_{idx + 1:02d}.mp4"
        _prepare_looped_motion_clip(src, graded_clip, compensated_scene_dur, preset_idx=idx, fast_hook=False)
        scene_clips_graded.append(graded_clip)

        sc_title = (
            str(scenes_meta[idx].get("scene_title") or f"Part {idx + 1}")
            if idx < len(scenes_meta)
            else f"Part {idx + 1}"
        )
        chapters.append({"start_sec": cursor_t, "title": sc_title})
        scene_cut_times.append(cursor_t)
        cursor_t += max(0.5, compensated_scene_dur - fade_d)

    stitched_silent = work_dir / "stitched_cinematic_silent.mp4"
    stitch_with_dip_transitions(scene_clips_graded, stitched_silent, fade_duration=fade_d)

    # 3. Pro audio mastering: SFX + auto-ducked BGM + -14 LUFS
    master_wav = work_dir / "master_episode_audio.wav"
    audio_report = master_podcast_audio(
        voiceover_wav=combined_voice_wav,
        total_duration=total_dur,
        hook_duration=hook_total_dur,
        scene_cut_times=scene_cut_times,
        audio_work_dir=work_dir / "audio",
        output_master_wav=master_wav,
    )

    # 4. Overlay golden/white voice-reactive waveform + burn Hormozi ASS captions -> final_podcast_episode.mp4
    render_final_with_waveform_and_captions(
        silent_video=stitched_silent,
        voice_for_waveform=combined_voice_wav,
        master_audio=master_wav,
        ass_path=long_ass,
        output_mp4=output_video,
        width=WIDTH_16X9,
        height=HEIGHT_16X9,
        waveform_height=104,
    )

    # Keep alias for legacy consumers if anything checks final_edited_video.mp4
    legacy_out = output_dir / "final_edited_video.mp4"
    if output_video.resolve() != legacy_out.resolve():
        shutil.copy2(output_video, legacy_out)

    # 5. Inject auto chapter timestamps into output/metadata.json
    inject_youtube_chapters(metadata_path, chapters)

    # 6. Render 9:16 vertical Short spin-off -> output/final_short.mp4
    short_info = render_vertical_short(
        source_silent_video=stitched_silent,
        source_voice_wav=combined_voice_wav,
        source_master_wav=master_wav,
        all_words=all_words,
        total_duration=total_dur,
        hook_duration=hook_total_dur,
        work_dir=work_dir / "short",
        output_short_mp4=output_short,
    )

    shutil.rmtree(work_dir, ignore_errors=True)
    result = {
        "output_video": str(output_video),
        "output_short": str(output_short),
        "duration_sec": round(probe_media_duration(output_video), 3),
        "short_info": short_info,
        "chapters_count": len(chapters),
        "audio_report": audio_report,
        "whisper_word_count": len(all_words),
    }
    print(f"[Stage 4] Mass Editing complete: {output_video} & {output_short} ({len(chapters)} chapters).")
    return result
