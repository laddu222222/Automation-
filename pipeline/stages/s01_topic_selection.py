from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.gemini_client import generate_structured_json
from pipeline.core.ledger import EpisodeLedger, compute_topic_hash
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage

_TOPIC_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "candidates": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "sub_niche": {"type": "STRING"},
                    "hook_angle": {"type": "STRING"},
                    "core_thesis": {"type": "STRING"},
                    "psychological_concepts": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "self_improvement_takeaways": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "shorts_angles": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "seo_primary_keyword": {"type": "STRING"},
                },
                "required": [
                    "title",
                    "sub_niche",
                    "hook_angle",
                    "core_thesis",
                    "psychological_concepts",
                    "self_improvement_takeaways",
                    "shorts_angles",
                    "seo_primary_keyword",
                ],
            },
        }
    },
    "required": ["candidates"],
}


class TopicSelectionStage(PipelineStage):
    stage_id = "01_topic_selection"
    order = 1
    name = "Topic Selection"
    milestone = "M04"
    description = (
        "Selects a fresh Dark Psychology + Self-Improvement topic for a global "
        "English audience while checking data/episodes_index.json to block duplicates."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="GEMINI_API_KEY",
            required=True,
            paid_api=False,
            description="Gemini API key for original topic ideation and angle scoring.",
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

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        previous_titles = ledger.list_previous_titles()
        history_block = (
            "\n".join(f"- {t}" for t in previous_titles[-40:])
            if previous_titles
            else "- (No prior episodes yet)"
        )

        system_instruction = (
            "You are the executive producer of a globally appealing English-language "
            "Dark Psychology and Self-Improvement video podcast. Your topics uncover "
            "subtle social dynamics, cognitive biases, persuasion tactics, emotional "
            "boundaries, and practical self-mastery. Keep every topic ethical, "
            "empowering, psychologically grounded, and non-harmful."
        )

        prompt = (
            f"Episode Date: {ctx.episode_date}\n"
            f"Episode ID: {ctx.episode_id}\n\n"
            "Previously published or scheduled episode titles (MUST NOT repeat or closely overlap):\n"
            f"{history_block}\n\n"
            "Propose 5 distinct, high-retention podcast topic candidates in the Dark Psychology + "
            "Self-Improvement niche for an international English audience.\n"
            "Requirements for each candidate:\n"
            "1. Compelling title under 75 characters with strong curiosity and practical value.\n"
            "2. Clear hook_angle explaining the human behavior pattern people miss daily.\n"
            "3. 3–4 psychological_concepts (real biases, manipulation defenses, framing effects, etc.).\n"
            "4. 3 actionable self_improvement_takeaways listeners can apply immediately.\n"
            "5. Exactly 2 punchy shorts_angles suitable for 45-second YouTube Shorts.\n"
            "6. One high-intent seo_primary_keyword."
        )

        logger.log("INFO", self.stage_id, "Requesting 5 fresh topic candidates from Gemini.")
        raw = generate_structured_json(
            prompt=prompt,
            response_schema=_TOPIC_RESPONSE_SCHEMA,
            system_instruction=system_instruction,
        )

        candidates = raw.get("candidates") or []
        if not isinstance(candidates, list) or not candidates:
            raise PermanentStageError("Gemini returned zero topic candidates.")

        selected: dict[str, Any] | None = None
        rejected_reasons: list[str] = []

        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            title = str(candidate.get("title", "")).strip()
            if not title:
                continue
            is_dup, reason = ledger.is_duplicate_topic(title)
            if is_dup:
                rejected_reasons.append(f"Rejected '{title}': {reason}")
                continue
            selected = candidate
            break

        if selected is None:
            raise PermanentStageError(
                "All generated topic candidates conflicted with prior episodes: "
                + "; ".join(rejected_reasons)
            )

        topic_title = str(selected["title"]).strip()
        topic_hash = compute_topic_hash(topic_title)
        shorts_angles = [str(x).strip() for x in (selected.get("shorts_angles") or []) if str(x).strip()]
        while len(shorts_angles) < 2:
            shorts_angles.append(f"Quick breakdown: {topic_title} ({len(shorts_angles) + 1})")

        topic_payload: dict[str, Any] = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_hash": topic_hash,
            "title": topic_title,
            "sub_niche": str(selected.get("sub_niche", "Dark Psychology & Self-Improvement")).strip(),
            "hook_angle": str(selected.get("hook_angle", "")).strip(),
            "core_thesis": str(selected.get("core_thesis", "")).strip(),
            "psychological_concepts": [
                str(x).strip() for x in (selected.get("psychological_concepts") or []) if str(x).strip()
            ],
            "self_improvement_takeaways": [
                str(x).strip() for x in (selected.get("self_improvement_takeaways") or []) if str(x).strip()
            ],
            "shorts_angles": shorts_angles[:2],
            "seo_primary_keyword": str(selected.get("seo_primary_keyword", "")).strip(),
            "rejected_duplicates": rejected_reasons,
            "candidate_count_evaluated": len(candidates),
        }

        out_path = Path(ctx.run_dir) / "01_topic.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(topic_payload, indent=2) + "\n", encoding="utf-8")

        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": topic_title,
                "topic_hash": topic_hash,
                "status": "topic_selected",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Selected non-duplicate topic '{topic_title}' (hash={topic_hash}).",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "topic_file": str(out_path.relative_to(config.root_dir)),
                "topic_hash": topic_hash,
                "title": topic_title,
                "shorts_angles": topic_payload["shorts_angles"],
            },
        )
