from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.lipsync_engine import (
    resolve_lipsync_backend,
    render_audio_reactive_scene_clip,
    try_external_lipsync_api,
)
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage

_FPS = 24


def _log_ffmpeg_failure(
    label: str,
    cmd: list[str],
    returncode: int,
    stderr: str,
    logger: PipelineLogger | None,
) -> str:
    detail = (
        f"[07_lip_sync] {label} failed (returncode={returncode})\n"
        f"Command: {shlex.join(cmd)}\n"
        f"Stderr:\n{stderr.strip()}"
    )
    print(detail, file=sys.stderr, flush=True)
    if logger is not None:
        logger.log("WARNING", "07_lip_sync", detail)
    return detail


def _create_speaker_badge_png(speaker: str, out_png: Path) -> Path | None:
    """Create a subtle transparent PNG pill badge for the active speaker via Pillow."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return None

    is_male = "male" in speaker.lower() or "liam" in speaker.lower()
    label = "LIAM · HOST" if is_male else "ELENA · GUEST"
    accent = (56, 189, 248, 255) if is_male else (245, 158, 11, 255)
    border = (56, 189, 248, 190) if is_male else (245, 158, 11, 190)

    w, h = 320, 56
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [(1, 1), (w - 2, h - 2)],
        radius=26,
        fill=(15, 23, 42, 215),
        outline=border,
        width=2,
    )
    draw.ellipse([(22, 19), (38, 35)], fill=accent)

    font = None
    for font_candidate in (
        "/usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(font_candidate).is_file():
            try:
                font = ImageFont.truetype(font_candidate, 22)
                break
            except Exception:
                pass
    if font is None:
        font = ImageFont.load_default()

    draw.text((54, h // 2), label, font=font, fill=(248, 250, 252, 255), anchor="lm")
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG")
    return out_png


def _mux_fallback_clip(
    base_clip_path: Path,
    voice_track_path: Path | None,
    out_mp4: Path,
    width: int,
    height: int,
    logger: PipelineLogger | None,
) -> None:
    """Fall back to muxing Stage 05 clip with Stage 06 audio track."""
    if not base_clip_path.is_file():
        raise PermanentStageError(
            f"Fallback clip from 05_video_clips not found: {base_clip_path}"
        )

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    vf_even = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p"
    )

    if voice_track_path is not None and voice_track_path.is_file():
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(base_clip_path),
            "-i",
            str(voice_track_path),
            "-vf",
            vf_even,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(out_mp4),
        ]
    else:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(base_clip_path),
            "-vf",
            vf_even,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(out_mp4),
        ]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = _log_ffmpeg_failure(
            f"fallback mux for {out_mp4.name}",
            cmd,
            proc.returncode,
            proc.stderr,
            logger,
        )
        raise PermanentStageError(detail)


def _render_dynamic_scene_with_waveform(
    plate_path: Path,
    base_clip_path: Path,
    voice_track_path: Path | None,
    badge_png: Path | None,
    out_mp4: Path,
    duration_sec: float,
    speaker: str,
    width: int,
    height: int,
    logger: PipelineLogger | None = None,
    lipsync_backend: str = "ffmpeg_audio_reactive_animation",
    scene_index: int = 1,
) -> tuple[float, bool, str]:
    """Run external lip-sync API when configured, or render speech-synced audio-reactive animation."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    use_base_clip = base_clip_path.is_file()
    visual_input = base_clip_path if use_base_clip else plate_path

    # 1. Try external / ZeroGPU Lip-Sync API if configured (hf_zerogpu LivePortrait/SadTalker, Sync Labs, Wav2Lip HTTP)
    if (
        lipsync_backend in ("hf_zerogpu", "custom_http", "synclabs")
        and voice_track_path is not None
        and voice_track_path.is_file()
    ):
        api_out = out_mp4.with_name(f"api_{out_mp4.name}")
        if try_external_lipsync_api(lipsync_backend, visual_input, voice_track_path, api_out):
            try:
                res = render_audio_reactive_scene_clip(
                    visual_input=api_out,
                    audio_path=voice_track_path,
                    out_mp4=out_mp4,
                    duration_sec=duration_sec,
                    speaker=speaker,
                    scene_index=scene_index,
                    width=width,
                    height=height,
                    fps=_FPS,
                    badge_png=badge_png,
                    is_video_input=True,
                )
                api_out.unlink(missing_ok=True)
                return float(res["duration_sec"]), False, f"external_{lipsync_backend}"
            except Exception:
                api_out.unlink(missing_ok=True)

    # 2. Deterministic CPU speech-synced animation + waveform + active speaker HUD
    try:
        res = render_audio_reactive_scene_clip(
            visual_input=visual_input,
            audio_path=voice_track_path,
            out_mp4=out_mp4,
            duration_sec=duration_sec,
            speaker=speaker,
            scene_index=scene_index,
            width=width,
            height=height,
            fps=_FPS,
            badge_png=badge_png,
            is_video_input=use_base_clip,
        )
        return float(res["duration_sec"]), False, "ffmpeg_audio_reactive_animation"
    except Exception as exc:
        if logger is not None:
            logger.log(
                "WARNING",
                "07_lip_sync",
                f"Audio-reactive animation failed for {out_mp4.name} ({exc}); falling back to direct mux.",
            )
        if base_clip_path.is_file():
            _mux_fallback_clip(
                base_clip_path=base_clip_path,
                voice_track_path=voice_track_path,
                out_mp4=out_mp4,
                width=width,
                height=height,
                logger=logger,
            )
            return round(duration_sec, 3), True, "fallback_mux"
        raise PermanentStageError(f"Animation render failed for {out_mp4.name}: {exc}")


