from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class QualityValidationStage(PipelineStage):
    stage_id = "10_quality_validation"
    order = 10
    name = "Quality Validation"
    milestone = "M10"
    description = (
        "Verifies audio loudness, duration targets, video stream integrity via ffprobe, "
        "SEO metadata completeness, and duplicate-topic prevention."
    )
    implemented = False
    credential_requirements = ()

    def execute(
        self,
        ctx: EpisodeRunContext,
        config: PipelineConfig,
        state: CheckpointStateStore,
        logger: PipelineLogger,
    ) -> StageResult:
        self.ensure_ready()
        raise NotImplementedError
