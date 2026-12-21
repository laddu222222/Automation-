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


def render_scene_clip(
    png_path: Path,
    audio_path: Path,
    out_mp4: Path,
    dur_sec: float,
    speaker: str = "male_host",
    scene_index: int = 1,
    caption_text: str = "",
    is_last: bool = False,
) -> None:
    root_dir = Path(__file__).resolve().parent.parent
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))
    from pipeline.core.lipsync_engine import (
        render_audio_reactive_scene_clip,
        resolve_lipsync_backend,
        try_external_lipsync_api,
    )
    from pipeline.core.video_engine import generate_body_animation_hf, has_gradio_client

    visual_input = png_path
    is_vid_in = False
    use_hf_wan = (
        os.environ.get("ENABLE_HF_VIDEO", "").strip() == "1"
        or bool(os.environ.get("HF_TOKEN", "").strip())
    ) and has_gradio_client()

    wan_tmp = out_mp4.with_name(f"wan_{out_mp4.name}")
    if use_hf_wan:
        wan_res = generate_body_animation_hf(png_path, wan_tmp)
        if wan_res.get("ok") and wan_tmp.is_file():
            visual_input = wan_tmp
            is_vid_in = True

    backend = resolve_lipsync_backend("auto")
    if backend in ("hf_zerogpu", "custom_http", "synclabs"):
        api_out = out_mp4.with_name(f"api_{out_mp4.name}")
        if try_external_lipsync_api(backend, visual_input, audio_path, api_out):
            try:
                render_audio_reactive_scene_clip(
                    visual_input=api_out,
                    audio_path=audio_path,
                    out_mp4=out_mp4,
                    duration_sec=dur_sec,
                    speaker=speaker,
                    scene_index=scene_index,
                    caption_text=caption_text,
                    width=WIDTH,
                    height=HEIGHT,
                    fps=30,
                    is_video_input=True,
                    fade_out_final=is_last,
                )
                api_out.unlink(missing_ok=True)
                wan_tmp.unlink(missing_ok=True)
                return
            except Exception:
                api_out.unlink(missing_ok=True)

    try:
        render_audio_reactive_scene_clip(
            visual_input=visual_input,
            audio_path=audio_path,
            out_mp4=out_mp4,
            duration_sec=dur_sec,
            speaker=speaker,
            scene_index=scene_index,
            caption_text=caption_text,
            width=WIDTH,
            height=HEIGHT,
            fps=30,
            is_video_input=is_vid_in,
            fade_out_final=is_last,
        )
    finally:
        wan_tmp.unlink(missing_ok=True)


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

    root_dir = Path(__file__).resolve().parent.parent
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))
    from pipeline.core.audio_mixer import print_qc_report, render_master_episode_audio, run_audio_ebur128_qc
    from pipeline.core.lipsync_engine import resolve_studio_frame_for_scene

    assets_dir = root_dir / "assets" / "characters"
    work_dir = Path("render_work")
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir = Path("output")
    out_dir.mkdir(parents=True, exist_ok=True)
    audio_work_dir = work_dir / "audio_master"
    audio_work_dir.mkdir(parents=True, exist_ok=True)

    prepared_scenes: list[dict[str, object]] = []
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

        raw_duration = scene.get("duration")
        fallback_dur = float(raw_duration) if isinstance(raw_duration, (int, float)) and raw_duration > 0 else 4.0
        actual_dur = probe_duration_seconds(mp3_path, fallback=fallback_dur)

        # Lock exact scene voice slice to 48 kHz mono WAV matching actual_dur
        vo_wav = work_dir / f"voice_{idx:03d}.wav"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(mp3_path),
                "-af",
                f"apad=whole_dur={actual_dur:.2f}",
                "-t",
                f"{actual_dur:.2f}",
                "-ar",
                "48000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(vo_wav),
            ],
            check=True,
            capture_output=True,
        )

        image_url = scene.get("imageUrl") if isinstance(scene.get("imageUrl"), str) else None
        if image_url:
            visual_path = render_scene_card(
                idx=idx,
                speaker_display=speaker_display,
                dialogue=card_text or tts_text,
                image_url=image_url,
                work_dir=work_dir,
            )
        else:
            studio_plate = work_dir / f"studio_plate_{idx:03d}.png"
            visual_path = resolve_studio_frame_for_scene(
                frame_path=work_dir / f"missing_frame_{idx:03d}.png",
                speaker=raw_speaker,
                scene_index=idx + 1,
                assets_dir=assets_dir,
                out_plate=studio_plate,
            )
            if not visual_path.is_file():
                visual_path = render_scene_card(
                    idx=idx,
                    speaker_display=speaker_display,
                    dialogue=card_text or tts_text,
                    image_url=None,
                    work_dir=work_dir,
                )

        prepared_scenes.append(
            {
                "idx": idx,
                "speaker": raw_speaker,
                "caption": card_text or tts_text,
                "visual_path": visual_path,
                "vo_wav": vo_wav,
                "dur": actual_dur,
            }
        )

    if not prepared_scenes:
        raise SystemExit("No valid scenes with dialogue text were rendered.")

    clip_paths: list[Path] = []
    frame_entries: list[tuple[Path, float]] = []
    vo_list_lines: list[str] = []
    scene_durs: list[float] = []

    for pos, item in enumerate(prepared_scenes):
        visual_path = Path(str(item["visual_path"]))
        vo_wav = Path(str(item["vo_wav"]))
        dur = float(item["dur"])  # type: ignore[arg-type]
        clip_path = work_dir / f"clip_{pos:03d}.mp4"
        render_scene_clip(
            png_path=visual_path,
            audio_path=vo_wav,
            out_mp4=clip_path,
            dur_sec=dur,
            speaker=str(item["speaker"]),
            scene_index=pos + 1,
            caption_text=str(item["caption"]),
            is_last=(pos == len(prepared_scenes) - 1),
        )
        clip_paths.append(clip_path)
        frame_entries.append((visual_path, dur))
        vo_list_lines.append(f"file '{vo_wav.resolve()}'")
        scene_durs.append(dur)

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

    silent_mp4 = work_dir / "silent_podcast.mp4"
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
            "-c:v",
            "copy",
            str(silent_mp4),
        ],
        check=True,
    )

    vo_concat_txt = audio_work_dir / "vo_concat.txt"
    vo_concat_txt.write_text("\n".join(vo_list_lines) + "\n", encoding="utf-8")
    voiceover_wav = audio_work_dir / "voiceover.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(vo_concat_txt),
            "-c",
            "copy",
            str(voiceover_wav),
        ],
        check=True,
    )

    total_dur = max(1.0, sum(scene_durs))
    master_wav = audio_work_dir / "master_audio.wav"
    stem_info = render_master_episode_audio(
        audio_dir=audio_work_dir,
        total_duration=total_dur,
        output_wav=master_wav,
        scene_durations=scene_durs,
    )

    final_mp4 = out_dir / "podcast.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(silent_mp4),
            "-i",
            str(master_wav),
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
            f"{total_dur:.2f}",
            "-movflags",
            "+faststart",
            str(final_mp4),
        ],
        check=True,
    )

    print(
        f"Rendered {len(clip_paths)} animated scenes + 3-stem mastered audio into {final_mp4}, "
        f"grid {grid_path}, and preview {preview_mp4}"
    )

    try:
        report = run_audio_ebur128_qc(final_mp4, expected_duration=total_dur)
        print_qc_report(report, stem_info=stem_info)
        if not report.get("passed"):
            print("Error: Audio QC did not pass.", file=sys.stderr)
            return 1
    except Exception as e:
        print(f"Audio QC check error: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
