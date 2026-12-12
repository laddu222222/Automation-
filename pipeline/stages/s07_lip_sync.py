from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class LipSyncStage(PipelineStage):
    stage_id = "07_lip_sync"
    order = 7
    name = "Lip Synchronization"
    milestone = "M07"
    description = (
        "Applies AI lip sync only when LIPSYNC_API_KEY is configured; otherwise "
        "passes speaker-framed clips directly to ffmpeg composition."
    )
    implemented = False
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
        raise NotImplementedError
