from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class VideoClipGenerationStage(PipelineStage):
    stage_id = "05_video_clips"
    order = 5
    name = "Animated Video Clip Generation"
    milestone = "M07"
    description = (
        "Calls external AI video APIs only when VIDEO_GEN_API_KEY is configured; "
        "otherwise generates smooth ffmpeg Ken Burns and speaker-cut clips at zero cost."
    )
    implemented = False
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
        raise NotImplementedError