class LipSyncStage(PipelineStage):
    stage_id = "07_lip_sync"
    order = 7
    name = "Full-Video Character Animation & Lip-Sync"
    milestone = "M07"
    description = (
        "Overlays live audio-driven FFmpeg showwaves bars, active-speaker pill badges, and subtle lighting "
        "pulses onto dynamic Stage 05 camera cuts at zero cost."
    )
    implemented = True
    credential_requirements = ()

    def execute(
        self,
        ctx: EpisodeRunContext,
        config: PipelineConfig,
        state: CheckpointStateStore,
        logger: PipelineLogger,
    ) -> StageResult:
        self.ensure_ready()

        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            raise PermanentStageError("ffmpeg and ffprobe are required for animation rendering.")

        clips_rel = state.get_stage_outputs("05_video_clips").get("clips_manifest_file")
        img_rel = state.get_stage_outputs("04_image_generation").get("image_manifest_file")
        if not clips_rel or not img_rel:
            raise PermanentStageError("Stages 04 and 05 outputs must exist before Stage 07.")

        clips_path = config.root_dir / str(clips_rel)
        clips_manifest = json.loads(clips_path.read_text(encoding="utf-8"))

        run_dir = Path(ctx.run_dir)
        voice_rel = state.get_stage_outputs("06_voice_generation").get("voice_manifest_file")
        voice_path = (
            config.root_dir / str(voice_rel)
            if voice_rel
            else run_dir / "06_voice_manifest.json"
        )
        voice_manifest: dict[str, Any] | None = (
            json.loads(voice_path.read_text(encoding="utf-8"))
            if voice_path.is_file()
            else None
        )

        lf_audio_map: dict[int, Path] = {}
        lf_dur_map: dict[int, float] = {}
        shorts_audio_map: dict[tuple[int, int], Path] = {}
        shorts_dur_map: dict[tuple[int, int], float] = {}

        if voice_manifest:
            pause_sec = float(voice_manifest.get("inter_turn_pause_seconds", 0.28))
            lf_turns = voice_manifest.get("long_form", {}).get("turns", [])
            for idx, vt in enumerate(lf_turns):
                t_idx = int(vt["turn_index"])
                if vt.get("audio_file"):
                    lf_audio_map[t_idx] = config.root_dir / str(vt["audio_file"])
                extra = pause_sec if idx < len(lf_turns) - 1 else 0.0
                lf_dur_map[t_idx] = round(float(vt["duration_sec"]) + extra, 3)

            for sh in voice_manifest.get("shorts", []):
                s_idx = int(sh["short_index"])
                s_turns = sh.get("turns", [])
                for j_idx, vt in enumerate(s_turns):
                    t_idx = int(vt["turn_index"])
                    if vt.get("audio_file"):
                        shorts_audio_map[(s_idx, t_idx)] = config.root_dir / str(vt["audio_file"])
                    extra = pause_sec if j_idx < len(s_turns) - 1 else 0.0
                    shorts_dur_map[(s_idx, t_idx)] = round(float(vt["duration_sec"]) + extra, 3)

        badges_dir = run_dir / "badges"
        male_badge = _create_speaker_badge_png("male_host", badges_dir / "male_host_badge.png")
        female_badge = _create_speaker_badge_png("female_guest", badges_dir / "female_guest_badge.png")

        anim_clips_16x9_dir = run_dir / "clips" / "16x9_animated"
        anim_clips_9x16_dir = run_dir / "clips" / "9x16_animated"
        anim_clips_16x9_dir.mkdir(parents=True, exist_ok=True)
        anim_clips_9x16_dir.mkdir(parents=True, exist_ok=True)

        active_backend = resolve_lipsync_backend(config.lip_sync_provider)
        logger.log(
            "INFO",
            self.stage_id,
            f"Stage 07 animation/lip-sync backend resolved to '{active_backend}'. Rendering speech-synced visuals.",
        )

        jobs: list[
            tuple[str, Path, Path, Path | None, Path | None, float, str, int, int, dict[str, Any]]
        ] = []

        for clip_meta in clips_manifest["long_form"]["clips"]:
            s_num = int(clip_meta["scene_index"])
            dur = lf_dur_map.get(s_num, float(clip_meta["actual_duration_sec"]))
            plate_path = config.root_dir / str(clip_meta["source_frame"])
            base_clip_path = config.root_dir / str(clip_meta["clip_file"])
            voice_track_path = lf_audio_map.get(s_num)
            speaker = str(clip_meta["speaker"])
            badge_png = (
                male_badge
                if ("male" in speaker.lower() or "liam" in speaker.lower())
                else female_badge
            )
            out_mp4 = anim_clips_16x9_dir / f"scene_{s_num:02d}.mp4"

            jobs.append(
                (
                    "16x9",
                    plate_path,
                    base_clip_path,
                    voice_track_path,
                    badge_png,
                    dur,
                    speaker,
                    1920,
                    1080,
                    {
                        "scene_index": s_num,
                        "speaker": speaker,
                        "camera_shot": clip_meta["camera_shot"],
                        "motion_preset": clip_meta["motion_preset"],
                        "clip_file": str(out_mp4.relative_to(config.root_dir)),
                        "actual_duration_sec": dur,
                        "animated": True,
                    },
                )
            )

        for sh in clips_manifest["shorts"]:
            sh_idx = int(sh["short_index"])
            for clip_meta in sh["clips"]:
                s_num = int(clip_meta["scene_index"])
                dur = shorts_dur_map.get((sh_idx, s_num), float(clip_meta["actual_duration_sec"]))
                plate_path = config.root_dir / str(clip_meta["source_frame"])
                base_clip_path = config.root_dir / str(clip_meta["clip_file"])
                voice_track_path = shorts_audio_map.get((sh_idx, s_num))
                speaker = str(clip_meta["speaker"])
                badge_png = (
                    male_badge
                    if ("male" in speaker.lower() or "liam" in speaker.lower())
                    else female_badge
                )
                out_mp4 = anim_clips_9x16_dir / f"short_{sh_idx}_beat_{s_num:02d}.mp4"

                jobs.append(
                    (
                        f"short_{sh_idx}",
                        plate_path,
                        base_clip_path,
                        voice_track_path,
                        badge_png,
                        dur,
                        speaker,
                        1080,
                        1920,
                        {
                            "short_index": sh_idx,
                            "scene_index": s_num,
                            "speaker": speaker,
                            "camera_shot": clip_meta["camera_shot"],
                            "motion_preset": clip_meta["motion_preset"],
                            "clip_file": str(out_mp4.relative_to(config.root_dir)),
                            "actual_duration_sec": dur,
                            "animated": True,
                        },
                    )
                )

        def _worker(
            job: tuple[str, Path, Path, Path | None, Path | None, float, str, int, int, dict[str, Any]],
        ) -> dict[str, Any]:
            kind, plate, base_clip, voice_track, badge_png, dur, speaker, w, h, meta = job
            out_mp4 = config.root_dir / str(meta["clip_file"])
            _, used_fallback, mode_used = _render_dynamic_scene_with_waveform(
                plate_path=plate,
                base_clip_path=base_clip,
                voice_track_path=voice_track,
                badge_png=badge_png,
                out_mp4=out_mp4,
                duration_sec=dur,
                speaker=speaker,
                width=w,
                height=h,
                logger=logger,
                lipsync_backend=active_backend,
                scene_index=int(meta.get("scene_index", 1)),
            )
            return {
                "kind": kind,
                **meta,
                "animation_mode": mode_used,
                "fallback_mux_used": used_fallback,
                "bytes": out_mp4.stat().st_size,
            }

        with ThreadPoolExecutor(max_workers=3) as pool:
            rendered = list(pool.map(_worker, jobs))

        lf_anim_clips = [r for r in rendered if r["kind"] == "16x9"]
        shorts_anim_clips: list[dict[str, Any]] = []
        for sh in clips_manifest["shorts"]:
            sh_idx = int(sh["short_index"])
            items = [r for r in rendered if r["kind"] == f"short_{sh_idx}"]
            shorts_anim_clips.append(
                {
                    "short_index": sh_idx,
                    "clip_count": len(items),
                    "total_duration_seconds": round(sum(i["actual_duration_sec"] for i in items), 3),
                    "clips": items,
                }
            )

        fallback_count = sum(1 for r in rendered if r.get("fallback_mux_used"))
        external_api_used = any(
            str(r.get("animation_mode", "")).startswith("external_") for r in rendered
        )
        manifest: dict[str, Any] = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": clips_manifest["topic_title"],
            "lip_sync_provider": active_backend,
            "mode": "external_lipsync_api" if external_api_used else "audio_reactive_studio_animation",
            "paid_lipsync_api_used": external_api_used,
            "fallback_mux_count": fallback_count,
            "long_form": {
                "resolution": "1920x1080",
                "clip_count": len(lf_anim_clips),
                "total_duration_seconds": round(sum(c["actual_duration_sec"] for c in lf_anim_clips), 3),
                "clips": lf_anim_clips,
            },
            "shorts": shorts_anim_clips,
        }

        manifest_path = run_dir / "07_lipsync_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": clips_manifest["topic_title"],
                "lip_sync_mode": manifest["mode"],
                "status": "lipsync_and_animation_completed",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Rendered {len(lf_anim_clips)} animated long-form and {sum(s['clip_count'] for s in shorts_anim_clips)} Shorts clips (mode={manifest['mode']}, fallback={fallback_count}).",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "lipsync_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "mode": manifest["mode"],
                "paid_lipsync_api_used": external_api_used,
                "fallback_mux_count": fallback_count,
            },
        )
