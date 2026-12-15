"""Stage 5: Private-by-Default YouTube Upload via YouTube Data API v3."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def _get_youtube_client():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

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
        scopes=["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"],
    )
    return build("youtube", "v3", credentials=creds)


def verify_video_privacy(youtube, video_id: str, expected_privacy: str = "private") -> str:
    """Verify uploaded video's privacyStatus via YouTube API."""
    resp = youtube.videos().list(part="status", id=video_id).execute()
    items = resp.get("items", [])
    if not items:
        raise RuntimeError(f"CRITICAL: Could not verify privacy for video {video_id} (not found).")
    actual = items[0].get("status", {}).get("privacyStatus")
    if actual != expected_privacy:
        raise RuntimeError(
            f"CRITICAL: Video {video_id} privacyStatus is '{actual}', expected '{expected_privacy}'!"
        )
    return actual


def upload_to_youtube(
    video_path: Path = Path("output/final_edited_video.mp4"),
    metadata_path: Path = Path("output/metadata.json"),
    receipt_path: Path = Path("output/youtube_upload_receipt.json"),
    privacy_status: str = "private",
    youtube_client=None,
) -> str:
    """Upload final_edited_video.mp4 to YouTube as PRIVATE and verify privacy."""
    if privacy_status != "private":
        raise RuntimeError(
            f"Blocked unapproved '{privacy_status}' upload. Automated uploads must be 'private'."
        )

    if not video_path.exists() or video_path.stat().st_size == 0:
        raise RuntimeError(f"Video file missing or empty: {video_path}")

    meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    file_size = video_path.stat().st_size

    # Duplicate-upload prevention
    if receipt_path.is_file():
        existing = json.loads(receipt_path.read_text(encoding="utf-8"))
        if existing.get("title") == meta["title"] and existing.get("file_size") == file_size:
            print(f"[Stage 5] Duplicate upload prevented. Already uploaded: {existing.get('video_id')}")
            return existing["video_id"]

    youtube = youtube_client or _get_youtube_client()

    body = {
        "snippet": {
            "title": meta["title"][:100],
            "description": meta["description"],
            "tags": meta.get("tags", []),
            "categoryId": "22",
        },
        "status": {"privacyStatus": "private"},
    }
    if youtube_client is None:
        from googleapiclient.http import MediaFileUpload
        media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True)
    else:
        media = str(video_path)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()

    video_id = response["id"]
    verified_privacy = verify_video_privacy(youtube, video_id, expected_privacy="private")

    receipt = {
        "video_id": video_id,
        "title": meta["title"],
        "file_size": file_size,
        "privacy_status": verified_privacy,
        "uploaded_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(f"[Stage 5] Uploaded to YouTube (privacy={verified_privacy}): https://youtu.be/{video_id}")
    return video_id


def approve_and_publish_video(
    video_id: str,
    explicit_user_approval: bool = False,
    youtube_client=None,
) -> str:
    """Separate explicit approval path to make a private video public."""
    if not explicit_user_approval:
        raise RuntimeError("Public publishing blocked: explicit_user_approval=True is required.")
    youtube = youtube_client or _get_youtube_client()
    youtube.videos().update(
        part="status",
        body={"id": video_id, "status": {"privacyStatus": "public"}},
    ).execute()
    return verify_video_privacy(youtube, video_id, expected_privacy="public")


if __name__ == "__main__":
    upload_to_youtube()
