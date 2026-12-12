from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class ImageGenerationStage(PipelineStage):
    stage_id = "04_image_generation"
    order = 4
    name = "Character & Scene Image Prep"
    milestone = "M07"
    description = (
        "Uses assets/characters/{studio,male_host,female_guest}.jpg as locked base "
        "references and optionally generates scene B-roll when Gemini image access is enabled."
    )
    implemented = False
    credential_requirements = (
        CredentialRequirement(
            env_var="GEMINI_API_KEY",
            required=False,
            paid_api=True,
            description="Optional paid-tier Gemini image generation; falls back to locked reference studio/character crops.",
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
