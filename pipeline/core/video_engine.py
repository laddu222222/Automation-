from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_WAN_SPACES: tuple[str, ...] = (
    "Wan-AI/Wan2.1",
    "multimodalart/Wan2-1-fast",
)

DEFAULT_LIPSYNC_SPACES: tuple[str, ...] = (
    "fffiloni/LivePortrait",
    "vinthony/SadTalker",
)

DEFAULT_MOTION_PROMPT = (
    "The character looks at the camera, smiles naturally, moves head slightly, "
    "gestures smoothly with both hands while speaking, expressive face, "
    "cinematic studio lighting, smooth 3D animation, high quality"
)

DEFAULT_NEGATIVE_PROMPT = (
    "static, frozen, blurry, distorted face, extra fingers, low quality, jittery"
)


def has_gradio_client() -> bool:
    try:
        import gradio_client  # type: ignore  # noqa: F401

        return True
    except ImportError:
        return False


def _extract_gradio_file_path(result: Any) -> Path | None:
    """Normalize Gradio Space output (str, dict with 'video'/'value', or tuple/list) to a Path."""
    candidate: Any = result
    if isinstance(result, (list, tuple)) and result:
        candidate = result[0]
    if isinstance(candidate, dict):
        candidate = (
            candidate.get("video")
            or candidate.get("value")
            or candidate.get("path")
            or candidate.get("url")
        )
    if isinstance(candidate, str) and candidate.strip():
        p = Path(candidate.strip())
        if p.is_file():
            return p
    return None


def generate_body_animation_hf(
    character_image: Path,
    out_video: Path,
    motion_prompt: str = DEFAULT_MOTION_PROMPT,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    num_frames: int = 81,
    guidance_scale: float = 5.0,
    num_inference_steps: int = 25,
    seed: int = 42,
    spaces: tuple[str, ...] = DEFAULT_WAN_SPACES,
    hf_token: str | None = None,
) -> dict[str, Any]:
    """Step 1: Animate a character or studio still via Wan 2.1 ZeroGPU Spaces."""
    if not character_image.is_file():
        return {"ok": False, "error": f"Image not found: {character_image}", "space": None}

    try:
        from gradio_client import Client, handle_file  # type: ignore
    except ImportError:
        return {
            "ok": False,
            "error": "gradio_client is not installed (run: pip install gradio_client).",
            "space": None,
        }

    token = (hf_token if hf_token is not None else os.environ.get("HF_TOKEN", "")).strip() or None
    out_video.parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []

    for space_id in spaces:
        try:
            print(f"[VideoEngine:Step1] Connecting to {space_id}...")
            client = Client(space_id, hf_token=token)
            result = client.predict(
                image=handle_file(str(character_image)),
                prompt=motion_prompt,
                negative_prompt=negative_prompt,
                num_frames=num_frames,
                guidance_scale=guidance_scale,
                num_inference_steps=num_inference_steps,
                seed=seed,
                api_name="/generate_video",
            )
            vid_path = _extract_gradio_file_path(result)
            if vid_path is not None and vid_path.stat().st_size > 1024:
                shutil.copy2(vid_path, out_video)
                print(f"[VideoEngine:Step1] Success via {space_id}! Saved to {out_video}")
                return {"ok": True, "space": space_id, "video_path": str(out_video)}
            errors.append(f"{space_id}: returned unexpected payload {type(result).__name__}")
        except Exception as exc:
            msg = f"{space_id} failed: {exc}"
            print(f"[VideoEngine:Step1] {msg}")
            errors.append(msg)

    return {"ok": False, "error": "; ".join(errors), "space": None}


