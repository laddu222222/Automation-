from __future__ import annotations

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


class VoiceGenerationStage(PipelineStage):
    stage_id = "06_voice_generation"
    order = 6
    name = "Male & Female Voice Generation"
    milestone = "M06"
    description = (
        "Synthesizes distinct male host and female guest neural voices using "
        "free-tier edge-tts by default with exact line timestamps."
    )
    implemented = False
    credential_requirements = (
        CredentialRequirement(
            env_var="ELEVENLABS_API_KEY",
            required=False,
            paid_api=True,
            description="Optional paid TTS key; free-tier edge-tts is configured as default.",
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
