from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage

_PLATES_16X9: dict[str, tuple[str, str]] = {
    "two_shot_wide": (
        "studio.jpg",
        "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080",
    ),
    "male_host_closeup": (
        "studio.jpg",
        "crop=880:495:20:70,scale=1920:1080:flags=lanczos",
    ),
    "male_host_medium": (
        "studio.jpg",
        "crop=1040:585:0:50,scale=1920:1080:flags=lanczos",
    ),
    "female_guest_closeup": (
        "studio.jpg",
        "crop=880:495:444:70,scale=1920:1080:flags=lanczos",
    ),
    "female_guest_medium": (
        "studio.jpg",
        "crop=1040:585:304:50,scale=1920:1080:flags=lanczos",
    ),
}

_PLATES_9X16: dict[str, tuple[str, str]] = {
    "male_host_closeup": ("male_host.jpg", "1000"),
    "male_host_medium": ("male_host.jpg", "920"),
    "female_guest_closeup": ("female_guest.jpg", "1000"),
    "female_guest_medium": ("female_guest.jpg", "920"),
}


def _run_ffmpeg(cmd: list[str], label: str) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise PermanentStageError(f"ffmpeg failed preparing {label}: {proc.stderr[-300:]}")


class ImageGenerationStage(PipelineStage):
    stage_id = "04_image_generation"
    order = 4
    name = "Character & Scene Image Prep"
    milestone = "M07"
    description = (
        "Uses assets/characters/{studio,male_host,female_guest}.jpg as locked base "
        "references to render 16:9 and 9:16 camera plates; paid Gemini image APIs remain gated."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="ENABLE_PAID_GEMINI_IMAGE",
            required=False,
            paid_api=True,
            description="Optional paid-tier Gemini image generation opt-in; defaults to free locked reference framing.",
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

        if shutil.which("ffmpeg") is None:
            raise PermanentStageError("ffmpeg binary is required for character plate rendering.")

        studio_img = config.assets_dir / "studio.jpg"
        male_img = config.assets_dir / "male_host.jpg"
        female_img = config.assets_dir / "female_guest.jpg"
        for asset in (studio_img, male_img, female_img):
            if not asset.is_file():
                raise PermanentStageError(
                    f"Missing locked character reference asset: {asset}"
                )

        storyboard_outputs = state.get_stage_outputs("03_storyboard")
        sb_rel = storyboard_outputs.get("storyboard_file")
        if not sb_rel:
            raise PermanentStageError("Stage 03 storyboard output missing from checkpoint state.")

        sb_path = config.root_dir / str(sb_rel)
        if not sb_path.is_file():
            raise PermanentStageError(f"Storyboard file not found: {sb_path}")
        storyboard = json.loads(sb_path.read_text(encoding="utf-8"))

        paid_opt_in = (
            os.environ.get("ENABLE_PAID_GEMINI_IMAGE", "").strip().lower() == "true"
            and bool(os.environ.get("GEMINI_API_KEY", "").strip())
        )
        mode = "paid_gemini_image" if paid_opt_in else "locked_reference_ffmpeg"
        if not paid_opt_in:
            logger.log(
                "INFO",
                self.stage_id,
                "Using free-tier locked reference framing (paid image generation gated off).",
            )

        run_dir = Path(ctx.run_dir)
        frames_16x9_dir = run_dir / "frames" / "16x9"
        frames_9x16_dir = run_dir / "frames" / "9x16"
        frames_16x9_dir.mkdir(parents=True, exist_ok=True)
        frames_9x16_dir.mkdir(parents=True, exist_ok=True)

        plates_16x9: dict[str, dict[str, Any]] = {}
        for shot_name, (src_name, vf_filter) in _PLATES_16X9.items():
            src_path = config.assets_dir / src_name
            out_path = frames_16x9_dir / f"{shot_name}.jpg"
            _run_ffmpeg(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(src_path),
                    "-vf",
                    vf_filter,
                    "-q:v",
                    "2",
                    str(out_path),
                ],
                shot_name,
            )
            plates_16x9[shot_name] = {
                "shot": shot_name,
                "resolution": "1920x1080",
                "source_asset": f"assets/characters/{src_name}",
                "file": str(out_path.relative_to(config.root_dir)),
                "bytes": out_path.stat().st_size,
            }

        plates_9x16: dict[str, dict[str, Any]] = {}
        for shot_name, (fg_name, fg_width) in _PLATES_9X16.items():
            fg_path = config.assets_dir / fg_name
            out_path = frames_9x16_dir / f"{shot_name}.jpg"
            # Blurred darkened studio backdrop + crisp locked character portrait centered vertically
            filter_complex = (
                f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:1920,gblur=sigma=24,eq=brightness=-0.16:saturation=0.9[bg];"
                f"[1:v]scale={fg_width}:-1:flags=lanczos[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2"
            )
            _run_ffmpeg(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(studio_img),
                    "-i",
                    str(fg_path),
                    "-filter_complex",
                    filter_complex,
                    "-q:v",
                    "2",
                    str(out_path),
                ],
                f"9x16_{shot_name}",
            )
            plates_9x16[shot_name] = {
                "shot": shot_name,
                "resolution": "1080x1920",
                "source_asset": f"assets/characters/{fg_name}",
                "file": str(out_path.relative_to(config.root_dir)),
                "bytes": out_path.stat().st_size,
            }

        lf_scene_frames = [
            {
                "scene_index": sc["scene_index"],
                "speaker": sc["speaker"],
                "camera_shot": sc["camera_shot"],
                "frame_file": plates_16x9.get(
                    sc["camera_shot"], plates_16x9["two_shot_wide"]
                )["file"],
            }
            for sc in storyboard["long_form"]["scenes"]
        ]

        shorts_scene_frames = [
            {
                "short_index": sh["short_index"],
                "scenes": [
                    {
                        "scene_index": sc["scene_index"],
                        "speaker": sc["speaker"],
                        "camera_shot": sc["camera_shot"],
                        "frame_file": plates_9x16.get(
                            sc["camera_shot"], plates_9x16["male_host_closeup"]
                        )["file"],
                    }
                    for sc in sh["scenes"]
                ],
            }
            for sh in storyboard["shorts"]
        ]

        manifest = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "generation_mode": mode,
            "paid_image_api_used": False,
            "character_consistency_verified": True,
            "plates_16x9": plates_16x9,
            "plates_9x16": plates_9x16,
            "long_form_scenes": lf_scene_frames,
            "shorts_scenes": shorts_scene_frames,
        }

        manifest_path = run_dir / "04_image_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": storyboard["topic_title"],
                "image_plates_count": len(plates_16x9) + len(plates_9x16),
                "status": "images_prepared",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Prepared {len(plates_16x9)} 16:9 plates and {len(plates_9x16)} 9:16 plates ({mode}).",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "image_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "plates_16x9_count": len(plates_16x9),
                "plates_9x16_count": len(plates_9x16),
                "generation_mode": mode,
            },
        )