def apply_lipsync_hf(
    character_image: Path,
    animated_video: Path,
    audio_file: Path,
    out_video: Path,
    spaces: tuple[str, ...] = DEFAULT_LIPSYNC_SPACES,
    hf_token: str | None = None,
) -> dict[str, Any]:
    """Step 2: Apply facial lip-sync via LivePortrait or SadTalker ZeroGPU Spaces."""
    if not audio_file.is_file():
        if animated_video.is_file():
            out_video.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(animated_video, out_video)
            return {"ok": True, "space": "skipped_no_audio", "video_path": str(out_video)}
        return {"ok": False, "error": f"Audio file not found: {audio_file}", "space": None}

    try:
        from gradio_client import Client, handle_file  # type: ignore
    except ImportError:
        return {
            "ok": False,
            "error": "gradio_client is not installed.",
            "space": None,
        }

    token = (hf_token if hf_token is not None else os.environ.get("HF_TOKEN", "")).strip() or None
    out_video.parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []

    for space_id in spaces:
        try:
            print(f"[VideoEngine:Step2] Connecting to {space_id} for Lip-Sync...")
            client = Client(space_id, hf_token=token)
            if "SadTalker" in space_id:
                src_img = character_image if character_image.is_file() else animated_video
                result = client.predict(
                    source_image=handle_file(str(src_img)),
                    driven_audio=handle_file(str(audio_file)),
                    preprocess="crop",
                    still_mode=False,
                    use_enhancer=True,
                    batch_size=2,
                    size_of_image=256,
                    pose_style=0,
                    api_name="/test",
                )
            else:
                src_media = animated_video if animated_video.is_file() else character_image
                result = client.predict(
                    handle_file(str(src_media)),
                    handle_file(str(audio_file)),
                    api_name="/predict",
                )

            vid_path = _extract_gradio_file_path(result)
            if vid_path is not None and vid_path.stat().st_size > 1024:
                shutil.copy2(vid_path, out_video)
                print(f"[VideoEngine:Step2] Lip-sync complete via {space_id}! Saved to {out_video}")
                return {"ok": True, "space": space_id, "video_path": str(out_video)}
            errors.append(f"{space_id}: returned unexpected payload {type(result).__name__}")
        except Exception as exc:
            msg = f"{space_id} failed: {exc}"
            print(f"[VideoEngine:Step2] {msg}")
            errors.append(msg)

    if animated_video.is_file():
        print("[VideoEngine:Step2] Lip-sync spaces unavailable; keeping Step 1 animated video.")
        shutil.copy2(animated_video, out_video)
        return {"ok": True, "space": "step1_passthrough", "video_path": str(out_video), "warnings": errors}

    return {"ok": False, "error": "; ".join(errors), "space": None}


