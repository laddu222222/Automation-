from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.core.tts_client import probe_audio_duration
from pipeline.stages.base import PipelineStage

_FPS = 24


def _build_zoompan_filter(motion_preset: str, frames: int, width: int, height: int) -> str:
    denom = max(1, frames - 1)
    if motion_preset == "slow_pull_out":
        expr = (
            f"zoompan=z='max(1.08-0.08*on/{denom},1.0)':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    elif motion_preset == "gentle_pan_left":
        expr = (
            f"zoompan=z='1.06':d={frames}:"
            f"x='max(0,(iw-iw/zoom)*(1.0-on/{denom}))':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    elif motion_preset == "gentle_pan_right":
        expr = (
            f"zoompan=z='1.06':d={frames}:"
            f"x='min(iw-iw/zoom,(iw-iw/zoom)*(on/{denom}))':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    elif motion_preset == "subtle_hold":
        expr = (
            f"zoompan=z='1.02+0.02*on/{denom}':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    else:
        # slow_push_in (default)
        expr = (
            f"zoompan=z='min(1.0+0.08*on/{denom},1.08)':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    return expr


def _render_motion_clip(
    plate_path: Path,
    out_mp4: Path,
    duration_sec: float,
    motion_preset: str,
    width: int,
    height: int,
) -> float:
    """Render an animated MP4 clip from a character-locked plate using ffmpeg zoompan."""
    existing_dur = probe_audio_duration(out_mp4)
    if existing_dur > 0.3 and abs(existing_dur - duration_sec) <= 0.25:
        return round(existing_dur, 3)

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    frames = max(_FPS, int(round(duration_sec * _FPS)))
    vf = _build_zoompan_filter(motion_preset, frames, width, height)

    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(plate_path),
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            str(out_mp4),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PermanentStageError(
            f"ffmpeg clip render failed for {out_mp4.name}: {proc.stderr[-300:]}"
        )

    actual_dur = probe_audio_duration(out_mp4)
    if actual_dur <= 0.3:
        raise PermanentStageError(f"Rendered clip has invalid duration: {out_mp4.name}")
    return round(actual_dur, 3)


class VideoClipGenerationStage(PipelineStage):
    stage_id = "05_video_clips"
    order = 5
    name = "Animated Video Clip Generation"
    milestone = "M07"
    description = (
        "Calls external AI video APIs only when VIDEO_GEN_API_KEY and VIDEO_GEN_API_ENDPOINT "
        "are configured; otherwise generates smooth ffmpeg Ken Burns motion clips at zero cost."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="VIDEO_GEN_API_KEY",
            required=False,
            paid_api=True,
            description="Paid external AI video API key (disabled unless explicitly configured; ffmpeg fallback active).",
        ),
    )

    def execute(
        self,
        ctx: EpisodeRunContext,
        config: PipelineConfig,
        state: CheckpointStateStore,
        logger: PipelineLogger,
    ) -> StageResult:
        self.ensure_ready()

        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            raise PermanentStageError("ffmpeg and ffprobe binaries are required for video clip generation.")

        sb_rel = state.get_stage_outputs("03_storyboard").get("storyboard_file")
        img_rel = state.get_stage_outputs("04_image_generation").get("image_manifest_file")
        if not sb_rel or not img_rel:
            raise PermanentStageError("Stages 03 and 04 outputs must exist before Stage 05.")

        storyboard = json.loads((config.root_dir / str(sb_rel)).read_text(encoding="utf-8"))
        image_manifest = json.loads((config.root_dir / str(img_rel)).read_text(encoding="utf-8"))

        run_dir = Path(ctx.run_dir)
        voice_path = run_dir / "06_voice_manifest.json"
        voice_manifest: dict[str, Any] | None = (
            json.loads(voice_path.read_text(encoding="utf-8"))
            if voice_path.is_file()
            else None
        )

        # Credential gate: never assume paid external video generation is free or available
        has_paid_video = bool(
            os.environ.get("VIDEO_GEN_API_KEY", "").strip()
            and os.environ.get("VIDEO_GEN_API_ENDPOINT", "").strip()
        )
        if has_paid_video:
            logger.log(
                "WARNING",
                self.stage_id,
                "External AI video credentials detected; current release defaults to deterministic ffmpeg Ken Burns clips.",
            )
        else:
            logger.log(
                "INFO",
                self.stage_id,
                "External AI video API disabled (no credentials); generating free-tier ffmpeg Ken Burns clips.",
            )

        # Map exact spoken durations + inter-turn pauses when Stage 06 audio manifest exists
        lf_voice_dur_map: dict[int, float] = {}
        shorts_voice_dur_map: dict[tuple[int, int], float] = {}
        pause_sec = float(voice_manifest.get("inter_turn_pause_seconds", 0.28)) if voice_manifest else 0.0

        if voice_manifest:
            lf_turns = voice_manifest["long_form"]["turns"]
            for idx, vt in enumerate(lf_turns):
                extra = pause_sec if idx < len(lf_turns) - 1 else 0.0
                lf_voice_dur_map[int(vt["turn_index"])] = round(float(vt["duration_sec"]) + extra, 3)

            for sh in voice_manifest["shorts"]:
                s_idx = int(sh["short_index"])
                s_turns = sh["turns"]
                for j_idx, vt in enumerate(s_turns):
                    extra = pause_sec if j_idx < len(s_turns) - 1 else 0.0
                    shorts_voice_dur_map[(s_idx, int(vt["turn_index"]))] = round(
                        float(vt["duration_sec"]) + extra, 3
                    )

        lf_img_map = {
            int(item["scene_index"]): item["frame_file"]
            for item in image_manifest["long_form_scenes"]
        }
        shorts_img_map: dict[tuple[int, int], str] = {}
        for sh in image_manifest["shorts_scenes"]:
            s_idx = int(sh["short_index"])
            for item in sh["scenes"]:
                shorts_img_map[(s_idx, int(item["scene_index"]))] = item["frame_file"]

        clips_16x9_dir = run_dir / "clips" / "16x9"
        clips_9x16_dir = run_dir / "clips" / "9x16"
        clips_16x9_dir.mkdir(parents=True, exist_ok=True)
        clips_9x16_dir.mkdir(parents=True, exist_ok=True)

        jobs: list[tuple[str, Path, Path, float, str, int, int, dict[str, Any]]] = []

        for sc in storyboard["long_form"]["scenes"]:
            s_num = int(sc["scene_index"])
            dur = lf_voice_dur_map.get(s_num, float(sc["duration_sec"]))
            plate_rel = lf_img_map[s_num]
            out_mp4 = clips_16x9_dir / f"scene_{s_num:02d}.mp4"
            jobs.append(
                (
                    "16x9",
                    config.root_dir / plate_rel,
                    out_mp4,
                    dur,
                    str(sc["motion_preset"]),
                    1920,
                    1080,
                    {
                        "scene_index": s_num,
                        "speaker": sc["speaker"],
                        "camera_shot": sc["camera_shot"],
                        "motion_preset": sc["motion_preset"],
                        "source_frame": plate_rel,
                        "clip_file": str(out_mp4.relative_to(config.root_dir)),
                        "target_duration_sec": dur,
                        "caption_highlight": sc.get("caption_highlight", ""),
                        "concept_callout": sc.get("concept_callout", ""),
                    },
                )
            )

        for sh in storyboard["shorts"]:
            sh_idx = int(sh["short_index"])
            for sc in sh["scenes"]:
                sc_num = int(sc["scene_index"])
                dur = shorts_voice_dur_map.get((sh_idx, sc_num), float(sc["duration_sec"]))
                plate_rel = shorts_img_map[(sh_idx, sc_num)]
                out_mp4 = clips_9x16_dir / f"short_{sh_idx}_beat_{sc_num:02d}.mp4"
                jobs.append(
                    (
                        f"short_{sh_idx}",
                        config.root_dir / plate_rel,
                        out_mp4,
                        dur,
                        str(sc["motion_preset"]),
                        1080,
                        1920,
                        {
                            "short_index": sh_idx,
                            "scene_index": sc_num,
                            "speaker": sc["speaker"],
                            "camera_shot": sc["camera_shot"],
                            "motion_preset": sc["motion_preset"],
                            "source_frame": plate_rel,
                            "clip_file": str(out_mp4.relative_to(config.root_dir)),
                            "target_duration_sec": dur,
                            "caption_highlight": sc.get("caption_highlight", ""),
                        },
                    )
                )

        def _worker(job: tuple[str, Path, Path, float, str, int, int, dict[str, Any]]) -> dict[str, Any]:
            kind, plate, out_mp4, dur, motion, w, h, meta = job
            actual = _render_motion_clip(plate, out_mp4, dur, motion, w, h)
            return {
                "kind": kind,
                **meta,
                "actual_duration_sec": actual,
                "bytes": out_mp4.stat().st_size,
            }

        with ThreadPoolExecutor(max_workers=3) as pool:
            rendered = list(pool.map(_worker, jobs))

        lf_clips = [r for r in rendered if r["kind"] == "16x9"]
        shorts_clips: list[dict[str, Any]] = []
        for sh in storyboard["shorts"]:
            sh_idx = int(sh["short_index"])
            items = [r for r in rendered if r["kind"] == f"short_{sh_idx}"]
            shorts_clips.append(
                {
                    "short_index": sh_idx,
                    "clip_count": len(items),
                    "total_duration_seconds": round(sum(i["actual_duration_sec"] for i in items), 3),
                    "clips": items,
                }
            )

        manifest = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": storyboard["topic_title"],
            "clip_provider": "ffmpeg_ken_burns",
            "paid_video_api_used": False,
            "fps": _FPS,
            "timed_to_voice_manifest": voice_manifest is not None,
            "long_form": {
                "resolution": "1920x1080",
                "clip_count": len(lf_clips),
                "total_duration_seconds": round(sum(c["actual_duration_sec"] for c in lf_clips), 3),
                "clips": lf_clips,
            },
            "shorts": shorts_clips,
        }

        manifest_path = run_dir / "05_clips_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": storyboard["topic_title"],
                "clips_count": len(lf_clips) + sum(s["clip_count"] for s in shorts_clips),
                "status": "clips_generated",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Rendered {len(lf_clips)} 16:9 clips and {sum(s['clip_count'] for s in shorts_clips)} 9:16 Shorts clips via ffmpeg.",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "clips_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "long_form_clip_count": len(lf_clips),
                "long_form_duration_seconds": manifest["long_form"]["total_duration_seconds"],
                "shorts_clip_count": sum(s["clip_count"] for s in shorts_clips),
                "clip_provider": "ffmpeg_ken_burns",
            },
        )
