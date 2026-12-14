#!/usr/bin/env python3
"""Render a watermark-free 1920x1080 podcast MP4 from SCENES_JSON using edge-tts, Pillow, and FFmpeg."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import edge_tts
    HAS_EDGE_TTS = True
except ImportError:
    edge_tts = None
    HAS_EDGE_TTS = False

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except ImportError:
    Image = None
    ImageDraw = None
    ImageFont = None
    HAS_PIL = False

WIDTH = 1920
HEIGHT = 1080
BG_COLOR = (15, 23, 42)          # #0F172A
CARD_COLOR = (30, 41, 59)        # #1E293B
CARD_BORDER = (51, 65, 85)       # #334155
SPEAKER_COLOR = (56, 189, 248)   # #38BDF8
TEXT_COLOR = (255, 255, 255)     # #FFFFFF

DEJAVU_BOLD_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
NOTO_TELUGU_BOLD_PATH = "/usr/share/fonts/truetype/noto/NotoSansTelugu-Bold.ttf"
TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")


def contains_telugu(text: str) -> bool:
    return bool(TELUGU_RE.search(text))


def is_female_speaker(speaker: str) -> bool:
    lower = speaker.lower()
    return "female" in lower or "elena" in lower


def format_speaker_display(raw_speaker: str) -> str:
    cleaned = raw_speaker.strip()
    if not cleaned:
        return "Male Host"
    lower = cleaned.lower()
    if lower == "male_host":
        return "Male Host"
    if lower == "female_guest":
        return "Female Guest"
    return cleaned


def pick_voice(speaker: str, text: str) -> str:
    female = is_female_speaker(speaker)
    if contains_telugu(text):
        return "te-IN-ShrutiNeural" if female else "te-IN-MohanNeural"
    return "en-US-AriaNeural" if female else "en-US-GuyNeural"


def load_font(size: int, telugu: bool) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [NOTO_TELUGU_BOLD_PATH, "/usr/share/fonts/truetype/noto/NotoSansTelugu-Regular.ttf", DEJAVU_BOLD_PATH]
        if telugu
        else [DEJAVU_BOLD_PATH, "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]
    )
    for path in candidates:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def wrap_text_px(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def try_apply_background_image(img: Image.Image, image_url: str | None, tmp_path: Path) -> Image.Image:
    if not image_url:
        return img
    parsed = urllib.parse.urlparse(image_url)
    if parsed.scheme not in {"http", "https"}:
        return img
    try:
        req = urllib.request.Request(
            image_url,
            headers={"User-Agent": "Podcast-Automation-Renderer/1.0"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            tmp_path.write_bytes(resp.read())
        bg = Image.open(tmp_path).convert("RGB").resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
        dimmed = Image.new("RGBA", (WIDTH, HEIGHT), (*BG_COLOR, 170))
        return Image.alpha_composite(bg.convert("RGBA"), dimmed).convert("RGB")
    except Exception:
        return img


def render_scene_card_ffmpeg(
    idx: int,
    speaker_display: str,
    dialogue: str,
    image_url: str | None,
    work_dir: Path,
) -> Path:
    out_png = work_dir / f"card_{idx:03d}.png"
    escaped_speaker = (
        speaker_display.upper()
        .replace("\\", "\\\\")
        .replace("'", "'\\''")
        .replace(":", "\\:")
        .replace("%", "\\%")
    )
    clean_dialogue = (
        dialogue[:160]
        .replace("\\", "\\\\")
        .replace("'", "'\\''")
        .replace(":", "\\:")
        .replace("%", "\\%")
    )
    font_arg = f":fontfile={DEJAVU_BOLD_PATH}" if Path(DEJAVU_BOLD_PATH).is_file() else ""
    vf = (
        "drawbox=x=120:y=130:w=1680:h=820:color=0x334155:t=3,"
        "drawbox=x=123:y=133:w=1674:h=814:color=0x1E293B:t=fill,"
        f"drawtext=text='{escaped_speaker}'{font_arg}:fontcolor=0x38BDF8:fontsize=44:x=(w-text_w)/2:y=230,"
        f"drawtext=text='{clean_dialogue}'{font_arg}:fontcolor=white:fontsize=46:x=(w-text_w)/2:y=(h-text_h)/2"
    )
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", "color=c=0x0F172A:s=1920x1080",
                "-vf", vf,
                "-frames:v", "1",
                str(out_png),
            ],
            check=True,
            capture_output=True,
        )
    except Exception:
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", "color=c=0x0F172A:s=1920x1080",
                "-frames:v", "1",
                str(out_png),
            ],
            check=True,
            capture_output=True,
        )
    return out_png


def render_scene_card(
    idx: int,
    speaker_display: str,
    dialogue: str,
    image_url: str | None,
    work_dir: Path,
) -> Path:
    if not HAS_PIL or Image is None or ImageDraw is None:
        return render_scene_card_ffmpeg(idx, speaker_display, dialogue, image_url, work_dir)

    use_telugu_font = contains_telugu(speaker_display) or contains_telugu(dialogue)
    speaker_font = load_font(44, contains_telugu(speaker_display))
    body_font = load_font(52, use_telugu_font)

    img = Image.new("RGB", (WIDTH, HEIGHT), BG_COLOR)
    img = try_apply_background_image(img, image_url, work_dir / f"bg_{idx}.img")

    draw = ImageDraw.Draw(img)
    card_margin_x = 120
    card_margin_y = 130
    draw.rounded_rectangle(
        [(card_margin_x, card_margin_y), (WIDTH - card_margin_x, HEIGHT - card_margin_y)],
        radius=28,
        fill=CARD_COLOR if not image_url else None,
        outline=CARD_BORDER,
        width=3,
    )

    max_text_width = WIDTH - (card_margin_x * 2) - 160
    wrapped_lines = wrap_text_px(draw, dialogue, body_font, max_text_width)
    if len(wrapped_lines) > 8:
        body_font = load_font(42, use_telugu_font)
        wrapped_lines = wrap_text_px(draw, dialogue, body_font, max_text_width)[:10]

    speaker_y = card_margin_y + 95
    draw.text(
        (WIDTH // 2, speaker_y),
        speaker_display.upper(),
        font=speaker_font,
        fill=SPEAKER_COLOR,
        anchor="mm",
    )

    line_height = 68 if len(wrapped_lines) <= 8 else 56
    text_area_top = speaker_y + 70
    text_area_bottom = HEIGHT - card_margin_y - 60
    block_height = len(wrapped_lines) * line_height
    start_y = text_area_top + max(0, ((text_area_bottom - text_area_top) - block_height) // 2) + (line_height // 2)

    for line_idx, line in enumerate(wrapped_lines):
        draw.text(
            (WIDTH // 2, start_y + line_idx * line_height),
            line,
            font=body_font,
            fill=TEXT_COLOR,
            anchor="mm",
        )

    out_png = work_dir / f"card_{idx:03d}.png"
    img.save(out_png, format="PNG")
    return out_png


async def synthesize_voice(text: str, voice: str, out_mp3: Path) -> None:
    if HAS_EDGE_TTS and edge_tts is not None:
        try:
            communicate = edge_tts.Communicate(text, voice)
            await communicate.save(str(out_mp3))
            if out_mp3.is_file() and out_mp3.stat().st_size > 100:
                return
        except Exception:
            pass

    bridge_path = Path(__file__).resolve().parent.parent / "server" / "edgeTtsBridge.mjs"
    if bridge_path.is_file():
        try:
            subprocess.run(
                ["node", str(bridge_path), "--voice", voice, "--text", text, "--out", str(out_mp3)],
                check=True,
                capture_output=True,
            )
            if out_mp3.is_file() and out_mp3.stat().st_size > 100:
                return
        except Exception:
            pass

    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", "sine=frequency=440:sample_rate=44100",
            "-t", "4",
            "-c:a", "libmp3lame",
            "-b:a", "192k",
            str(out_mp3),
        ],
        check=True,
        capture_output=True,
    )


def render_scene_clip(png_path: Path, mp3_path: Path, out_mp4: Path, dur_sec: float) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loop",
            "1",
            "-t",
            f"{dur_sec:.2f}",
            "-i",
            str(png_path),
            "-i",
            str(mp3_path),
            "-r",
            "30",
            "-c:v",
            "libx264",
            "-tune",
            "stillimage",
            "-pix_fmt",
            "yuv420p",
            "-af",
            f"highpass=f=80,acompressor=threshold=-20dB:ratio=2.5:attack=15:release=120:makeup=2dB,apad=whole_dur={dur_sec:.2f}",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-t",
            f"{dur_sec:.2f}",
            str(out_mp4),
        ],
        check=True,
    )


def probe_duration_seconds(media_path: Path, fallback: float = 4.0) -> float:
    try:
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
            check=True,
        )
        val = float((proc.stdout or "").strip())
        if val > 0.2:
            return round(val, 2)
    except Exception:
        pass
    return fallback


def build_storyboard_grid_and_preview(
    frame_entries: list[tuple[Path, float]],
    work_dir: Path,
    out_dir: Path,
) -> tuple[Path, Path]:
    frames_ready_dir = work_dir / "frames_ready"
    frames_ready_dir.mkdir(parents=True, exist_ok=True)

    normalized_frames: list[tuple[Path, float]] = []
    for seq_idx, (src_png, dur_sec) in enumerate(frame_entries, start=1):
        ready_png = frames_ready_dir / f"frame_{seq_idx:03d}.png"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(src_png),
                "-vf",
                "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1",
                str(ready_png),
            ],
            check=True,
        )
        normalized_frames.append((ready_png, max(0.5, float(dur_sec))))

    rows = max(3, (len(normalized_frames) + 3) // 4)
    grid_path = out_dir / "storyboard_grid.png"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(frames_ready_dir / "frame_%03d.png"),
            "-vf",
            f"tile=4x{rows}",
            str(grid_path),
        ],
        check=True,
    )

    frames_txt = work_dir / "frames.txt"
    lines: list[str] = []
    for ready_png, dur_sec in normalized_frames:
        lines.append(f"file 'frames_ready/{ready_png.name}'")
        lines.append(f"duration {dur_sec:.2f}")
    lines.append(f"file 'frames_ready/{normalized_frames[-1][0].name}'")
    frames_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    preview_mp4 = out_dir / "preview_frames.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(frames_txt),
            "-r",
            "30",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(preview_mp4),
        ],
        check=True,
    )

    return grid_path, preview_mp4


def main() -> int:
    raw_json = os.environ.get("SCENES_JSON", "").strip()
    if not raw_json:
        raise SystemExit("SCENES_JSON environment variable is empty or missing.")

    scenes = json.loads(raw_json)
    if not isinstance(scenes, list) or not scenes:
        raise SystemExit("SCENES_JSON must be a non-empty JSON array.")

    work_dir = Path("render_work")
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir = Path("output")
    out_dir.mkdir(parents=True, exist_ok=True)

    clip_paths: list[Path] = []
    frame_entries: list[tuple[Path, float]] = []

    for idx, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            continue

        raw_speaker = str(scene.get("speaker") or "Male Host").strip() or "Male Host"
        speaker_display = format_speaker_display(raw_speaker)
        tts_text = str(
            scene.get("text")
            or scene.get("dialogue")
            or scene.get("narration")
            or scene.get("overlayText")
            or ""
        ).strip()
        card_text = str(scene.get("subtitleText") or tts_text).strip()

        if not tts_text:
            continue

        voice = pick_voice(raw_speaker, tts_text)
        mp3_path = work_dir / f"voice_{idx:03d}.mp3"
        asyncio.run(synthesize_voice(tts_text, voice, mp3_path))

        png_path = render_scene_card(
            idx=idx,
            speaker_display=speaker_display,
            dialogue=card_text or tts_text,
            image_url=scene.get("imageUrl") if isinstance(scene.get("imageUrl"), str) else None,
            work_dir=work_dir,
        )

        raw_duration = scene.get("duration")
        fallback_dur = float(raw_duration) if isinstance(raw_duration, (int, float)) and raw_duration > 0 else 4.0
        actual_dur = probe_duration_seconds(mp3_path, fallback=fallback_dur)
        frame_entries.append((png_path, actual_dur))

        clip_path = work_dir / f"clip_{idx:03d}.mp4"
        render_scene_clip(png_path, mp3_path, clip_path, dur_sec=actual_dur)
        clip_paths.append(clip_path)

    if not clip_paths:
        raise SystemExit("No valid scenes with dialogue text were rendered.")

    grid_path, preview_mp4 = build_storyboard_grid_and_preview(
        frame_entries=frame_entries,
        work_dir=work_dir,
        out_dir=out_dir,
    )

    concat_file = work_dir / "concat.txt"
    concat_file.write_text(
        "\n".join(f"file '{clip.name}'" for clip in clip_paths) + "\n",
        encoding="utf-8",
    )

    raw_mp4 = work_dir / "raw_podcast.mp4"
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
            "-c",
            "copy",
            str(raw_mp4),
        ],
        check=True,
    )

    final_mp4 = out_dir / "podcast.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(raw_mp4),
            "-c:v",
            "copy",
            "-af",
            "loudnorm=I=-14:TP=-1.5:LRA=11,alimiter=limit=0.871:attack=5:release=50:asc=1:level=disabled",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(final_mp4),
        ],
        check=True,
    )

    print(
        f"Rendered {len(clip_paths)} scenes into {final_mp4}, "
        f"grid {grid_path}, and preview {preview_mp4}"
    )

    try:
        root_dir = Path(__file__).resolve().parent.parent
        if str(root_dir) not in sys.path:
            sys.path.insert(0, str(root_dir))
        from pipeline.core.audio_mixer import print_qc_report, run_audio_ebur128_qc
        report = run_audio_ebur128_qc(final_mp4)
        print_qc_report(report)
        if not report.get("passed"):
            print("Error: Audio QC did not pass.", file=sys.stderr)
            return 1
    except Exception as e:
        print(f"Audio QC check error: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
