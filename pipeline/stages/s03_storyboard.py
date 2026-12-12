from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class StoryboardStage(PipelineStage):
    stage_id = "03_storyboard"
    order = 3
    name = "Storyboard Creation"
    milestone = "M05"
    description = (
        "Builds beat-by-beat camera framing, speaker cues, and visual prompts "
        "locked to the male host and female guest studio reference traits."
    )
    implemented = False
    credential_requirements = (
        CredentialRequirement(
            env_var="GEMINI_API_KEY",
            required=True,
            paid_api=False,
            description="Gemini API key for structured storyboard planning.",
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
