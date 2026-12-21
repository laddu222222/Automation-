"""YouTube Data API v3 + YouTube Analytics integration (official REST).

- OAuth2 refresh-token flow for authorized channel access.
- Resumable uploads with idempotency (video id recorded before/after).
- Statistics / analytics reads for the growth engine.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log, audit
from .gemini import ProviderError

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
# Resumable uploads must use the dedicated upload host; posting the init
# request to the normal API host returns HTTP 400 INVALID_ARGUMENT.
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
ANALYTICS = "https://youtubeanalytics.googleapis.com/v2"
UPLOAD_SCOPE_OK = True

_token_cache: dict = {"access_token": None, "expires_at": 0.0}


async def access_token() -> str:
    """Refresh (and cache) the OAuth access token."""
    if _token_cache["access_token"] and time.time() < _token_cache["expires_at"] - 60:
        return _token_cache["access_token"]
    if not (settings.youtube_client_id and settings.youtube_client_secret
            and settings.youtube_refresh_token):
        raise ProviderError("YouTube OAuth not configured", retryable=False)
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(OAUTH_TOKEN_URL, data={
            "client_id": settings.youtube_client_id,
            "client_secret": settings.youtube_client_secret,
            "refresh_token": settings.youtube_refresh_token,
            "grant_type": "refresh_token",
        })
    if r.status_code != 200:
        raise ProviderError(f"YouTube token refresh HTTP {r.status_code}: {r.text[:400]}",
                            retryable=False, status=r.status_code)
    data = r.json()
    _token_cache["access_token"] = data["access_token"]
    _token_cache["expires_at"] = time.time() + int(data.get("expires_in", 3500))
    return data["access_token"]


async def _api(path: str, params: dict, method: str = "GET", json_body: Optional[dict] = None,
               token: Optional[str] = None) -> dict:
    token = token or await access_token()
    url = f"{API}/{path}"
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.request(method, url, params=params, json=json_body,
                                 headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 400:
        raise ProviderError(f"YouTube {path} HTTP {r.status_code}: {r.text[:500]}",
                            retryable=r.status_code in (401, 403, 429, 500, 502, 503, 504),
                            status=r.status_code)
    return r.json()


# ----------------------------- channel -------------------------------
async def channel_statistics() -> dict:
    data = await _api("channels", {"part": "snippet,statistics,contentDetails", "mine": "true"})
    items = data.get("items", [])
    if not items:
        raise ProviderError("no authorized channel found", retryable=False)
    it = items[0]
    return {"channel_id": it["id"],
            "title": it["snippet"].get("title", ""),
            "statistics": it.get("statistics", {}),
            "uploads_playlist": (it.get("contentDetails", {}).get("relatedPlaylists", {}) or {}).get("uploads")}


async def search_videos(query: str, limit: int = 10, order: str = "relevance",
                        region: str = "US", published_after: Optional[str] = None) -> list[dict]:
    params = {"part": "snippet", "type": "video", "q": query,
              "maxResults": min(limit, 50), "order": order, "regionCode": region,
              "relevanceLanguage": "en"}
    if published_after:
        params["publishedAfter"] = published_after
    data = await _api("search", params)
    return [{"video_id": i["id"]["videoId"],
             "title": i["snippet"]["title"],
             "channel": i["snippet"].get("channelTitle", ""),
             "published_at": i["snippet"].get("publishedAt", "")}
            for i in data.get("items", []) if i.get("id", {}).get("videoId")]


async def video_details(video_id: str) -> dict:
    data = await _api("videos", {"part": "snippet,statistics,contentDetails", "id": video_id})
    items = data.get("items", [])
    return items[0] if items else {}


async def most_recent_channel_videos(limit: int = 25) -> list[dict]:
    ch = await channel_statistics()
    pl = ch.get("uploads_playlist")
    if not pl:
        return []
    token = await access_token()
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.get(f"{API}/playlistItems",
                             params={"part": "contentDetails,snippet", "playlistId": pl,
                                     "maxResults": min(limit, 50)},
                             headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 400:
        raise ProviderError(f"playlistItems HTTP {r.status_code}: {r.text[:300]}",
                            retryable=r.status_code in (401, 403, 429))
    return [{"video_id": i["contentDetails"]["videoId"],
             "title": i["snippet"].get("title", ""),
             "published_at": i["snippet"].get("publishedAt", "")}
            for i in r.json().get("items", [])]


# ----------------------------- upload --------------------------------
async def upload_video(file_path: str, title: str, description: str, tags: list[str],
                       category_id: str = "22", privacy: str = "public",
                       made_for_kids: bool = False, playlist_id: Optional[str] = None,
                       thumbnail_path: Optional[str] = None,
                       self_disclosed_ai: bool = True,
                       idempotency_key: Optional[str] = None) -> dict:
    """Resumable upload with duplicate prevention and status verification.

    Returns {"video_id": ..., "status": ...}. Raises on failure - the caller
    (publish stage) records/alerts; never silently succeeds.
    """
    if idempotency_key:
        from .. import db
        existing = db.query_one(
            "SELECT youtube_id FROM videos WHERE idempotency_key=? AND youtube_id IS NOT NULL",
            (idempotency_key,))
        if existing:
            audit("upload_deduped", idempotency_key=idempotency_key,
                  youtube_id=existing["youtube_id"])
            return {"video_id": existing["youtube_id"], "status": "already_uploaded"}

    token = await access_token()
    meta = {
        "snippet": {"title": title[:100], "description": description[:5000],
                    "tags": tags[:500], "categoryId": category_id,
                    "defaultLanguage": "en", "defaultAudioLanguage": "en"},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": made_for_kids,
                   "embeddable": True, "license": "youtube"},
    }
    if self_disclosed_ai:
        # YouTube synthetic-content disclosure (altered/synthetic media).
        meta["status"]["containsSyntheticMedia"] = True

    file_size = Path(file_path).stat().st_size
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(
            f"{UPLOAD_API}/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json; charset=UTF-8",
                     "X-Upload-Content-Length": str(file_size),
                     "X-Upload-Content-Type": "video/mp4"},
            json=meta)
    if r.status_code >= 400:
        raise ProviderError(f"upload init HTTP {r.status_code}: {r.text[:500]}",
                            retryable=r.status_code in (401, 403, 429, 500, 502, 503, 504),
                            status=r.status_code)
    session_url = r.headers.get("location")
    if not session_url:
        raise ProviderError("upload init returned no session URL", retryable=False)

    # single-shot PUT (files here are minutes long; chunked resumable loop below)
    offset = 0
    chunk = 8 * 1024 * 1024
    with open(file_path, "rb") as f:
        while offset < file_size:
            data = f.read(chunk)
            end = offset + len(data) - 1
            async with httpx.AsyncClient(timeout=600) as client:
                pr = await client.put(session_url, content=data,
                                      headers={"Authorization": f"Bearer {token}",
                                               "Content-Range": f"bytes {offset}-{end}/{file_size}"})
            if pr.status_code in (200, 201):
                result = pr.json()
                video_id = result.get("id")
                if not video_id:
                    raise ProviderError(f"upload complete but no id: {pr.text[:300]}",
                                        retryable=False)
                audit("upload_complete", video_id=video_id, title=title,
                      bytes=file_size, idempotency_key=idempotency_key)
                if thumbnail_path and Path(thumbnail_path).exists():
                    try:
                        await set_thumbnail(video_id, thumbnail_path)
                    except ProviderError as e:
                        log.warning("thumbnail set failed (non-fatal): %s", e)
                if playlist_id:
                    try:
                        await add_to_playlist(video_id, playlist_id)
                    except ProviderError as e:
                        log.warning("playlist add failed (non-fatal): %s", e)
                return {"video_id": video_id, "status": "uploaded"}
            if pr.status_code == 308:
                offset = end + 1
                continue
            raise ProviderError(f"upload chunk HTTP {pr.status_code}: {pr.text[:500]}",
                                retryable=pr.status_code in (401, 403, 429, 500, 502, 503, 504),
                                status=pr.status_code)
    raise ProviderError("upload loop ended unexpectedly", retryable=True)


async def verify_upload(video_id: str) -> dict:
    """Confirm the video exists and is listed (upload status verification)."""
    details = await video_details(video_id)
    status = ((details.get("status") or {}).get("uploadStatus"))
    return {"video_id": video_id, "upload_status": status or "unknown",
            "privacy": ((details.get("status") or {}).get("privacyStatus")),
            "ok": status in ("processed", "uploaded", "succeeded") or bool(details)}


async def set_thumbnail(video_id: str, path: str) -> None:
    token = await access_token()
    import mimetypes
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    body = Path(path).read_bytes()
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(
            # Binary uploads (like resumable video upload) require the upload host.
            f"{UPLOAD_API}/thumbnails/set", params={"videoId": video_id},
            headers={"Authorization": f"Bearer {token}", "Content-Type": mime,
                     "Content-Length": str(len(body))},
            content=body)
    if r.status_code >= 400:
        raise ProviderError(f"thumbnail HTTP {r.status_code}: {r.text[:400]}",
                            retryable=r.status_code in (429, 500, 503), status=r.status_code)


async def add_to_playlist(video_id: str, playlist_id: str) -> None:
    await _api("playlistItems", {"part": "snippet"}, method="POST", json_body={
        "snippet": {"playlistId": playlist_id,
                    "resourceId": {"kind": "youtube#video", "videoId": video_id}}})


async def ensure_playlist(title: str, description: str = "") -> Optional[str]:
    """Find-or-create the channel playlist. Returns playlist id or None."""
    try:
        token = await access_token()
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.get(f"{API}/playlists",
                                 params={"part": "snippet", "mine": "true", "maxResults": 50},
                                 headers={"Authorization": f"Bearer {token}"})
        if r.status_code >= 400:
            return None
        for p in r.json().get("items", []):
            if p["snippet"]["title"] == title:
                return p["id"]
        async with httpx.AsyncClient(timeout=60) as client:
            c = await client.post(f"{API}/playlists", params={"part": "snippet,status"},
                                  headers={"Authorization": f"Bearer {token}",
                                           "Content-Type": "application/json"},
                                  json={"snippet": {"title": title, "description": description},
                                        "status": {"privacyStatus": "public"}})
        if c.status_code < 400:
            return c.json().get("id")
    except Exception as e:  # noqa: BLE001 - playlist is best-effort
        log.warning("ensure_playlist failed: %s", e)
    return None


# ---------------------------- comments ------------------------------
async def comment_threads(video_id: str, limit: int = 25) -> list[dict]:
    """Read public comment threads for one video (read-only).

    Used by the Comments Manager agent to triage sentiment/moderation.
    Nothing is posted automatically.
    """
    data = await _api("commentThreads", {
        "part": "snippet,replies", "videoId": video_id,
        "maxResults": min(limit, 100), "order": "relevance",
        "textFormat": "plainText"})
    out = []
    for item in data.get("items", []):
        sn = item.get("snippet", {}).get("topLevelComment", {}).get("snippet", {})
        out.append({
            "comment_id": item.get("id"),
            "author": sn.get("authorDisplayName", ""),
            "text": (sn.get("textDisplay") or "")[:1200],
            "likes": int(sn.get("likeCount", 0)),
            "published_at": sn.get("publishedAt", ""),
            "reply_count": int(item.get("snippet", {}).get("totalReplyCount", 0)),
        })
    return out


# ---------------------------- analytics ------------------------------
async def analytics_report(metrics: str, dimensions: str = "", start_date: str = "",
                           end_date: str = "", filters: str = "") -> dict:
    token = await access_token()
    params = {"ids": "channel==MINE", "metrics": metrics, "startDate": start_date,
              "endDate": end_date}
    if dimensions:
        params["dimensions"] = dimensions
    if filters:
        params["filters"] = filters
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.get(f"{ANALYTICS}/reports", params=params,
                             headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 400:
        raise ProviderError(f"analytics HTTP {r.status_code}: {r.text[:500]}",
                            retryable=r.status_code in (401, 403, 429, 503),
                            status=r.status_code)
    data = r.json()
    cols = [c.get("name") for c in data.get("columnHeaders", [])]
    return {"columns": cols, "rows": data.get("rows", [])}


async def health() -> dict:
    if not (settings.youtube_client_id and settings.youtube_refresh_token):
        return {"provider": "youtube", "ok": False, "detail": "OAuth not configured"}
    try:
        ch = await channel_statistics()
        return {"provider": "youtube", "ok": True,
                "detail": f"connected: {ch.get('title', '')}"}
    except Exception as e:  # noqa: BLE001
        return {"provider": "youtube", "ok": False, "detail": str(e)[:300]}
