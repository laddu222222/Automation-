"""Stage 5: Automatic YouTube Upload via YouTube Data API v3 (Episode + #Shorts)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload


def _build_youtube_client() -> Any:
    client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN") or os.environ.get("YOUTUBE_TOKEN")

    if not all([client_id, client_secret, refresh_token]):
        raise RuntimeError(
            "Missing YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, or YOUTUBE_REFRESH_TOKEN."
        )

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    return build("youtube", "v3", credentials=creds)


def _resumable_insert(
    youtube: Any,
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    privacy_status: str = "public",
) -> str:
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:30],
            "categoryId": "22",
        },
        "status": {"privacyStatus": privacy_status},
    }
    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()

    return str(response["id"])


def upload_to_youtube(
    video_path: Path = Path("output/final_podcast_episode.mp4"),
    short_path: Path = Path("output/final_short.mp4"),
    metadata_path: Path = Path("output/metadata.json"),
) -> dict[str, str]:
    """Upload final_podcast_episode.mp4 (and final_short.mp4 if present) to YouTube."""
    resolved_main = video_path
    if not resolved_main.exists() or resolved_main.stat().st_size == 0:
        legacy_path = Path("output/final_edited_video.mp4")
        if legacy_path.exists() and legacy_path.stat().st_size > 0:
            resolved_main = legacy_path
        else:
            raise RuntimeError(f"Video file missing or empty: {video_path}")

    meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    privacy = os.environ.get("YOUTUBE_PRIVACY_STATUS", "public").strip() or "public"
    youtube = _build_youtube_client()

    main_id = _resumable_insert(
        youtube=youtube,
        video_path=resolved_main,
        title=str(meta.get("title", "Dark Psychology Podcast")),
        description=str(meta.get("description", "")),
        tags=list(meta.get("tags", [])),
        privacy_status=privacy,
    )
    print(f"[Stage 5] Uploaded Main Episode to YouTube: https://youtu.be/{main_id}")

    results: dict[str, str] = {"main_video_id": main_id}

    if short_path.exists() and short_path.stat().st_size > 0:
        short_title = str(meta.get("short_title") or meta.get("title", "Dark Psychology")).strip()
        if "#shorts" not in short_title.lower():
            short_title = f"{short_title[:85]} #Shorts".strip()

        short_desc = str(meta.get("short_description") or meta.get("description", "")).strip()
        if "#shorts" not in short_desc.lower():
            short_desc = f"{short_desc}\n\n#Shorts #DarkPsychology".strip()

        short_tags = list(dict.fromkeys([*list(meta.get("tags", [])), "Shorts", "DarkPsychology"]))
        short_id = _resumable_insert(
            youtube=youtube,
            video_path=short_path,
            title=short_title,
            description=short_desc,
            tags=short_tags,
            privacy_status=privacy,
        )
        results["short_video_id"] = short_id
        print(f"[Stage 5] Uploaded YouTube Short to YouTube: https://youtu.be/{short_id}")

    return results


if __name__ == "__main__":
    upload_to_youtube()
