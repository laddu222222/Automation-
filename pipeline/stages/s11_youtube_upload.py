from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class YouTubeUploadStage(PipelineStage):
    stage_id = "11_youtube_upload"
    order = 11
    name = "YouTube Upload (Private Default)"
    milestone = "M09"
    description = (
        "Uploads long-form episode and 2 Shorts to YouTube Data API v3 strictly as "
        "private drafts, prevents duplicate uploads, and updates data/episodes_index.json."
    )
    implemented = False
    credential_requirements = (
        CredentialRequirement(
            env_var="YOUTUBE_CLIENT_ID",
            required=True,
            paid_api=False,
            description="Google Cloud OAuth Client ID with YouTube Data API v3 enabled.",
        ),
        CredentialRequirement(
            env_var="YOUTUBE_CLIENT_SECRET",
            required=True,
            paid_api=False,
            description="Google Cloud OAuth Client Secret.",
        ),
        CredentialRequirement(
            env_var="YOUTUBE_REFRESH_TOKEN",
            required=True,
            paid_api=False,
            description="Stored OAuth refresh token (never logged).",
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
