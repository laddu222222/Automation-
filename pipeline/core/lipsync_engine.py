from __future__ import annotations

import base64
import json
import math
import os
import shutil
import struct
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEJAVU_BOLD_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
MONTSERRAT_BOLD_PATH = "/usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.ttf"


def _pick_font_path() -> str | None:
    for candidate in (
        MONTSERRAT_BOLD_PATH,
        DEJAVU_BOLD_PATH,
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def _escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
        .replace("\n", " ")
        .strip()
    )


def resolve_lipsync_backend(preferred_provider: str = "auto") -> str:
    """Resolve active lip-sync & animation mode.

    Priority:
    1. Custom HTTP / Wav2Lip worker (`LIPSYNC_API_ENDPOINT`)
    2. Sync Labs API (`LIPSYNC_API_KEY` + `LIPSYNC_PUBLIC_*_URL`)
    3. HuggingFace ZeroGPU (`fffiloni/LivePortrait`, `vinthony/SadTalker`) when `gradio_client` is installed & enabled
    4. Deterministic CPU `ffmpeg_audio_reactive_animation` fallback
    """
    override = os.environ.get("PODCAST_LIPSYNC_PROVIDER", "").strip().lower()
    pref = override or (preferred_provider or "auto").strip().lower()
    if pref in ("none", "off", "disabled"):
        return "ffmpeg_audio_reactive_animation"

    api_key = os.environ.get("LIPSYNC_API_KEY", "").strip()
    endpoint = os.environ.get("LIPSYNC_API_ENDPOINT", "").strip()
    hf_enabled = os.environ.get("ENABLE_HF_VIDEO", "").strip() == "1" or bool(os.environ.get("HF_TOKEN", "").strip())

    if endpoint:
        return "custom_http"
    if pref == "synclabs" and api_key:
        return "synclabs"
    if pref in ("hf_zerogpu", "liveportrait_sadtalker", "liveportrait", "sadtalker", "auto") and hf_enabled:
        try:
            from pipeline.core.video_engine import has_gradio_client

            if has_gradio_client():
                return "hf_zerogpu"
        except Exception:
            pass
    if pref == "auto" and api_key:
        return "synclabs"
    return "ffmpeg_audio_reactive_animation"


