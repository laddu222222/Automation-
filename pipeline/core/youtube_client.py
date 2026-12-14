from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from pipeline.core.retry import PermanentStageError, TransientStageError

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_UPLOAD_BASE = "https://www.googleapis.com/upload/youtube/v3"
CHUNK_SIZE = 5 * 1024 * 1024  # 5 MB aligned resumable upload chunks


def _parse_http_error(exc: urllib.error.HTTPError) -> tuple[int, str]:
    status = exc.code
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        err = parsed.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or raw)
        else:
            msg = str(parsed.get("error_description") or parsed.get("error") or raw)
        return status, msg[:400]
    except Exception:
        return status, str(exc)[:400]


def _request_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    req = urllib.request.Request(url=url, method=method, headers=headers or {}, data=body)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            if not raw.strip():
                return {}
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise PermanentStageError("Unexpected non-object JSON response from YouTube API.")
            return parsed
    except urllib.error.HTTPError as exc:
        status, msg = _parse_http_error(exc)
        if status in (429, 500, 502, 503, 504):
            raise TransientStageError(f"YouTube API temporary error ({status}): {msg}") from exc
        raise PermanentStageError(f"YouTube API rejected request ({status}): {msg}") from exc
    except urllib.error.URLError as exc:
        raise TransientStageError(f"Network error contacting YouTube API: {exc.reason}") from exc


def resolve_youtube_access_token() -> tuple[str, str]:
    """
    Resolve an OAuth access token without ever logging or writing credentials to disk.
    Priority:
      1. Ephemeral in-memory YOUTUBE_ACCESS_TOKEN passed by authenticated control-plane session.
      2. Refresh-token exchange using YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN.
    Returns (access_token, auth_source).
    """
    ephemeral_token = os.environ.get("YOUTUBE_ACCESS_TOKEN", "").strip()
    if ephemeral_token:
        return ephemeral_token, "client_oauth_bearer"

    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()

    missing = [
        name
        for name, val in (
            ("YOUTUBE_CLIENT_ID", client_id),
            ("YOUTUBE_CLIENT_SECRET", client_secret),
            ("YOUTUBE_REFRESH_TOKEN", refresh_token),
        )
        if not val
    ]
    if missing:
        raise PermanentStageError(
            "YouTube upload credentials unavailable. Sign in with Google in the UI "
            f"or configure {', '.join(missing)} in GitHub Actions Secrets."
        )

    form = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")

    token_data = _request_json(
        OAUTH_TOKEN_URL,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=form,
        timeout=20,
    )
    access_token = str(token_data.get("access_token") or "").strip()
    if not access_token:
        raise PermanentStageError("OAuth token endpoint did not return an access_token.")
    return access_token, "refresh_token_oauth"