def merge_video_with_audio_ffmpeg(
    video_path: Path,
    audio_path: Path | None,
    out_mp4: Path,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    duration_sec: float | None = None,
) -> Path:
    """Step 3: Loop/fit animated video to exact audio length with libx264 + AAC 48kHz + limiter."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height},setsar=1,format=yuv420p"
    )

    if audio_path is not None and audio_path.is_file():
        cmd = [
            "ffmpeg",
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            str(video_path),
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-vf",
            vf,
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
            "-af",
            "alimiter=limit=0.871:attack=5:release=50:asc=1:level=disabled",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            *(["-t", f"{duration_sec:.2f}"] if duration_sec else ["-shortest"]),
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    else:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-vf",
            vf,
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
            *(["-t", f"{duration_sec:.2f}"] if duration_sec else []),
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg final merge failed: {proc.stderr[-350:]}")
    return out_mp4


def generate_scene_video_with_engine(
    character_image: Path,
    audio_file: Path | None,
    out_mp4: Path,
    duration_sec: float = 5.0,
    speaker: str = "male_host",
    scene_index: int = 1,
    caption_text: str = "",
    motion_prompt: str = DEFAULT_MOTION_PROMPT,
    negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    use_hf_zerogpu: bool = True,
    master_audio_with_bgm_sfx: bool = True,
) -> dict[str, Any]:
    """Full 3-step Video Generation Engine with deterministic FFmpeg fallback.

    1) Wan 2.1 ZeroGPU body animation (or Ken Burns studio motion fallback)
    2) LivePortrait / SadTalker ZeroGPU lip-sync (or audio-reactive RMS HUD fallback)
    3) FFmpeg sync merge (optionally mastered through 3-stem BGM+SFX+sidechain mixer)
    """
    from pipeline.core.lipsync_engine import render_audio_reactive_scene_clip

    work_dir = out_mp4.parent / f".ve_work_{scene_index:02d}"
    work_dir.mkdir(parents=True, exist_ok=True)
    raw_anim = work_dir / "step1_animated.mp4"
    lipsync_mp4 = work_dir / "step2_lipsync.mp4"

    engine_used = "ffmpeg_studio_fallback"
    hf_step1: dict[str, Any] = {"ok": False}
    hf_step2: dict[str, Any] = {"ok": False}

    if use_hf_zerogpu and has_gradio_client():
        hf_step1 = generate_body_animation_hf(
            character_image=character_image,
            out_video=raw_anim,
            motion_prompt=motion_prompt,
            negative_prompt=negative_prompt,
        )
        if hf_step1.get("ok") and audio_file is not None and audio_file.is_file():
            hf_step2 = apply_lipsync_hf(
                character_image=character_image,
                animated_video=raw_anim,
                audio_file=audio_file,
                out_video=lipsync_mp4,
            )
            src_vid = lipsync_mp4 if hf_step2.get("ok") and lipsync_mp4.is_file() else raw_anim
            engine_used = f"{hf_step1.get('space')}+{hf_step2.get('space', 'none')}"
        elif hf_step1.get("ok"):
            src_vid = raw_anim
            engine_used = str(hf_step1.get("space"))
        else:
            src_vid = None
    else:
        src_vid = None

    # Render either the ZeroGPU video overlaid cleanly or deterministic CPU audio-reactive motion
    silent_clip = work_dir / "silent_rendered.mp4"
    if src_vid is not None and src_vid.is_file():
        render_audio_reactive_scene_clip(
            visual_input=src_vid,
            audio_path=audio_file,
            out_mp4=silent_clip,
            duration_sec=duration_sec,
            speaker=speaker,
            scene_index=scene_index,
            caption_text=caption_text,
            width=width,
            height=height,
            fps=fps,
            is_video_input=True,
        )
    else:
        render_audio_reactive_scene_clip(
            visual_input=character_image,
            audio_path=audio_file,
            out_mp4=silent_clip,
            duration_sec=duration_sec,
            speaker=speaker,
            scene_index=scene_index,
            caption_text=caption_text,
            width=width,
            height=height,
            fps=fps,
            is_video_input=False,
        )

    final_audio = audio_file
    if master_audio_with_bgm_sfx and audio_file is not None and audio_file.is_file():
        from pipeline.core.audio_mixer import ensure_stem_48k, render_master_episode_audio

        mix_dir = work_dir / "audio_master"
        mix_dir.mkdir(parents=True, exist_ok=True)
        ensure_stem_48k(audio_file, mix_dir / "voiceover.wav", channels=1, fallback_duration=duration_sec)
        master_wav = mix_dir / "master_audio.wav"
        render_master_episode_audio(
            audio_dir=mix_dir,
            total_duration=duration_sec,
            output_wav=master_wav,
            scene_durations=[duration_sec],
        )
        final_audio = master_wav

    merge_video_with_audio_ffmpeg(
        video_path=silent_clip,
        audio_path=final_audio,
        out_mp4=out_mp4,
        width=width,
        height=height,
        fps=fps,
        duration_sec=duration_sec,
    )

    shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "ok": True,
        "output_mp4": str(out_mp4),
        "engine_used": engine_used,
        "hf_step1_space": hf_step1.get("space"),
        "hf_step2_space": hf_step2.get("space"),
        "duration_sec": duration_sec,
    }
