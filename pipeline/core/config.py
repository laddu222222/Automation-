from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = ROOT_DIR / "pipeline.config.json"


@dataclass(frozen=True)
class PipelineConfig:
    repo_owner: str
    repo_name: str
    repo_branch: str
    preserve_files: tuple[str, ...]
    tts_provider: str
    video_renderer: str
    lip_sync_provider: str
    youtube_default_privacy: str
    require_manual_approval_before_public: bool
    characters: dict[str, dict[str, str]]
    root_dir: Path

    @property
    def assets_dir(self) -> Path:
        return self.root_dir / "assets" / "characters"

    @property
    def data_dir(self) -> Path:
        return self.root_dir / "data"

    @property
    def runs_dir(self) -> Path:
        return self.root_dir / "runs"


def load_config(config_path: Path | None = None) -> PipelineConfig:
    path = config_path or DEFAULT_CONFIG_PATH
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    repo = raw["repository"]
    defaults = raw["defaults"]
    return PipelineConfig(
        repo_owner=str(repo["owner"]),
        repo_name=str(repo["name"]),
        repo_branch=str(repo["branch"]),
        preserve_files=tuple(str(x) for x in repo.get("preserveFiles", [])),
        tts_provider=str(defaults.get("ttsProvider", "edge-tts")),
        video_renderer=str(defaults.get("videoRenderer", "ffmpeg")),
        lip_sync_provider=str(defaults.get("lipSyncProvider", "none")),
        youtube_default_privacy=str(defaults.get("youtubeDefaultPrivacy", "private")),
        require_manual_approval_before_public=bool(
            defaults.get("requireManualApprovalBeforePublic", True)
        ),
        characters=dict(raw.get("characters", {})),
        root_dir=ROOT_DIR,
    )


def inspect_environment_capabilities(config: PipelineConfig) -> dict[str, Any]:
    """Return non-secret boolean checks for binaries, assets, and configured API env vars."""
    required_assets = ("studio.jpg", "male_host.jpg", "female_guest.jpg")
    assets_status = {
        filename: (config.assets_dir / filename).is_file()
        for filename in required_assets
    }
    return {
        "binaries": {
            "ffmpeg": shutil.which("ffmpeg") is not None,
            "ffprobe": shutil.which("ffprobe") is not None,
            "edge_tts_cli": shutil.which("edge-tts") is not None,
        },
        "reference_assets": assets_status,
        "preserved_repo_files": {
            name: (
                (config.root_dir / name).is_file()
                or (config.root_dir / "synced_repo" / name).is_file()
            )
            for name in config.preserve_files
        },
        "credentials_present": {
            "GEMINI_API_KEY": bool(
                os.environ.get("GEMINI_API_KEY", "").strip()
                or os.environ.get("GEMINI_API_KEY_2", "").strip()
                or os.environ.get("GEMINI_API_KEY_3", "").strip()
            ),
            "GEMINI_API_KEY_2": bool(os.environ.get("GEMINI_API_KEY_2", "").strip()),
            "GEMINI_API_KEY_3": bool(os.environ.get("GEMINI_API_KEY_3", "").strip()),
            "GITHUB_TOKEN": bool(os.environ.get("GITHUB_TOKEN", "").strip()),
            "YOUTUBE_CLIENT_ID": bool(os.environ.get("YOUTUBE_CLIENT_ID", "").strip()),
            "YOUTUBE_CLIENT_SECRET": bool(os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()),
            "YOUTUBE_REFRESH_TOKEN": bool(os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()),
            "VIDEO_GEN_API_KEY": bool(os.environ.get("VIDEO_GEN_API_KEY", "").strip()),
            "LIPSYNC_API_KEY": bool(os.environ.get("LIPSYNC_API_KEY", "").strip()),
            "HF_TOKEN": bool(os.environ.get("HF_TOKEN", "").strip()),
        },
    }
