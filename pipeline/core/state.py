from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pipeline.core.models import StageResult


class CheckpointStateStore:
    """Persists per-episode stage checkpoints so failed runs resume without regenerating outputs."""

    def __init__(self, run_dir: Path, episode_id: str, episode_date: str) -> None:
        self.run_dir = run_dir
        self.episode_id = episode_id
        self.episode_date = episode_date
        self.state_file = self.run_dir / "state.json"
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[str, Any]:
        if not self.state_file.is_file():
            return {
                "episode_id": self.episode_id,
                "episode_date": self.episode_date,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "stages": {},
            }
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def save(self, state: dict[str, Any]) -> None:
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        tmp_path = self.state_file.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        tmp_path.replace(self.state_file)

    def is_stage_completed(self, stage_id: str) -> bool:
        state = self.load()
        stage_data = state.get("stages", {}).get(stage_id)
        return bool(stage_data and stage_data.get("status") == "completed")

    def get_stage_outputs(self, stage_id: str) -> dict[str, Any]:
        state = self.load()
        stage_data = state.get("stages", {}).get(stage_id, {})
        return dict(stage_data.get("outputs", {}))

    def record_stage_result(self, result: StageResult) -> None:
        state = self.load()
        stages = state.setdefault("stages", {})
        stages[result.stage_id] = {
            **asdict(result),
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        self.save(state)
