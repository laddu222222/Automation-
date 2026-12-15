"""Google Flow & Google Drive Asset Synchronization for Unified Podcast Pipeline."""

from __future__ import annotations

import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv"}
AUDIO_EXTS = {".wav", ".mp3", ".ogg", ".m4a", ".flac"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
PROTECTED_CHARACTER_FILES = {"studio.jpg", "male_host.jpg", "female_guest.jpg"}


def _resolve_drive_service() -> Any | None:
    folder_id = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    if not folder_id:
        return None

    access_token = os.environ.get("GOOGLE_DRIVE_ACCESS_TOKEN", "").strip()
    client_id = (
        os.environ.get("GOOGLE_DRIVE_CLIENT_ID")
        or os.environ.get("YOUTUBE_CLIENT_ID")
        or ""
    ).strip()
    client_secret = (
        os.environ.get("GOOGLE_DRIVE_CLIENT_SECRET")
        or os.environ.get("YOUTUBE_CLIENT_SECRET")
        or ""
    ).strip()
    refresh_token = (
        os.environ.get("GOOGLE_DRIVE_REFRESH_TOKEN")
        or os.environ.get("YOUTUBE_REFRESH_TOKEN")
        or os.environ.get("YOUTUBE_TOKEN")
        or ""
    ).strip()

    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
    except ImportError:
        return None

    if access_token:
        creds = Credentials(token=access_token)
    elif client_id and client_secret and refresh_token:
        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=client_id,
            client_secret=client_secret,
            scopes=["https://www.googleapis.com/auth/drive.readonly"],
        )
    else:
        return None

    return build("drive", "v3", credentials=creds, cache_discovery=False)


def sync_google_drive_assets(root_dir: Path = Path(".")) -> dict[str, Any]:
    """Pull video, audio, and visual B-roll assets from GOOGLE_DRIVE_FOLDER_ID if configured."""
    folder_id = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    if not folder_id:
        print("[AssetSync] GOOGLE_DRIVE_FOLDER_ID not set; skipping Google Drive pull.")
        return {"drive_configured": False, "downloaded": [], "skipped": 0}

    service = _resolve_drive_service()
    if service is None:
        print("[AssetSync] Google Drive credentials unavailable; using local/repo assets.")
        return {"drive_configured": False, "downloaded": [], "skipped": 0}

    try:
        from googleapiclient.http import MediaIoBaseDownload
    except ImportError:
        return {"drive_configured": False, "downloaded": [], "skipped": 0}

    flow_dest = root_dir / "raw_flow_videos" / "drive_synced"
    audio_dest = root_dir / "assets" / "drive_audio"
    broll_dest = root_dir / "assets" / "drive_broll"
    for d in (flow_dest, audio_dest, broll_dest):
        d.mkdir(parents=True, exist_ok=True)

    downloaded: list[str] = []
    skipped = 0

    try:
        resp = (
            service.files()
            .list(
                q=f"'{folder_id}' in parents and trashed = false",
                fields="files(id, name, mimeType, size)",
                pageSize=50,
            )
            .execute()
        )
        files = resp.get("files", [])
    except Exception as exc:
        print(f"[AssetSync] Google Drive listing skipped ({exc}); using repo/local assets.")
        return {"drive_configured": True, "error": str(exc), "downloaded": [], "skipped": 0}

    for item in files:
        name = Path(str(item.get("name", ""))).name
        if not name or name.lower() in PROTECTED_CHARACTER_FILES:
            skipped += 1
            continue

        ext = Path(name).suffix.lower()
        if ext in VIDEO_EXTS:
            target = flow_dest / name
        elif ext in AUDIO_EXTS:
            target = audio_dest / name
        elif ext in IMAGE_EXTS:
            target = broll_dest / name
        else:
            skipped += 1
            continue

        if target.is_file() and target.stat().st_size > 1024:
            skipped += 1
            continue

        try:
            request = service.files().get_media(fileId=item["id"])
            buf = io.BytesIO()
            downloader = MediaIoBaseDownload(buf, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()
            target.write_bytes(buf.getvalue())
            downloaded.append(str(target))
            print(f"[AssetSync] Downloaded from Drive -> {target}")
        except Exception as exc:
            print(f"[AssetSync] Failed downloading {name}: {exc}")

    return {"drive_configured": True, "downloaded": downloaded, "skipped": skipped}


def index_flow_assets(root_dir: Path = Path(".")) -> dict[str, Any]:
    """Locate available Google Flow / Drive video clips and write output/flow_assets_manifest.json."""
    raw_root = root_dir / "raw_flow_videos"
    clips: list[Path] = []
    if raw_root.is_dir():
        for ext in ("*.mp4", "*.mov", "*.webm"):
            clips.extend(raw_root.rglob(ext))
    clips = sorted({p for p in clips if p.is_file() and p.stat().st_size > 1024})

    output_dir = root_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    if clips:
        # Point current_run_dir.txt to the newest non-empty folder containing clips
        latest_parent = sorted({c.parent for c in clips}, key=lambda d: d.stat().st_mtime)[-1]
        (output_dir / "current_run_dir.txt").write_text(str(latest_parent), encoding="utf-8")

    manifest = {
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "flow_clips_count": len(clips),
        "flow_clips": [str(c) for c in clips],
    }
    (output_dir / "flow_assets_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[AssetSync] Indexed {len(clips)} Google Flow / Drive clip(s).")
    return manifest


def sync_all_assets(root_dir: Path = Path(".")) -> dict[str, Any]:
    drive_info = sync_google_drive_assets(root_dir)
    flow_info = index_flow_assets(root_dir)
    return {"drive": drive_info, "flow": flow_info}


if __name__ == "__main__":
    sync_all_assets()