def fetch_channel_profile(access_token: str) -> dict[str, Any]:
    url = f"{YOUTUBE_API_BASE}/channels?part=snippet,statistics&mine=true"
    data = _request_json(
        url,
        method="GET",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    items = data.get("items") or []
    if not items:
        raise PermanentStageError(
            "Authenticated Google account has no active YouTube channel."
        )
    ch = items[0]
    snippet = ch.get("snippet") or {}
    stats = ch.get("statistics") or {}
    return {
        "channel_id": str(ch.get("id") or ""),
        "title": str(snippet.get("title") or "YouTube Channel"),
        "custom_url": str(snippet.get("customUrl") or ""),
        "subscriber_count": int(stats.get("subscriberCount") or 0),
        "video_count": int(stats.get("videoCount") or 0),
    }


def upload_video_resumable(
    access_token: str,
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    category_id: str = "22",
    privacy_status: str = "private",
) -> dict[str, Any]:
    if privacy_status != "private":
        raise PermanentStageError(
            f"Security block: Initial uploads must use privacy_status='private', got '{privacy_status}'."
        )
    if not video_path.is_file():
        raise PermanentStageError(f"Video file missing for upload: {video_path}")

    file_size = video_path.stat().st_size
    if file_size <= 0:
        raise PermanentStageError(f"Video file is empty: {video_path}")

    clean_title = " ".join(title.split())[:100]
    clean_tags = [str(t).strip()[:30] for t in tags if str(t).strip()][:30]

    metadata_body = json.dumps(
        {
            "snippet": {
                "title": clean_title,
                "description": description[:5000],
                "tags": clean_tags,
                "categoryId": category_id,
                "defaultLanguage": "en",
                "defaultAudioLanguage": "en",
            },
            "status": {
                "privacyStatus": "private",
                "selfDeclaredMadeForKids": False,
            },
        }
    ).encode("utf-8")

    init_url = (
        f"{YOUTUBE_UPLOAD_BASE}/videos?uploadType=resumable&part=snippet,status"
    )
    init_req = urllib.request.Request(
        url=init_url,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": "video/mp4",
        },
        data=metadata_body,
    )

    try:
        with urllib.request.urlopen(init_req, timeout=30) as resp:
            upload_url = resp.headers.get("Location") or resp.headers.get("location")
    except urllib.error.HTTPError as exc:
        status, msg = _parse_http_error(exc)
        if status in (429, 500, 502, 503, 504):
            raise TransientStageError(f"YouTube upload init failed ({status}): {msg}") from exc
        raise PermanentStageError(f"YouTube upload init rejected ({status}): {msg}") from exc
    except urllib.error.URLError as exc:
        raise TransientStageError(f"Network error starting YouTube upload: {exc.reason}") from exc

    if not upload_url:
        raise PermanentStageError("YouTube resumable upload did not return a Location URL.")

    uploaded_payload: dict[str, Any] | None = None
    with video_path.open("rb") as fh:
        offset = 0
        while offset < file_size:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            end = offset + len(chunk) - 1
            content_range = f"bytes {offset}-{end}/{file_size}"

            for attempt in range(3):
                put_req = urllib.request.Request(
                    url=upload_url,
                    method="PUT",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Length": str(len(chunk)),
                        "Content-Type": "video/mp4",
                        "Content-Range": content_range,
                    },
                    data=chunk,
                )
                try:
                    with urllib.request.urlopen(put_req, timeout=180) as put_resp:
                        raw_body = put_resp.read().decode("utf-8")
                        if raw_body.strip():
                            uploaded_payload = json.loads(raw_body)
                        break
                except urllib.error.HTTPError as exc:
                    if exc.code == 308:
                        # 308 Resume Incomplete -> normal multi-chunk continuation
                        break
                    status, msg = _parse_http_error(exc)
                    if status in (429, 500, 502, 503, 504) and attempt < 2:
                        time.sleep(2.0 * (attempt + 1))
                        continue
                    if status in (429, 500, 502, 503, 504):
                        raise TransientStageError(f"YouTube chunk upload failed ({status}): {msg}") from exc
                    raise PermanentStageError(f"YouTube chunk upload rejected ({status}): {msg}") from exc
                except urllib.error.URLError as exc:
                    if attempt < 2:
                        time.sleep(2.0 * (attempt + 1))
                        continue
                    raise TransientStageError(f"Network error uploading chunk: {exc.reason}") from exc

            offset += len(chunk)

    if not uploaded_payload or not uploaded_payload.get("id"):
        raise PermanentStageError("YouTube upload finished without returning a video ID.")

    video_id = str(uploaded_payload["id"])
    actual_privacy = str(
        (uploaded_payload.get("status") or {}).get("privacyStatus") or "private"
    )
    return {
        "video_id": video_id,
        "privacy_status": actual_privacy,
        "watch_url": f"https://www.youtube.com/watch?v={video_id}",
        "studio_url": f"https://studio.youtube.com/video/{video_id}/edit",
    }


