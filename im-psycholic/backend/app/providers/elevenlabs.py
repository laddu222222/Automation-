"""ElevenLabs TTS client - permanent two-voice system (spec section 6).

Male host: deep, mature, confident Indian-English, medium speed.
Female guest: sweet, soft, calm Indian-English, medium-slow speed.

Voice IDs are pinned in .env for permanent identity across every video.
Cloning is only ever used with explicit authorization + consent.
"""
from __future__ import annotations

from typing import Optional

import httpx

from ..config import settings
from ..logging_setup import log
from .. import quota
from .gemini import ProviderError

BASE = "https://api.elevenlabs.io/v1"


def _voice_settings(role: str) -> dict:
    """Delivery settings shared by both hosts.

    Stability/similarity come from .env so the voice can be tuned without a
    code change. A little style exaggeration keeps storytelling expressive;
    speaker boost keeps consonants crisp on mobile speakers.
    """
    return {
        "stability": settings.eleven_stability,
        "similarity_boost": settings.eleven_similarity,
        "style": 0.3 if role == "male" else 0.35,
        "use_speaker_boost": True,
    }


def voice_for(role: str) -> Optional[str]:
    return settings.eleven_voice_male if role == "male" else settings.eleven_voice_female


async def synthesize(text: str, role: str, out_path: str, *,
                     bucket: str = "longform", stage: str = "voice",
                     video_id: Optional[int] = None, speed: float = 1.0) -> str:
    """Synthesize one line of dialogue. Raises ProviderError on failure."""
    if not settings.elevenlabs_api_key:
        raise ProviderError("ELEVENLABS_API_KEY not configured", retryable=False)
    voice = voice_for(role)
    if not voice:
        raise ProviderError(f"ELEVEN_VOICE_{role.upper()} not configured", retryable=False)

    payload = {
        "text": text,
        "model_id": settings.eleven_model_id,
        "voice_settings": _voice_settings(role),
    }
    if speed and abs(speed - 1.0) > 0.01:
        payload["voice_settings"]["speed"] = speed

    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(f"{BASE}/text-to-speech/{voice}", json=payload,
                              headers={"xi-api-key": settings.elevenlabs_api_key,
                                       "accept": "audio/mpeg"})
    if r.status_code != 200:
        retryable = r.status_code in (429, 500, 502, 503, 504)
        raise ProviderError(f"ElevenLabs HTTP {r.status_code}: {r.text[:400]}",
                            retryable=retryable, status=r.status_code)
    with open(out_path, "wb") as f:
        f.write(r.content)
    # ElevenLabs bills characters; approximate usage for internal tracking.
    quota.record_usage("elevenlabs", bucket, stage, len(text),
                       model=settings.eleven_model_id, video_id=video_id)
    return out_path


async def list_voices() -> list[dict]:
    if not settings.elevenlabs_api_key:
        return []
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(f"{BASE}/voices", headers={"xi-api-key": settings.elevenlabs_api_key})
    if r.status_code != 200:
        log.warning("elevenlabs voices HTTP %s", r.status_code)
        return []
    data = r.json().get("voices", [])
    return [{"voice_id": v.get("voice_id"), "name": v.get("name"),
             "labels": v.get("labels", {})} for v in data]


async def health() -> dict:
    if not settings.elevenlabs_api_key:
        return {"provider": "elevenlabs", "ok": False, "detail": "API key not configured"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(f"{BASE}/voices", headers={"xi-api-key": settings.elevenlabs_api_key})
        return {"provider": "elevenlabs", "ok": r.status_code == 200,
                "detail": "connected" if r.status_code == 200 else f"HTTP {r.status_code}"}
    except Exception as e:  # noqa: BLE001
        return {"provider": "elevenlabs", "ok": False, "detail": str(e)}
