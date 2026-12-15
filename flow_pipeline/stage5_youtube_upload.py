"""Stage 5: Automatic YouTube Upload via YouTube Data API v3."""

import json
import os
from pathlib import Path
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload


def upload_to_youtube(
    video_path: Path = Path("output/final_edited_video.mp4"),
    metadata_path: Path = Path("output/metadata.json"),
) -> str:
    """Upload final_edited_video.mp4 to YouTube using OAuth credentials."""
    if not video_path.exists() or video_path.stat().st_size == 0:
        raise RuntimeError(f"Video file missing or empty: {video_path}")

    meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN") or os.environ.get("YOUTUBE_TOKEN")

    if not all([client_id, client_secret, refresh_token]):
        raise RuntimeError("Missing YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, or YOUTUBE_REFRESH_TOKEN.")

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": meta["title"][:100],
            "description": meta["description"],
            "tags": meta.get("tags", []),
            "categoryId": "22",
        },
        "status": {"privacyStatus": "public"},
    }
    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()

    video_id = response["id"]
    print(f"[Stage 5] Uploaded to YouTube: https://youtu.be/{video_id}")
    return video_id


if __name__ == "__main__":
    upload_to_youtube()
