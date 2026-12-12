from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class TopicSelectionStage(PipelineStage):
    stage_id = "01_topic_selection"
    order = 1
    name = "Topic Selection"
    milestone = "M04"
    description = (
        "Selects a fresh Dark Psychology + Self-Improvement topic for a global "
        "English audience while checking data/episodes_index.json to block duplicates."
    )
    implemented = False
    credential_requirements = (
        CredentialRequirement(
            env_var="GEMINI_API_KEY",
            required=True,
            paid_api=False,
            description="Gemini API key for original topic ideation and angle scoring.",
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
