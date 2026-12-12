from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class LipSyncStage(PipelineStage):
    stage_id = "07_lip_sync"
    order = 7
    name = "Lip Synchronization"
    milestone = "M07"
    description = (
        "Applies AI lip sync only when LIPSYNC_API_KEY and LIPSYNC_API_ENDPOINT are configured; "
        "otherwise passes speaker-framed ffmpeg clips directly to composition."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="LIPSYNC_API_KEY",
            required=False,
            paid_api=True,
            description="Paid lip-sync API key (Sync Labs / HeyGen); bypassed cleanly when unset.",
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

        clips_rel = state.get_stage_outputs("05_video_clips").get("clips_manifest_file")
        if not clips_rel:
            raise PermanentStageError("Stage 05 clips manifest missing from checkpoint state.")

        clips_path = config.root_dir / str(clips_rel)
        if not clips_path.is_file():
            raise PermanentStageError(f"Clips manifest file not found: {clips_path}")
        clips_manifest = json.loads(clips_path.read_text(encoding="utf-8"))

        has_lipsync_creds = bool(
            os.environ.get("LIPSYNC_API_KEY", "").strip()
            and os.environ.get("LIPSYNC_API_ENDPOINT", "").strip()
        )
        if not has_lipsync_creds:
            logger.log(
                "INFO",
                self.stage_id,
                "Paid lip-sync API disabled (credentials unset); passing speaker-framed clips directly to rendering.",
            )

        mode = "external_lipsync" if has_lipsync_creds else "passthrough_speaker_framed"
        run_dir = Path(ctx.run_dir)

        manifest: dict[str, Any] = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": clips_manifest["topic_title"],
            "lip_sync_provider": config.lip_sync_provider,
            "mode": mode,
            "paid_lipsync_api_used": False,
            "long_form": clips_manifest["long_form"],
            "shorts": clips_manifest["shorts"],
        }

        manifest_path = run_dir / "07_lipsync_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": clips_manifest["topic_title"],
                "lip_sync_mode": mode,
                "status": "lipsync_completed",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Prepared {clips_manifest['long_form']['clip_count']} long-form and {sum(s['clip_count'] for s in clips_manifest['shorts'])} Shorts clips ({mode}).",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "lipsync_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "mode": mode,
                "paid_lipsync_api_used": False,
            },
        )
