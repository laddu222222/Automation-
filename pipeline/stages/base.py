from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import (
    CredentialRequirement,
    EpisodeRunContext,
    StageResult,
)
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore


class PipelineStage(ABC):
    """Contract enforced by all 11 podcast production stages."""

    stage_id: str
    order: int
    name: str
    milestone: str
    description: str
    implemented: bool = False
    credential_requirements: tuple[CredentialRequirement, ...] = ()

    def missing_required_credentials(self) -> list[str]:
        missing: list[str] = []
        for req in self.credential_requirements:
            if req.required and not os.environ.get(req.env_var, "").strip():
                missing.append(req.env_var)
        return missing

    def describe(self) -> dict[str, Any]:
        return {
            "stage_id": self.stage_id,
            "order": self.order,
            "name": self.name,
            "milestone": self.milestone,
            "description": self.description,
            "implemented": self.implemented,
            "credentials": [
                {
                    "env_var": req.env_var,
                    "required": req.required,
                    "paid_api": req.paid_api,
                    "configured": bool(os.environ.get(req.env_var, "").strip()),
                    "description": req.description,
                }
                for req in self.credential_requirements
            ],
        }

    def ensure_ready(self) -> None:
        if not self.implemented:
            raise PermanentStageError(
                f"Stage {self.stage_id} is scaffolded for {self.milestone} and not yet implemented."
            )
        missing = self.missing_required_credentials()
        if missing:
            raise PermanentStageError(
                f"Stage {self.stage_id} missing required secrets: {', '.join(missing)}"
            )

    @abstractmethod
    def execute(
        self,
        ctx: EpisodeRunContext,
        config: PipelineConfig,
        state: CheckpointStateStore,
        logger: PipelineLogger,
    ) -> StageResult:
        """Execute this stage and return a StageResult."""
