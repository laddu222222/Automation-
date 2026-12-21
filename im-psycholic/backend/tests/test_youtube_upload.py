"""YouTube upload wiring - no network, no real credentials."""
import asyncio

import pytest

from app.providers import youtube as yt


def test_upload_init_uses_dedicated_upload_host(monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 128)
    seen = {}

    class FakeResponse:
        status_code = 400
        text = '{"error":"probe"}'
        headers = {}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            seen["url"] = url
            return FakeResponse()

    async def fake_token():
        return "test-token"

    monkeypatch.setattr(yt, "access_token", fake_token)
    monkeypatch.setattr(yt.httpx, "AsyncClient", FakeAsyncClient)

    with pytest.raises(yt.ProviderError):
        asyncio.run(yt.upload_video(
            file_path=str(video), title="T", description="D", tags=["x"]))

    # The normal API host returns 400 INVALID_ARGUMENT for resumable init.
    assert seen["url"] == "https://www.googleapis.com/upload/youtube/v3/videos"
    assert yt.UPLOAD_API.endswith("/upload/youtube/v3")


def test_thumbnail_set_uses_upload_host(monkeypatch, tmp_path):
    thumb = tmp_path / "t.png"
    thumb.write_bytes(b"\x89PNG\r\n")
    seen = {}

    class FakeResponse:
        status_code = 200
        text = ""

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            seen["url"] = url
            return FakeResponse()

    async def fake_token():
        return "test-token"

    monkeypatch.setattr(yt, "access_token", fake_token)
    monkeypatch.setattr(yt.httpx, "AsyncClient", FakeAsyncClient)
    asyncio.run(yt.set_thumbnail("video123", str(thumb)))
    assert seen["url"] == "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