def try_external_lipsync_api(
    backend: str,
    face_image_or_video: Path,
    audio_path: Path,
    out_mp4: Path,
    timeout_sec: int = 120,
) -> bool:
    """Invoke configured external lip-sync / avatar animation worker (ZeroGPU, Wav2Lip HTTP, or Sync Labs).

    Returns True if a valid MP4 was produced at `out_mp4`, False to allow clean fallback.
    """
    if not audio_path.is_file() or not face_image_or_video.is_file():
        return False

    # 0. HuggingFace ZeroGPU Spaces (fffiloni/LivePortrait -> vinthony/SadTalker)
    if backend == "hf_zerogpu":
        try:
            from pipeline.core.video_engine import apply_lipsync_hf

            is_vid = face_image_or_video.suffix.lower() in (".mp4", ".mov", ".webm")
            res = apply_lipsync_hf(
                character_image=face_image_or_video,
                animated_video=face_image_or_video if is_vid else Path("__none__"),
                audio_file=audio_path,
                out_video=out_mp4,
            )
            return bool(res.get("ok") and out_mp4.is_file() and out_mp4.stat().st_size > 4096)
        except Exception:
            return False

    api_key = os.environ.get("LIPSYNC_API_KEY", "").strip()
    endpoint = os.environ.get("LIPSYNC_API_ENDPOINT", "").strip()

    # 1. Custom HTTP / Self-hosted Wav2Lip / LivePortrait / SadTalker worker
    if backend == "custom_http" and endpoint:
        try:
            payload = {
                "media_filename": face_image_or_video.name,
                "media_base64": base64.b64encode(face_image_or_video.read_bytes()).decode("ascii"),
                "audio_filename": audio_path.name,
                "audio_base64": base64.b64encode(audio_path.read_bytes()).decode("ascii"),
            }
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read()
                if "video/" in ctype or raw[:8].endswith(b"ftyp"):
                    out_mp4.parent.mkdir(parents=True, exist_ok=True)
                    out_mp4.write_bytes(raw)
                    return out_mp4.stat().st_size > 4096
                data = json.loads(raw.decode("utf-8"))
                vid_b64 = data.get("video_base64")
                vid_url = data.get("video_url") or data.get("output_url")
                if vid_b64:
                    out_mp4.parent.mkdir(parents=True, exist_ok=True)
                    out_mp4.write_bytes(base64.b64decode(vid_b64))
                    return out_mp4.stat().st_size > 4096
                if vid_url:
                    with urllib.request.urlopen(str(vid_url), timeout=60) as vresp:
                        out_mp4.parent.mkdir(parents=True, exist_ok=True)
                        out_mp4.write_bytes(vresp.read())
                    return out_mp4.stat().st_size > 4096
        except Exception:
            return False

    # 2. Sync Labs v2 API (only when public media URLs or custom upload hook are provided)
    if backend == "synclabs" and api_key:
        video_url = os.environ.get("LIPSYNC_PUBLIC_VIDEO_URL", "").strip()
        audio_url = os.environ.get("LIPSYNC_PUBLIC_AUDIO_URL", "").strip()
        if not (video_url and audio_url):
            # Local files cannot be fetched directly by Sync Labs cloud without a public URL / endpoint
            return False
        try:
            body = json.dumps(
                {
                    "model": os.environ.get("LIPSYNC_MODEL", "lipsync-2"),
                    "input": [
                        {"type": "video", "url": video_url},
                        {"type": "audio", "url": audio_url},
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                "https://api.sync.so/v2/generate",
                data=body,
                headers={
                    "x-api-key": api_key,
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                job = json.loads(resp.read().decode("utf-8"))
            job_id = job.get("id")
            if not job_id:
                return False

            deadline = time.time() + timeout_sec
            while time.time() < deadline:
                poll_req = urllib.request.Request(
                    f"https://api.sync.so/v2/generate/{job_id}",
                    headers={"x-api-key": api_key},
                    method="GET",
                )
                with urllib.request.urlopen(poll_req, timeout=20) as presp:
                    pdata = json.loads(presp.read().decode("utf-8"))
                status = str(pdata.get("status", "")).upper()
                if status == "COMPLETED" and pdata.get("outputUrl"):
                    with urllib.request.urlopen(str(pdata["outputUrl"]), timeout=60) as dl:
                        out_mp4.parent.mkdir(parents=True, exist_ok=True)
                        out_mp4.write_bytes(dl.read())
                    return out_mp4.stat().st_size > 4096
                if status in ("FAILED", "REJECTED", "CANCELLED"):
                    return False
                time.sleep(2.5)
        except Exception:
            return False

    return False


def compute_audio_speech_segments(
    audio_path: Path | None,
    window_sec: float = 0.06,
    rms_threshold: float = 0.022,
    max_segments: int = 24,
) -> list[tuple[float, float]]:
    """Measure active speech intervals from an audio file using FFmpeg PCM decode.

    Returns merged `(start_sec, end_sec)` intervals so animation filters can
    synchronize speaking highlights and lip-activity bars to real vocal syllables.
    """
    if audio_path is None or not audio_path.is_file() or shutil.which("ffmpeg") is None:
        return []

    sample_rate = 8000
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(audio_path),
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    raw = proc.stdout
    if proc.returncode != 0 or len(raw) < 320:
        return []

    win_samples = max(80, int(round(sample_rate * window_sec)))
    win_bytes = win_samples * 2
    active: list[tuple[float, float]] = []

    num_windows = len(raw) // win_bytes
    for w_idx in range(num_windows):
        chunk = raw[w_idx * win_bytes : (w_idx + 1) * win_bytes]
        sq_sum = 0.0
        for (sample,) in struct.iter_unpack("<h", chunk):
            norm = sample / 32768.0
            sq_sum += norm * norm
        rms = math.sqrt(sq_sum / win_samples)
        if rms >= rms_threshold:
            t0 = w_idx * window_sec
            t1 = (w_idx + 1) * window_sec
            if active and (t0 - active[-1][1]) <= 0.10:
                active[-1] = (active[-1][0], t1)
            else:
                active.append((t0, t1))

    if len(active) > max_segments:
        # Merge closest gaps if there are too many tiny expressions for FFmpeg filter string
        while len(active) > max_segments:
            min_gap_idx = min(
                range(len(active) - 1),
                key=lambda idx: active[idx + 1][0] - active[idx][1],
            )
            merged = (active[min_gap_idx][0], active[min_gap_idx + 1][1])
            active[min_gap_idx : min_gap_idx + 2] = [merged]

    return [(round(s, 3), round(e, 3)) for s, e in active]


def resolve_studio_frame_for_scene(
    frame_path: Path,
    speaker: str,
    scene_index: int,
    assets_dir: Path,
    out_plate: Path,
) -> Path:
    """Return `frame_path` if it is a real custom plate (>=12 KB); otherwise crop a studio plate.

    Alternates between wide studio two-shot, left-side Male Host close-up, and right-side
    Female Guest close-up from `assets/characters/studio.jpg` so empty placeholder PNGs
    never render as solid dark boxes.
    """
    if frame_path.is_file() and frame_path.stat().st_size >= 12288:
        return frame_path

    studio_jpg = assets_dir / "studio.jpg"
    male_jpg = assets_dir / "male_host.jpg"
    female_jpg = assets_dir / "female_guest.jpg"

    is_male = "male" in speaker.lower() or "liam" in speaker.lower() or "host" in speaker.lower()

    if studio_jpg.is_file():
        # Every 3rd scene or hook/outro: wide two-shot; otherwise active speaker medium/close-up
        if scene_index in (1, 5, 10):
            vf = "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080"
        elif is_male:
            vf = "crop=920:518:20:65,scale=1920:1080:flags=lanczos"
        else:
            vf = "crop=920:518:404:65,scale=1920:1080:flags=lanczos"

        out_plate.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(studio_jpg),
                "-vf",
                vf,
                str(out_plate),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and out_plate.is_file():
            return out_plate

    fallback_portrait = male_jpg if is_male else female_jpg
    if fallback_portrait.is_file():
        out_plate.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(fallback_portrait),
                "-vf",
                "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080",
                str(out_plate),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and out_plate.is_file():
            return out_plate

    return frame_path


def _motion_zoompan_for_scene(scene_index: int, frames: int, width: int, height: int, fps: int) -> str:
    denom = max(1, frames - 1)
    preset = scene_index % 4
    if preset == 1:
        # Smooth push-in
        return (
            f"zoompan=z='min(1.0+0.055*on/{denom},1.055)':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps}"
        )
    if preset == 2:
        # Gentle pull-out
        return (
            f"zoompan=z='max(1.06-0.05*on/{denom},1.0)':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps}"
        )
    if preset == 3:
        # Subtle drift right
        return (
            f"zoompan=z='1.045':d={frames}:"
            f"x='min(iw-iw/zoom,(iw-iw/zoom)*(on/{denom}))':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps}"
        )
    # Subtle breathing hold
    return (
        f"zoompan=z='1.015+0.02*sin(on*0.09)':d={frames}:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps}"
    )


def render_audio_reactive_scene_clip(
    visual_input: Path,
    audio_path: Path | None,
    out_mp4: Path,
    duration_sec: float,
    speaker: str = "male_host",
    scene_index: int = 1,
    caption_text: str = "",
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    badge_png: Path | None = None,
    is_video_input: bool = False,
    fade_out_final: bool = False,
) -> dict[str, Any]:
    """Render a smoothly animated studio scene clip with speech-synced pulse, waveform, and badge.

    Features:
    - Smooth Ken Burns motion (zoompan) across every scene (never a frozen still frame)
    - RMS-computed speech intervals driving an active speaker mouth/voice indicator & warm rim pulse
    - Live FFmpeg `showwaves` equalizer HUD positioned cleanly above the bottom-15% caption safe zone
    - Active speaker badge + optional clean caption text (works even without Pillow)
    """
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.5, float(duration_sec))
    frames = max(fps, int(round(dur * fps)))

    is_vertical = height > width
    is_male = "male" in speaker.lower() or "liam" in speaker.lower() or "host" in speaker.lower()
    wave_color = "0x38BDF8" if is_male else "0x14B8A6"
    badge_accent = "#38BDF8" if is_male else "#14B8A6"
    speaker_label = "HOST  •  SPEAKING" if is_male else "GUEST  •  SPEAKING"

    wave_w = 500 if is_vertical else 580
    wave_h = 54
    box_w = wave_w + 36
    box_h = wave_h + 18

    # Position waveform & badge cleanly above the bottom 15% caption safe zone
    box_y_expr = "ih-460" if is_vertical else "ih-236"
    wave_y_expr = "H-451" if is_vertical else "H-227"

    speech_intervals = compute_audio_speech_segments(audio_path)
    if speech_intervals:
        speaking_expr = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in speech_intervals)
        speaking_enable = f"gt({speaking_expr},0)"
        brightness_expr = f"if({speaking_enable},0.018*abs(sin(t*14)),0)"
    else:
        speaking_enable = "1"
        brightness_expr = "0.012*sin(t*2.4)"

    has_audio = audio_path is not None and audio_path.is_file()
    has_badge = badge_png is not None and badge_png.is_file()
    font_path = _pick_font_path()
    font_opt = f":fontfile={font_path}" if font_path else ""

    if is_video_input:
        scale_crop = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},tpad=stop_mode=clone:stop_duration=10,"
        )
    else:
        zp = _motion_zoompan_for_scene(scene_index, frames, width, height, fps)
        scale_crop = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},{zp},"
        )

    # Speaking activity pulse & translucent HUD strip
    base_chain = (
        f"{scale_crop}"
        f"eq=brightness='{brightness_expr}':eval=frame:contrast=1.04:saturation=1.05,"
        f"drawbox=x=(iw-{box_w})/2:y={box_y_expr}:w={box_w}:h={box_h}:color=#0F172A@0.72:t=fill,"
        # Active speaking indicator dot inside HUD pill (pulses on actual vocal syllables)
        f"drawbox=x=(iw-{box_w})/2+12:y={box_y_expr}+12:w=10:h={box_h - 24}:color={badge_accent}@0.95:t=fill:enable='{speaking_enable}'"
    )

    temp_text_files: list[Path] = []
    if not has_badge:
        badge_txt = out_mp4.with_name(f".{out_mp4.stem}_badge.txt")
        badge_txt.write_text(speaker_label, encoding="utf-8")
        temp_text_files.append(badge_txt)
        base_chain += (
            f",drawbox=x=iw-320:y=36:w=280:h=48:color=#0F172A@0.78:t=fill"
            f",drawbox=x=iw-320:y=36:w=8:h=48:color={badge_accent}@0.98:t=fill"
            f",drawtext=textfile='{badge_txt}':reload=0{font_opt}:fontcolor=white:fontsize=20:x=w-296:y=50"
        )

    if caption_text.strip():
        words = caption_text.strip().split()
        # Split long caption into 2 clean lines inside bottom 15% safe zone
        mid = len(words) // 2 if len(words) > 7 else len(words)
        line1 = " ".join(words[:mid])
        line2 = " ".join(words[mid:]) if mid < len(words) else ""
        cap1_txt = out_mp4.with_name(f".{out_mp4.stem}_cap1.txt")
        cap1_txt.write_text(line1, encoding="utf-8")
        temp_text_files.append(cap1_txt)
        base_chain += (
            f",drawbox=x=140:y=ih-132:w=iw-280:h=98:color=#090D16@0.68:t=fill"
            f",drawtext=textfile='{cap1_txt}':reload=0{font_opt}:fontcolor=white:fontsize=34:x=(w-text_w)/2:y={'h-118' if line2 else 'h-98'}"
        )
        if line2:
            cap2_txt = out_mp4.with_name(f".{out_mp4.stem}_cap2.txt")
            cap2_txt.write_text(line2, encoding="utf-8")
            temp_text_files.append(cap2_txt)
            base_chain += (
                f",drawtext=textfile='{cap2_txt}':reload=0{font_opt}:fontcolor=white:fontsize=34:x=(w-text_w)/2:y=h-76"
            )

    if fade_out_final and dur > 1.6:
        fade_st = max(0.2, dur - 1.5)
        fade_suffix = f",fade=t=out:st={fade_st:.2f}:d=1.5"
    else:
        fade_suffix = ""

    if has_audio:
        base_chain += "[vbg];"
        wave_chain = (
            f"[1:a]aformat=channel_layouts=mono,"
            f"showwaves=s={wave_w}x{wave_h}:mode=cline:rate={fps}:colors={wave_color},"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=rgba,colorkey=0x000000:0.08:0.2[wave];"
        )
        if has_badge:
            overlay_chain = (
                f"[vbg][wave]overlay=(W-w)/2+10:{wave_y_expr}:shortest=1[vwave];"
                f"[vwave][2:v]overlay=W-w-44:40{fade_suffix},"
                "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vout]"
            )
            inputs = [
                *([] if is_video_input else ["-loop", "1"]),
                "-i",
                str(visual_input),
                "-i",
                str(audio_path),
                "-i",
                str(badge_png),
            ]
        else:
            overlay_chain = (
                f"[vbg][wave]overlay=(W-w)/2+10:{wave_y_expr}:shortest=1{fade_suffix},"
                "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vout]"
            )
            inputs = [
                *([] if is_video_input else ["-loop", "1"]),
                "-i",
                str(visual_input),
                "-i",
                str(audio_path),
            ]

        cmd = [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            base_chain + wave_chain + overlay_chain,
            "-map",
            "[vout]",
            "-t",
            f"{dur:.3f}",
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            str(out_mp4),
        ]
    else:
        vf = (
            f"{scale_crop}"
            f"eq=brightness='{brightness_expr}':eval=frame:contrast=1.04:saturation=1.05"
            f"{fade_suffix},scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p"
        )
        # Strip [0:v] prefix for -vf
        if vf.startswith("[0:v]"):
            vf = vf[len("[0:v]") :]
        cmd = [
            "ffmpeg",
            "-y",
            *([] if is_video_input else ["-loop", "1"]),
            "-i",
            str(visual_input),
            "-t",
            f"{dur:.3f}",
            "-r",
            str(fps),
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            str(out_mp4),
        ]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg animated clip failed for {out_mp4.name}: {proc.stderr[-350:]}")
    finally:
        for tf in temp_text_files:
            tf.unlink(missing_ok=True)

    return {
        "out_mp4": str(out_mp4),
        "duration_sec": round(dur, 3),
        "speech_segments_count": len(speech_intervals),
        "mode": "ffmpeg_audio_reactive_animation",
    }
