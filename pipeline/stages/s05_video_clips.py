from __future__ import annotations

import json
import os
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
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.core.tts_client import probe_audio_duration
from pipeline.core.video_engine import generate_body_animation_hf, has_gradio_client
from pipeline.stages.base import PipelineStage

_FPS = 24
_SHOT_SWITCH_SECONDS = 4.5


def _log_ffmpeg_failure(
    label: str,
    cmd: list[str],
    returncode: int,
    stderr: str,
    logger: PipelineLogger | None,
) -> str:
    detail = (
        f"[05_video_clips] {label} failed (returncode={returncode})\n"
        f"Command: {shlex.join(cmd)}\n"
        f"Stderr:\n{stderr.strip()}"
    )
    print(detail, file=sys.stderr, flush=True)
    if logger is not None:
        logger.log("WARNING", "05_video_clips", detail)
    return detail


def _build_zoompan_expr(motion_preset: str, frames: int, width: int, height: int) -> str:
    denom = max(1, frames - 1)
    if motion_preset == "slow_pull_out":
        return (
            f"zoompan=z='max(1.08-0.06*on/{denom},1.0)':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    if motion_preset == "gentle_pan_left":
        return (
            f"zoompan=z='1.05':d={frames}:"
            f"x='max(0,(iw-iw/zoom)*(1.0-on/{denom}))':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    if motion_preset == "gentle_pan_right":
        return (
            f"zoompan=z='1.05':d={frames}:"
            f"x='min(iw-iw/zoom,(iw-iw/zoom)*(on/{denom}))':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    if motion_preset == "subtle_hold":
        return (
            f"zoompan=z='1.01+0.025*sin(on*0.08)':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
        )
    return (
        f"zoompan=z='min(1.0+0.06*on/{denom},1.06)':d={frames}:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={_FPS}"
    )


def _resolve_camera_plates(
    config: PipelineConfig,
    image_manifest: dict[str, Any],
    aspect: str,
    speaker: str,
    fallback_plate: Path,
) -> tuple[Path, Path]:
    """Return (wide_plate, active_speaker_plate) for automatic camera switching."""
    is_male = "male" in speaker.lower() or "liam" in speaker.lower()

    if aspect == "16x9":
        plates = image_manifest.get("plates_16x9") or {}
        wide_rel = (plates.get("two_shot_wide") or {}).get("file")
        spk_key = "male_host_closeup" if is_male else "female_guest_closeup"
        spk_rel = (plates.get(spk_key) or {}).get("file")
        wide_path = config.root_dir / str(wide_rel) if wide_rel else fallback_plate
        spk_path = config.root_dir / str(spk_rel) if spk_rel else fallback_plate
        return (
            wide_path if wide_path.is_file() else fallback_plate,
            spk_path if spk_path.is_file() else fallback_plate,
        )

    plates = image_manifest.get("plates_9x16") or {}
    med_key = "male_host_medium" if is_male else "female_guest_medium"
    close_key = "male_host_closeup" if is_male else "female_guest_closeup"
    wide_rel = (plates.get(med_key) or {}).get("file")
    spk_rel = (plates.get(close_key) or {}).get("file")
    wide_path = config.root_dir / str(wide_rel) if wide_rel else fallback_plate
    spk_path = config.root_dir / str(spk_rel) if spk_rel else fallback_plate
    return (
        wide_path if wide_path.is_file() else fallback_plate,
        spk_path if spk_path.is_file() else fallback_plate,
    )


def _render_motion_clip(
    wide_plate: Path,
    speaker_plate: Path,
    out_mp4: Path,
    duration_sec: float,
    motion_preset: str,
    scene_index: int,
    width: int,
    height: int,
    logger: PipelineLogger | None = None,
) -> float:
    """Render CPU-fast alternating wide/speaker framing clip with smooth zoom/breathing motion."""
    existing_dur = probe_audio_duration(out_mp4)
    if existing_dur > 0.3 and abs(existing_dur - duration_sec) <= 0.25:
        return round(existing_dur, 3)

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    frames = max(_FPS, int(round(duration_sec * _FPS)))

    # Alternate framing every ~4.5s whenever duration exceeds a single shot beat and plates differ
    if duration_sec > _SHOT_SWITCH_SECONDS and wide_plate.resolve() != speaker_plate.resolve():
        cycle = _SHOT_SWITCH_SECONDS * 2.0
        enable_expr = (
            f"gte(mod(t,{cycle:.1f}),{_SHOT_SWITCH_SECONDS:.1f})"
            if scene_index % 2 == 1
            else f"lt(mod(t,{cycle:.1f}),{_SHOT_SWITCH_SECONDS:.1f})"
        )
        zp_wide = _build_zoompan_expr("subtle_hold", frames, width, height)
        zp_spk = _build_zoompan_expr(motion_preset, frames, width, height)
        filter_complex = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},{zp_wide}[wide];"
            f"[1:v]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},{zp_spk}[spk];"
            f"[wide][spk]overlay=0:0:enable='{enable_expr}',"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[v]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(wide_plate),
            "-i",
            str(speaker_plate),
            "-filter_complex",
            filter_complex,
            "-map",
            "[v]",
            "-t",
            str(duration_sec),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            str(out_mp4),
        ]
    else:
        primary_plate = speaker_plate if scene_index % 2 == 1 else wide_plate
        zp = _build_zoompan_expr(motion_preset, frames, width, height)
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},{zp},"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(primary_plate),
            "-vf",
            vf,
            "-t",
            str(duration_sec),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            str(out_mp4),
        ]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = _log_ffmpeg_failure(out_mp4.name, cmd, proc.returncode, proc.stderr, logger)
        raise PermanentStageError(detail)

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
        "Generates CPU-fast dynamic camera cuts (alternating wide studio and active-speaker framing "
        "every 4.5s with smooth zoom/breathing motion) via FFmpeg at zero cost."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="HF_TOKEN",
            required=False,
            paid_api=False,
            description="HuggingFace token for ZeroGPU Wan 2.1 video generation and LivePortrait/SadTalker lip-sync (free tier).",
        ),
        CredentialRequirement(
            env_var="VIDEO_GEN_API_KEY",
            required=False,
            paid_api=True,
            description="Optional paid external AI video API key (disabled unless explicitly configured; Wan 2.1 ZeroGPU + FFmpeg fallback active).",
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

        hf_token = os.environ.get("HF_TOKEN", "").strip()
        enable_hf = (
            os.environ.get("ENABLE_HF_VIDEO", "").strip() == "1"
            or (bool(hf_token) and config.video_renderer in ("wan2_1_zerogpu", "hf_zerogpu", "auto"))
        ) and has_gradio_client()

        hf_cache_dir = run_dir / "clips" / "hf_wan_cache"
        hf_base_videos: dict[str, Path] = {}

        # Sync Google Drive & index Google Flow clips in raw_flow_videos/
        flow_broll_clips: list[Path] = []
        try:
            from flow_pipeline.asset_sync import sync_all_assets

            sync_summary = sync_all_assets(config.root_dir)
            flow_broll_clips = [
                Path(p)
                for p in (sync_summary.get("flow") or {}).get("flow_clips", [])
                if Path(p).is_file()
            ]
            if flow_broll_clips:
                logger.log(
                    "INFO",
                    self.stage_id,
                    f"Synced {len(flow_broll_clips)} Google Flow / Drive clip(s) from raw_flow_videos/.",
                )
        except Exception as exc:
            logger.log("WARNING", self.stage_id, f"Flow/Drive asset sync note: {exc}")

        if enable_hf:
            logger.log(
                "INFO",
                self.stage_id,
                "Wan 2.1 ZeroGPU video engine active; generating base character animations with FFmpeg fallback.",
            )
            hf_cache_dir.mkdir(parents=True, exist_ok=True)
            plates_16x9 = image_manifest.get("plates_16x9") or {}
            for plate_key in ("two_shot_wide", "male_host_closeup", "female_guest_closeup"):
                rel = (plates_16x9.get(plate_key) or {}).get("file")
                if not rel:
                    continue
                plate_path = config.root_dir / str(rel)
                cached_vid = hf_cache_dir / f"{plate_key}.mp4"
                if cached_vid.is_file() and cached_vid.stat().st_size > 4096:
                    hf_base_videos[str(plate_path.resolve())] = cached_vid
                    continue
                res = generate_body_animation_hf(plate_path, cached_vid, hf_token=hf_token or None)
                if res.get("ok") and cached_vid.is_file():
                    hf_base_videos[str(plate_path.resolve())] = cached_vid
        else:
            logger.log(
                "INFO",
                self.stage_id,
                "Generating CPU-fast alternating wide/speaker camera motion clips via ffmpeg.",
            )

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

        jobs: list[tuple[str, Path, Path, Path, float, str, int, int, int, dict[str, Any]]] = []

        for sc in storyboard["long_form"]["scenes"]:
            s_num = int(sc["scene_index"])
            dur = lf_voice_dur_map.get(s_num, float(sc["duration_sec"]))
            plate_rel = lf_img_map[s_num]
            fallback_plate = config.root_dir / plate_rel
            wide_plate, speaker_plate = _resolve_camera_plates(
                config, image_manifest, "16x9", str(sc["speaker"]), fallback_plate
            )
            out_mp4 = clips_16x9_dir / f"scene_{s_num:02d}.mp4"
            jobs.append(
                (
                    "16x9",
                    wide_plate,
                    speaker_plate,
                    out_mp4,
                    dur,
                    str(sc["motion_preset"]),
                    s_num,
                    1920,
                    1080,
                    {
                        "scene_index": s_num,
                        "speaker": sc["speaker"],
                        "camera_shot": sc["camera_shot"],
                        "motion_preset": sc["motion_preset"],
                        "source_frame": plate_rel,
                        "wide_frame": str(wide_plate.relative_to(config.root_dir)),
                        "speaker_frame": str(speaker_plate.relative_to(config.root_dir)),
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
                fallback_plate = config.root_dir / plate_rel
                wide_plate, speaker_plate = _resolve_camera_plates(
                    config, image_manifest, "9x16", str(sc["speaker"]), fallback_plate
                )
                out_mp4 = clips_9x16_dir / f"short_{sh_idx}_beat_{sc_num:02d}.mp4"
                jobs.append(
                    (
                        f"short_{sh_idx}",
                        wide_plate,
                        speaker_plate,
                        out_mp4,
                        dur,
                        str(sc["motion_preset"]),
                        sc_num,
                        1080,
                        1920,
                        {
                            "short_index": sh_idx,
                            "scene_index": sc_num,
                            "speaker": sc["speaker"],
                            "camera_shot": sc["camera_shot"],
                            "motion_preset": sc["motion_preset"],
                            "source_frame": plate_rel,
                            "wide_frame": str(wide_plate.relative_to(config.root_dir)),
                            "speaker_frame": str(speaker_plate.relative_to(config.root_dir)),
                            "clip_file": str(out_mp4.relative_to(config.root_dir)),
                            "target_duration_sec": dur,
                            "caption_highlight": sc.get("caption_highlight", ""),
                        },
                    )
                )

        def _worker(
            job: tuple[str, Path, Path, Path, float, str, int, int, int, dict[str, Any]],
        ) -> dict[str, Any]:
            kind, wide_plate, spk_plate, out_mp4, dur, motion, s_num, w, h, meta = job
            hf_spk = hf_base_videos.get(str(spk_plate.resolve()))
            flow_clip = (
                flow_broll_clips[(s_num - 1) % len(flow_broll_clips)]
                if flow_broll_clips and s_num % 3 == 0
                else None
            )
            video_source = hf_spk if (hf_spk is not None and hf_spk.is_file()) else flow_clip
            if video_source is not None and video_source.is_file():
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-stream_loop",
                        "-1",
                        "-i",
                        str(video_source),
                        "-t",
                        f"{dur:.3f}",
                        "-vf",
                        f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},setsar=1,format=yuv420p",
                        "-r",
                        str(_FPS),
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "22",
                        "-pix_fmt",
                        "yuv420p",
                        str(out_mp4),
                    ],
                    capture_output=True,
                    check=True,
                )
                actual = round(dur, 3)
                used_wan = video_source == hf_spk
                used_flow = video_source == flow_clip
            else:
                actual = _render_motion_clip(
                    wide_plate=wide_plate,
                    speaker_plate=spk_plate,
                    out_mp4=out_mp4,
                    duration_sec=dur,
                    motion_preset=motion,
                    scene_index=s_num,
                    width=w,
                    height=h,
                    logger=logger,
                )
                used_wan = False
                used_flow = False
            return {
                "kind": kind,
                **meta,
                "wan2_1_used": used_wan,
                "google_flow_used": used_flow,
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

        wan_count = sum(1 for r in rendered if r.get("wan2_1_used"))
        flow_count = sum(1 for r in rendered if r.get("google_flow_used"))
        clip_provider = (
            "wan2_1_zerogpu_plus_flow"
            if wan_count > 0 and flow_count > 0
            else "wan2_1_zerogpu_plus_ffmpeg"
            if wan_count > 0
            else "google_flow_plus_ffmpeg"
            if flow_count > 0
            else "ffmpeg_dynamic_camera_cuts"
        )
        manifest = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": storyboard["topic_title"],
            "clip_provider": clip_provider,
            "wan2_1_clips_count": wan_count,
            "google_flow_clips_count": flow_count,
            "shot_switch_interval_seconds": _SHOT_SWITCH_SECONDS,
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
            f"Rendered {len(lf_clips)} 16:9 clips and {sum(s['clip_count'] for s in shorts_clips)} 9:16 Shorts clips (provider={clip_provider}).",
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
                "clip_provider": clip_provider,
                "wan2_1_clips_count": wan_count,
            },
        )
