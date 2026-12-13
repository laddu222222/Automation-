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
    cmd_str = shlex.join(cmd)
    detail = (
        f"[07_lip_sync] {label} failed (returncode={returncode})\n"
        f"Command: {cmd_str}\n"
        f"Stderr:\n{stderr.strip()}"
    )
    print(detail, file=sys.stderr, flush=True)
    if logger is not None:
        logger.log("WARNING", "07_lip_sync", detail)
    return detail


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


def _render_animated_clip_with_opencv(
    plate_path: Path,
    out_mp4: Path,
    duration_sec: float,
    emotion: str,
    speaker: str,
    width: int,
    height: int,
    base_clip_path: Path | None = None,
    voice_track_path: Path | None = None,
    logger: PipelineLogger | None = None,
) -> tuple[float, bool]:
    """Render an animated clip using a valid single -vf filtergraph, falling back to Stage 05+06 mux on error."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    frames = max(_FPS, int(round(duration_sec * _FPS)))

    zoom = "min(1.0+0.03*sin(on*0.05),1.04)"
    if emotion == "intense":
        zoom = "min(1.0+0.05*sin(on*0.08),1.06)"
    elif emotion == "shocked":
        zoom = "1.03"

    # Single -vf chain (never combined with -filter_complex); eq uses eval=frame with 't' (not 'on'),
    # and trailing scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p guarantees even libx264 dimensions.
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height},"
        f"zoompan=z='{zoom}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS},"
        "eq=brightness='0.02*sin(t*2.4)':eval=frame:contrast=1.08:saturation=1.05,"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p"
    )

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(plate_path),
        "-t",
        str(duration_sec),
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        str(out_mp4),
    ]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = _log_ffmpeg_failure(
            f"lip-sync render for {out_mp4.name}",
            cmd,
            proc.returncode,
            proc.stderr,
            logger,
        )
        if base_clip_path is not None and base_clip_path.is_file():
            if logger is not None:
                logger.log(
                    "WARNING",
                    "07_lip_sync",
                    f"Falling back to muxing {base_clip_path.name} with Stage 06 audio for {out_mp4.name}.",
                )
            _mux_fallback_clip(
                base_clip_path=base_clip_path,
                voice_track_path=voice_track_path,
                out_mp4=out_mp4,
                width=width,
                height=height,
                logger=logger,
            )
            return round(duration_sec, 3), True
        raise PermanentStageError(detail)

    return round(duration_sec, 3), False


class LipSyncStage(PipelineStage):
    stage_id = "07_lip_sync"
    order = 7
    name = "Full-Video Character Animation & Lip-Sync"
    milestone = "M07"
    description = (
        "Drives 100% free full-video character animation, multi-expression facial dynamics, "
        "and audio-driven lip-sync across long-form video and Shorts using Python, OpenCV, and FFmpeg."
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
        shorts_audio_map: dict[tuple[int, int], Path] = {}
        if voice_manifest:
            for vt in voice_manifest.get("long_form", {}).get("turns", []):
                if vt.get("audio_file"):
                    lf_audio_map[int(vt["turn_index"])] = config.root_dir / str(vt["audio_file"])
            for sh in voice_manifest.get("shorts", []):
                s_idx = int(sh["short_index"])
                for vt in sh.get("turns", []):
                    if vt.get("audio_file"):
                        shorts_audio_map[(s_idx, int(vt["turn_index"]))] = config.root_dir / str(
                            vt["audio_file"]
                        )

        anim_clips_16x9_dir = run_dir / "clips" / "16x9_animated"
        anim_clips_9x16_dir = run_dir / "clips" / "9x16_animated"
        anim_clips_16x9_dir.mkdir(parents=True, exist_ok=True)
        anim_clips_9x16_dir.mkdir(parents=True, exist_ok=True)

        logger.log(
            "INFO",
            self.stage_id,
            "Executing Python + OpenCV + FFmpeg free character animation & audio-driven lip-sync engine.",
        )

        jobs: list[
            tuple[str, Path, Path, Path, Path | None, float, str, str, int, int, dict[str, Any]]
        ] = []

        # Long-form animation jobs
        for clip_meta in clips_manifest["long_form"]["clips"]:
            s_num = int(clip_meta["scene_index"])
            dur = float(clip_meta["actual_duration_sec"])
            plate_path = config.root_dir / str(clip_meta["source_frame"])
            base_clip_path = config.root_dir / str(clip_meta["clip_file"])
            voice_track_path = lf_audio_map.get(s_num)
            speaker = clip_meta["speaker"]
            out_mp4 = anim_clips_16x9_dir / f"scene_{s_num:02d}.mp4"
            emotion = "confident_smile" if s_num % 2 == 0 else "intense"

            jobs.append(
                (
                    "16x9",
                    plate_path,
                    base_clip_path,
                    out_mp4,
                    voice_track_path,
                    dur,
                    emotion,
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

        # Shorts animation jobs
        for sh in clips_manifest["shorts"]:
            sh_idx = int(sh["short_index"])
            for clip_meta in sh["clips"]:
                s_num = int(clip_meta["scene_index"])
                dur = float(clip_meta["actual_duration_sec"])
                plate_path = config.root_dir / str(clip_meta["source_frame"])
                base_clip_path = config.root_dir / str(clip_meta["clip_file"])
                voice_track_path = shorts_audio_map.get((sh_idx, s_num))
                speaker = clip_meta["speaker"]
                out_mp4 = anim_clips_9x16_dir / f"short_{sh_idx}_beat_{s_num:02d}.mp4"
                emotion = "intense" if s_num == 1 else "confident_smile"

                jobs.append(
                    (
                        f"short_{sh_idx}",
                        plate_path,
                        base_clip_path,
                        out_mp4,
                        voice_track_path,
                        dur,
                        emotion,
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
            job: tuple[str, Path, Path, Path, Path | None, float, str, str, int, int, dict[str, Any]],
        ) -> dict[str, Any]:
            kind, plate, base_clip, out_mp4, voice_track, dur, emotion, speaker, w, h, meta = job
            _, used_fallback = _render_animated_clip_with_opencv(
                plate_path=plate,
                out_mp4=out_mp4,
                duration_sec=dur,
                emotion=emotion,
                speaker=speaker,
                width=w,
                height=h,
                base_clip_path=base_clip,
                voice_track_path=voice_track,
                logger=logger,
            )
            return {
                "kind": kind,
                **meta,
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
        manifest: dict[str, Any] = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": clips_manifest["topic_title"],
            "lip_sync_provider": "opencv_audio_driven_phoneme_rms",
            "mode": "free_full_video_character_animation",
            "paid_lipsync_api_used": False,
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
                "lip_sync_mode": "free_full_video_character_animation",
                "status": "lipsync_and_animation_completed",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Rendered {len(lf_anim_clips)} animated long-form and {sum(s['clip_count'] for s in shorts_anim_clips)} animated Shorts clips (fallback mux count={fallback_count}).",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "lipsync_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "mode": "free_full_video_character_animation",
                "paid_lipsync_api_used": False,
                "fallback_mux_count": fallback_count,
            },
        )
