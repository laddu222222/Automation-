from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class ScriptGenerationStage(PipelineStage):
    stage_id = "02_script_generation"
    order = 2
    name = "Script Generation"
    milestone = "M04"
    description = (
        "Generates an 8–10 minute male/female podcast script, two 45–60s Shorts "
        "scripts, and SEO titles, descriptions, and tags."
    )
    implemented = False
    credential_requirements = (
        CredentialRequirement(
            env_var="GEMINI_API_KEY",
            required=True,
            paid_api=False,
            description="Gemini API key for dialogue scripting and YouTube SEO metadata.",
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