def set_video_thumbnail(access_token: str, video_id: str, thumbnail_path: Path) -> bool:
    if not thumbnail_path.is_file():
        raise PermanentStageError(f"Thumbnail missing: {thumbnail_path}")
    img_bytes = thumbnail_path.read_bytes()
    if len(img_bytes) >= 2 * 1024 * 1024:
        raise PermanentStageError("Thumbnail exceeds YouTube 2 MB limit.")

    url = f"{YOUTUBE_UPLOAD_BASE}/thumbnails/set?videoId={urllib.parse.quote(video_id)}&uploadType=media"
    _request_json(
        url,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "image/jpeg",
            "Content-Length": str(len(img_bytes)),
        },
        body=img_bytes,
        timeout=60,
    )
    return True


def fetch_video_statuses(access_token: str, video_ids: list[str]) -> dict[str, dict[str, Any]]:
    clean_ids = [vid.strip() for vid in video_ids if vid.strip()]
    if not clean_ids:
        return {}
    joined = urllib.parse.quote(",".join(clean_ids))
    url = f"{YOUTUBE_API_BASE}/videos?part=status,snippet&id={joined}"
    data = _request_json(
        url,
        method="GET",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    statuses: dict[str, dict[str, Any]] = {}
    for item in data.get("items") or []:
        vid = str(item.get("id") or "")
        if not vid:
            continue
        st = item.get("status") or {}
        sn = item.get("snippet") or {}
        statuses[vid] = {
            "video_id": vid,
            "privacy_status": str(st.get("privacyStatus") or "unknown"),
            "upload_status": str(st.get("uploadStatus") or "unknown"),
            "title": str(sn.get("title") or ""),
        }
    return statuses


def publish_approved_video(
    access_token: str,
    video_id: str,
    title: str,
    description: str,
    tags: list[str],
    category_id: str = "22",
    publish_at: str | None = None,
) -> dict[str, Any]:
    url = f"{YOUTUBE_API_BASE}/videos?part=snippet,status"
    status_dict: dict[str, Any] = {
        "privacyStatus": "public",
        "selfDeclaredMadeForKids": False,
    }
    if publish_at:
        status_dict["publishAt"] = publish_at
        status_dict["privacyStatus"] = "private"

    payload = json.dumps(
        {
            "id": video_id,
            "snippet": {
                "title": " ".join(title.split())[:100],
                "description": description[:5000],
                "tags": [str(t).strip()[:30] for t in tags if str(t).strip()][:30],
                "categoryId": category_id,
            },
            "status": status_dict,
        }
    ).encode("utf-8")
    resp = _request_json(
        url,
        method="PUT",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        body=payload,
        timeout=30,
    )
    new_status = str((resp.get("status") or {}).get("privacyStatus") or "public")
    return {
        "video_id": str(resp.get("id") or video_id),
        "privacy_status": new_status,
        "watch_url": f"https://www.youtube.com/watch?v={video_id}",
    }


def fetch_video_statistics(access_token: str, video_ids: list[str]) -> dict[str, dict[str, Any]]:
    clean_ids = [vid.strip() for vid in video_ids if vid.strip()]
    if not clean_ids:
        return {}
    joined = urllib.parse.quote(",".join(clean_ids))
    url = f"{YOUTUBE_API_BASE}/videos?part=statistics,snippet,status&id={joined}"
    data = _request_json(
        url,
        method="GET",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    result: dict[str, dict[str, Any]] = {}
    for item in data.get("items") or []:
        vid = str(item.get("id") or "")
        if not vid:
            continue
        stats = item.get("statistics") or {}
        sn = item.get("snippet") or {}
        st = item.get("status") or {}
        result[vid] = {
            "video_id": vid,
            "title": str(sn.get("title") or ""),
            "view_count": int(stats.get("viewCount") or 0),
            "like_count": int(stats.get("likeCount") or 0),
            "comment_count": int(stats.get("commentCount") or 0),
            "privacy_status": str(st.get("privacyStatus") or "unknown"),
        }
    return result
