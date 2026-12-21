from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.core.youtube_client import (
    fetch_channel_profile,
    publish_approved_video,
    resolve_youtube_access_token,
    set_video_thumbnail,
    upload_video_resumable,
)
from pipeline.stages.base import PipelineStage


def _build_short_description(short_item: dict[str, Any], episode_title: str) -> str:
    base_desc = str(short_item.get("description", "")).strip()
    footer = f"\n\nFrom Episode: {episode_title}\n#Shorts #DarkPsychology #SelfImprovement"
    if "#Shorts" in base_desc:
        return base_desc[:5000]
    return f"{base_desc}{footer}"[:5000]


def _resolve_upload_targets(
    config: PipelineConfig,
    run_dir: Path,
    state: CheckpointStateStore,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    script_rel = state.get_stage_outputs("02_script_generation").get("script_file")
    render_rel = state.get_stage_outputs("08_video_rendering").get("render_manifest_file")
    thumb_rel = state.get_stage_outputs("09_thumbnail").get("thumbnail_manifest_file")

    if not script_rel or not render_rel:
        raise PermanentStageError(
            "Rendered video outputs missing. Complete M04–M08 before running M09 YouTube upload."
        )

    script_data = json.loads((config.root_dir / str(script_rel)).read_text(encoding="utf-8"))
    render_manifest = json.loads((config.root_dir / str(render_rel)).read_text(encoding="utf-8"))
    thumb_manifest = (
        json.loads((config.root_dir / str(thumb_rel)).read_text(encoding="utf-8"))
        if thumb_rel and (config.root_dir / str(thumb_rel)).is_file()
        else None
    )
    return script_data, render_manifest, thumb_manifest


def approve_and_publish_episode(
    config: PipelineConfig,
    episode_id: str,
    targets: list[str] | None = None,
) -> dict[str, Any]:
    """Explicitly flips existing private draft videos to public after manual user confirmation."""
    run_dir = config.runs_dir / episode_id
    manifest_path = run_dir / "11_youtube_manifest.json"
    if not manifest_path.is_file():
        raise PermanentStageError(
            f"No YouTube draft manifest found for {episode_id}. Upload private drafts first."
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    script_path = run_dir / "02_script.json"
    if not script_path.is_file():
        raise PermanentStageError(f"Script file missing for {episode_id}.")
    script_data = json.loads(script_path.read_text(encoding="utf-8"))

    access_token, _ = resolve_youtube_access_token()
    allowed_targets = set(targets or ["long_form", "short_1", "short_2"])

    published_records: list[dict[str, Any]] = []
    uploads = manifest.get("uploads") or {}

    if "long_form" in allowed_targets and isinstance(uploads.get("long_form"), dict):
        lf = uploads["long_form"]
        seo = script_data["long_form"]["seo"]
        res = publish_approved_video(
            access_token=access_token,
            video_id=str(lf["video_id"]),
            title=str(seo["title"]),
            description=str(seo["description"]),
            tags=list(seo.get("tags") or []),
        )
        lf["privacy_status"] = res["privacy_status"]
        lf["published_at"] = datetime.now(timezone.utc).isoformat()
        published_records.append({"key": "long_form", **lf})

    shorts_script_map = {
        f"short_{int(s['short_index'])}": s for s in script_data.get("shorts", [])
    }
    for key in ("short_1", "short_2"):
        if key in allowed_targets and isinstance(uploads.get(key), dict):
            item = uploads[key]
            s_script = shorts_script_map.get(key, {})
            res = publish_approved_video(
                access_token=access_token,
                video_id=str(item["video_id"]),
                title=str(s_script.get("title") or item.get("title") or key),
                description=_build_short_description(s_script, script_data["topic_title"]),
                tags=list(s_script.get("tags") or []),
            )
            item["privacy_status"] = res["privacy_status"]
            item["published_at"] = datetime.now(timezone.utc).isoformat()
            published_records.append({"key": key, **item})

    all_public = all(
        isinstance(uploads.get(k), dict) and uploads[k].get("privacy_status") == "public"
        for k in ("long_form", "short_1", "short_2")
        if isinstance(uploads.get(k), dict)
    )
    manifest["approval_status"] = "published" if all_public else "partially_published"
    manifest["approved_at"] = datetime.now(timezone.utc).isoformat()
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
    ledger.upsert_episode(
        {
            "episode_id": episode_id,
            "episode_date": manifest.get("episode_date"),
            "title": manifest.get("topic_title"),
            "youtube_approval_status": manifest["approval_status"],
            "youtube_uploads": uploads,
            "status": "published_public" if all_public else "youtube_draft_uploaded",
        }
    )

    return {
        "episode_id": episode_id,
        "approval_status": manifest["approval_status"],
        "published": published_records,
        "manifest": manifest,
    }


class YouTubeUploadStage(PipelineStage):
    stage_id = "11_youtube_upload"
    order = 11
    name = "YouTube Upload (Private Default)"
    milestone = "M09"
    description = (
        "Uploads long-form episode and 2 Shorts to YouTube Data API v3 strictly as "
        "private drafts, attaches the 1280x720 thumbnail, prevents duplicate uploads, "
        "and records upload IDs in data/episodes_index.json."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="YOUTUBE_CLIENT_ID",
            required=True,
            paid_api=False,
            description="Google Cloud OAuth Client ID with YouTube Data API v3 enabled.",
        ),
        CredentialRequirement(
            env_var="YOUTUBE_CLIENT_SECRET",
            required=True,
            paid_api=False,
            description="Google Cloud OAuth Client Secret (or Google Sign-In in UI).",
        ),
        CredentialRequirement(
            env_var="YOUTUBE_REFRESH_TOKEN",
            required=True,
            paid_api=False,
            description="Stored OAuth refresh token for headless GitHub Actions (never logged).",
        ),
    )

    def missing_required_credentials(self) -> list[str]:
        if os.environ.get("YOUTUBE_ACCESS_TOKEN", "").strip():
            return []
        return super().missing_required_credentials()

    def execute(
        self,
        ctx: EpisodeRunContext,
        config: PipelineConfig,
        state: CheckpointStateStore,
        logger: PipelineLogger,
    ) -> StageResult:
        if not self.implemented:
            raise PermanentStageError(
                f"Stage {self.stage_id} is scaffolded for {self.milestone} and not yet implemented."
            )
        if not ctx.dry_run:
            self.ensure_ready()

        if ctx.allow_public_publish:
            raise PermanentStageError(
                "Direct public upload is blocked. Uploads always default to private and require separate approval."
            )

        run_dir = Path(ctx.run_dir)
        script_data, render_manifest, thumb_manifest = _resolve_upload_targets(
            config=config,
            run_dir=run_dir,
            state=state,
        )

        lf_video_path = config.root_dir / str(render_manifest["long_form"]["video_file"])
        thumb_path = (
            config.root_dir / str(thumb_manifest["thumbnail_file"])
            if thumb_manifest
            else run_dir / "output" / "thumbnail.jpg"
        )
        shorts_render_map = {
            int(s["short_index"]): s for s in render_manifest.get("shorts", [])
        }
        shorts_script_map = {
            int(s["short_index"]): s for s in script_data.get("shorts", [])
        }

        for req_path in [lf_video_path, thumb_path] + [
            config.root_dir / str(shorts_render_map[idx]["video_file"])
            for idx in (1, 2)
            if idx in shorts_render_map
        ]:
            if not req_path.is_file():
                raise PermanentStageError(f"Required render asset missing: {req_path}")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger_data = ledger.load()
        recorded_ids = {str(x) for x in ledger_data.get("uploadedVideoIds", []) if x}
        existing_ep = next(
            (
                ep
                for ep in ledger_data.get("episodes", [])
                if isinstance(ep, dict) and ep.get("episode_id") == ctx.episode_id
            ),
            {},
        )
        existing_uploads: dict[str, Any] = dict(existing_ep.get("youtube_uploads") or {})

        # Dry-run validation mode: verifies assets, metadata limits, and duplicate guards safely
        if ctx.dry_run:
            credentials_ready = False
            channel_info: dict[str, Any] | None = None
            auth_mode = "none"
            try:
                token, auth_mode = resolve_youtube_access_token()
                channel_info = fetch_channel_profile(token)
                credentials_ready = True
            except PermanentStageError:
                credentials_ready = False

            dry_report = {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "dry_run": True,
                "default_privacy": config.youtube_default_privacy,
                "require_manual_approval_before_public": config.require_manual_approval_before_public,
                "credentials_ready": credentials_ready,
                "auth_mode": auth_mode,
                "channel": channel_info,
                "duplicate_guard": {
                    "already_uploaded_keys": [
                        k
                        for k, v in existing_uploads.items()
                        if isinstance(v, dict) and v.get("video_id") in recorded_ids
                    ],
                    "tracked_video_ids_count": len(recorded_ids),
                },
                "validated_assets": {
                    "long_form": {
                        "file": str(lf_video_path.relative_to(config.root_dir)),
                        "size_bytes": lf_video_path.stat().st_size,
                        "title": script_data["long_form"]["seo"]["title"][:100],
                    },
                    "thumbnail": {
                        "file": str(thumb_path.relative_to(config.root_dir)),
                        "size_bytes": thumb_path.stat().st_size,
                        "under_2mb_limit": thumb_path.stat().st_size < 2 * 1024 * 1024,
                    },
                    "shorts": [
                        {
                            "key": f"short_{idx}",
                            "file": str(
                                (config.root_dir / str(shorts_render_map[idx]["video_file"])).relative_to(
                                    config.root_dir
                                )
                            ),
                            "title": shorts_script_map[idx]["title"][:100],
                        }
                        for idx in (1, 2)
                        if idx in shorts_render_map and idx in shorts_script_map
                    ],
                },
            }
            dry_path = run_dir / "11_youtube_dry_run.json"
            dry_path.write_text(json.dumps(dry_report, indent=2) + "\n", encoding="utf-8")
            logger.log(
                "INFO",
                self.stage_id,
                f"Dry-run validated YouTube upload assets (credentials_ready={credentials_ready}, default_privacy={config.youtube_default_privacy}).",
            )
            return StageResult(
                stage_id=self.stage_id,
                milestone=self.milestone,
                status="skipped",
                outputs={
                    "dry_run_report_file": str(dry_path.relative_to(config.root_dir)),
                    "credentials_ready": credentials_ready,
                },
            )

        # Real upload path (strictly private draft default)
        access_token, auth_source = resolve_youtube_access_token()
        channel = fetch_channel_profile(access_token)
        logger.log(
            "INFO",
            self.stage_id,
            f"Authenticated YouTube channel '{channel['title']}' via {auth_source}. Default privacy='private'.",
        )

        uploads_out: dict[str, Any] = dict(existing_uploads)
        newly_uploaded_ids: list[str] = []

        # 1. Long-form 16:9 podcast episode
        existing_lf = uploads_out.get("long_form")
        if isinstance(existing_lf, dict) and existing_lf.get("video_id") in recorded_ids:
            logger.log(
                "INFO",
                self.stage_id,
                f"Skipping duplicate upload for long_form (already recorded video_id={existing_lf['video_id']}).",
            )
        else:
            seo = script_data["long_form"]["seo"]
            try:
                lf_res = upload_video_resumable(
                    access_token=access_token,
                    video_path=lf_video_path,
                    title=str(seo["title"]),
                    description=str(seo["description"]),
                    tags=list(seo.get("tags") or []),
                    privacy_status="private",
                )
                thumb_attached = False
                try:
                    thumb_attached = set_video_thumbnail(access_token, lf_res["video_id"], thumb_path)
                except PermanentStageError as exc:
                    logger.log("WARNING", self.stage_id, f"Thumbnail upload warning: {exc}")

                uploads_out["long_form"] = {
                    "title": str(seo["title"])[:100],
                    "thumbnail_attached": thumb_attached,
                    "uploaded_at": datetime.now(timezone.utc).isoformat(),
                    **lf_res,
                }
                newly_uploaded_ids.append(lf_res["video_id"])
                logger.log(
                    "INFO",
                    self.stage_id,
                    f"Uploaded long_form draft video_id={lf_res['video_id']} (privacy={lf_res['privacy_status']}).",
                )
            except PermanentStageError as exc:
                err_msg = str(exc).lower()
                if any(k in err_msg for k in ("exceeded", "quota", "limit", "upload limit", "exceeded the number")):
                    logger.log(
                        "WARNING",
                        self.stage_id,
                        f"YouTube upload quota/limit reached for long_form: {exc}. Saving as local ready-to-upload draft.",
                    )
                    uploads_out["long_form"] = {
                        "title": str(seo["title"])[:100],
                        "status": "quota_exceeded_local_draft",
                        "error": str(exc),
                        "local_file": str(lf_video_path.relative_to(config.root_dir)),
                    }
                else:
                    raise

        # 2. Two 9:16 Shorts
        for idx in (1, 2):
            key = f"short_{idx}"
            existing_short = uploads_out.get(key)
            if isinstance(existing_short, dict) and existing_short.get("video_id") in recorded_ids:
                logger.log(
                    "INFO",
                    self.stage_id,
                    f"Skipping duplicate upload for {key} (already recorded video_id={existing_short['video_id']}).",
                )
                continue

            if idx not in shorts_render_map or idx not in shorts_script_map:
                continue

            s_render = shorts_render_map[idx]
            s_script = shorts_script_map[idx]
            s_path = config.root_dir / str(s_render["video_file"])
            try:
                s_res = upload_video_resumable(
                    access_token=access_token,
                    video_path=s_path,
                    title=str(s_script["title"]),
                    description=_build_short_description(s_script, script_data["topic_title"]),
                    tags=list(s_script.get("tags") or []),
                    privacy_status="private",
                )
                uploads_out[key] = {
                    "short_index": idx,
                    "title": str(s_script["title"])[:100],
                    "uploaded_at": datetime.now(timezone.utc).isoformat(),
                    **s_res,
                }
                newly_uploaded_ids.append(s_res["video_id"])
                logger.log(
                    "INFO",
                    self.stage_id,
                    f"Uploaded {key} draft video_id={s_res['video_id']} (privacy={s_res['privacy_status']}).",
                )
            except PermanentStageError as exc:
                err_msg = str(exc).lower()
                if any(k in err_msg for k in ("exceeded", "quota", "limit", "upload limit", "exceeded the number")):
                    logger.log(
                        "WARNING",
                        self.stage_id,
                        f"YouTube upload quota/limit reached for {key}: {exc}. Saving as local ready-to-upload draft.",
                    )
                    uploads_out[key] = {
                        "short_index": idx,
                        "title": str(s_script["title"])[:100],
                        "status": "quota_exceeded_local_draft",
                        "error": str(exc),
                        "local_file": str(s_path.relative_to(config.root_dir)),
                    }
                else:
                    raise

        all_ids = sorted(recorded_ids | set(newly_uploaded_ids))
        manifest = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": script_data["topic_title"],
            "channel": channel,
            "default_privacy": "private",
            "approval_status": "awaiting_approval",
            "require_manual_approval_before_public": config.require_manual_approval_before_public,
            "uploads": uploads_out,
        }
        manifest_path = run_dir / "11_youtube_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        ledger_data = ledger.load()
        ledger_data["uploadedVideoIds"] = all_ids
        ledger.save(ledger_data)
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": script_data["topic_title"],
                "youtube_approval_status": "awaiting_approval",
                "youtube_uploads": uploads_out,
                "status": "youtube_draft_uploaded",
            }
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "youtube_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "uploaded_video_ids": newly_uploaded_ids,
                "privacy_status": "private",
                "approval_status": "awaiting_approval",
            },
        )
