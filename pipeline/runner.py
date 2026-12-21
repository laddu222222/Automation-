from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from typing import Any

from pipeline.core.config import inspect_environment_capabilities, load_config
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext
from pipeline.core.retry import PermanentStageError, run_with_retry
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage
from pipeline.stages.s01_topic_selection import TopicSelectionStage
from pipeline.stages.s02_script_generation import ScriptGenerationStage
from pipeline.stages.s03_storyboard import StoryboardStage
from pipeline.stages.s04_image_generation import ImageGenerationStage
from pipeline.stages.s05_video_clips import VideoClipGenerationStage
from pipeline.stages.s06_voice_generation import VoiceGenerationStage
from pipeline.stages.s07_lip_sync import LipSyncStage
from pipeline.stages.s08_video_rendering import VideoRenderingStage
from pipeline.stages.s09_thumbnail import ThumbnailStage
from pipeline.stages.s10_quality_validation import QualityValidationStage
from pipeline.stages.s11_youtube_upload import YouTubeUploadStage


def build_stage_registry() -> list[PipelineStage]:
    return [
        TopicSelectionStage(),
        ScriptGenerationStage(),
        StoryboardStage(),
        ImageGenerationStage(),
        VideoClipGenerationStage(),
        VoiceGenerationStage(),
        LipSyncStage(),
        VideoRenderingStage(),
        ThumbnailStage(),
        QualityValidationStage(),
        YouTubeUploadStage(),
    ]


def check_architecture() -> dict[str, Any]:
    config = load_config()
    capabilities = inspect_environment_capabilities(config)
    stages = [stage.describe() for stage in build_stage_registry()]
    return {
        "architecture_version": "1.0.0",
        "milestone": "M10",
        "repository": f"{config.repo_owner}/{config.repo_name}",
        "branch": config.repo_branch,
        "defaults": {
            "tts_provider": config.tts_provider,
            "video_renderer": config.video_renderer,
            "lip_sync_provider": config.lip_sync_provider,
            "youtube_default_privacy": config.youtube_default_privacy,
            "require_manual_approval_before_public": config.require_manual_approval_before_public,
        },
        "capabilities": capabilities,
        "stages": stages,
    }


def run_pipeline(
    episode_date: str,
    from_stage: str | None = None,
    stop_after: str | None = None,
    resume: bool = True,
    dry_run: bool = False,
) -> int:
    config = load_config()
    episode_id = f"ep-{episode_date}"
    run_dir = config.runs_dir / episode_id
    state = CheckpointStateStore(run_dir=run_dir, episode_id=episode_id, episode_date=episode_date)
    logger = PipelineLogger(log_file=run_dir / "pipeline.jsonl")
    ctx = EpisodeRunContext(
        episode_id=episode_id,
        episode_date=episode_date,
        run_dir=str(run_dir),
        dry_run=dry_run,
        allow_public_publish=False,
    )

    stages = build_stage_registry()
    started = from_stage is None

    for stage in stages:
        if not started:
            if stage.stage_id == from_stage:
                started = True
            else:
                continue

        if resume and state.is_stage_completed(stage.stage_id):
            logger.log("INFO", stage.stage_id, "Skipping already completed stage from checkpoint.")
        else:
            logger.log("INFO", stage.stage_id, f"Starting stage: {stage.name}")
            try:
                result, _attempts = run_with_retry(
                    lambda s=stage: s.execute(ctx, config, state, logger),
                    max_attempts=3,
                    base_delay_seconds=2.0,
                    on_retry=lambda attempt, exc, delay, s=stage: logger.log(
                        "WARNING",
                        s.stage_id,
                        f"Transient error on attempt {attempt}; retrying in {delay:.1f}s: {exc}",
                    ),
                )
                state.record_stage_result(result)
                logger.log("INFO", stage.stage_id, f"Completed stage with status={result.status}")
            except PermanentStageError as exc:
                logger.log("ERROR", stage.stage_id, str(exc))
                return 2
            except Exception as exc:  # noqa: BLE001
                logger.log("ERROR", stage.stage_id, f"Failed after retries: {exc}")
                return 1

        if stop_after and stage.stage_id == stop_after:
            logger.log("INFO", stage.stage_id, f"Stopping cleanly at requested stop_after={stop_after}.")
            break

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Dark Psychology Podcast Automation Pipeline")
    parser.add_argument(
        "--check-architecture",
        action="store_true",
        help="Validate modular stage registry, reference assets, and non-secret capabilities.",
    )
    parser.add_argument(
        "--episode-date",
        default=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        help="Target episode date (YYYY-MM-DD).",
    )
    parser.add_argument("--from-stage", default=None, help="Resume starting from a specific stage_id.")
    parser.add_argument("--stop-after", default=None, help="Stop cleanly after completing a specific stage_id.")
    parser.add_argument("--no-resume", action="store_true", help="Ignore prior checkpoints.")
    parser.add_argument("--dry-run", action="store_true", help="Run without external publishing.")
    parser.add_argument(
        "--approve-public",
        action="store_true",
        help="Explicitly publish already-uploaded private draft videos for --episode-date to public.",
    )
    parser.add_argument(
        "--targets",
        default="",
        help="Optional comma-separated targets for --approve-public (long_form,short_1,short_2).",
    )
    args = parser.parse_args()

    if args.check_architecture:
        report = check_architecture()
        print(json.dumps(report, indent=2))
        return 0

    if args.approve_public:
        from pipeline.stages.s11_youtube_upload import approve_and_publish_episode

        config = load_config()
        episode_id = f"ep-{args.episode_date}"
        target_list = [t.strip() for t in args.targets.split(",") if t.strip()] or None
        result = approve_and_publish_episode(config, episode_id, target_list)
        print(json.dumps(result, indent=2))
        return 0

    return run_pipeline(
        episode_date=args.episode_date,
        from_stage=args.from_stage,
        stop_after=args.stop_after,
        resume=not args.no_resume,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    raise SystemExit(main())
