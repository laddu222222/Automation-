from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class ThumbnailStage(PipelineStage):
    stage_id = "09_thumbnail"
    order = 9
    name = "Thumbnail Generation"
    milestone = "M08"
    description = (
        "Builds a 1280x720 high-contrast YouTube thumbnail from the studio/character "
        "references with bold Dark Psychology typography."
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
