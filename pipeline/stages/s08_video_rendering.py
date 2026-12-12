from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class VideoRenderingStage(PipelineStage):
    stage_id = "08_video_rendering"
    order = 8
    name = "Video Editing & Rendering"
    milestone = "M08"
    description = (
        "Renders 16:9 1080p podcast video (8–10 min) and two 9:16 1080x1920 Shorts "
        "with burned captions and studio framing using ffmpeg."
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
