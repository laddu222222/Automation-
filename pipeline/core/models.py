from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

StageStatus = Literal["pending", "running", "completed", "failed", "skipped"]


@dataclass(frozen=True)
class CredentialRequirement:
    env_var: str
    required: bool
    paid_api: bool
    description: str


@dataclass
class StageResult:
    stage_id: str
    milestone: str
    status: StageStatus
    outputs: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    attempts: int = 1


@dataclass
class EpisodeRunContext:
    episode_id: str
    episode_date: str
    run_dir: str
    dry_run: bool = False
    allow_public_publish: bool = False
