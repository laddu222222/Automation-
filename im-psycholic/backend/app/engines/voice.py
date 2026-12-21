"""Voice & audio engine (spec sections 6 + 10).

Pipeline: pronunciation pass -> per-line TTS with the two permanent
voices -> BGM/SFX from the LICENSED local library -> audio QC.
"""
from __future__ import annotations

import asyncio
import random
from pathlib import Path
from typing import Optional

from .. import db, quota
from ..agents import run_agent, log_direct
from ..config import settings
from ..logging_setup import log
from ..media import ffmpeg as ff
from ..providers import elevenlabs
from ..providers.gemini import ProviderError


def licensed_library(kind: str) -> list[dict]:
    """List licensed assets. Requires a licenses.json provenance record."""
    root = settings.assets_dir / kind
    lic_file = root / "licenses.json"
    if not lic_file.exists():
        return []
    try:
        import json
        records = json.loads(lic_file.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        log.warning("license record unreadable for %s: %s", kind, e)
        return []
    out = []
    for rec in records if isinstance(records, list) else []:
        path = root / rec.get("file", "")
        if path.exists() and rec.get("license"):
            out.append({"path": str(path), "license": rec["license"],
                        "name": rec.get("name", path.name)})
    return out


async def apply_pronunciation(script: dict, video_id: int) -> dict:
    """Agent 18: fix hard psychology terms before TTS (saves re-synthesis)."""
    texts = " | ".join(s["text"] for s in script["segments"][:60])
    out = await run_agent(18,
        "List pronunciation-sensitive words in this script (psychology terms, names, "
        "phrases) and give simple phonetic rewrites only where needed. Return STRICT JSON "
        "{\"replacements\": [{\"from\": str, \"to\": str}]}. Keep meaning identical; if "
        "nothing needs fixing return {\"replacements\": []}.",
        context={"texts": texts[:6000]},
        bucket="longform", video_id=video_id, stage="voice_pronunciation", expect_json=True)
    replacements = []
    if isinstance(out, dict):
        replacements = out.get("replacements", []) or []
    applied = 0
    for r in replacements:
        if not isinstance(r, dict):
            continue
        frm, to = str(r.get("from", "")), str(r.get("to", ""))
        if not frm or not to or frm == to:
            continue
        for seg in script["segments"]:
            if frm in seg["text"]:
                seg["text"] = seg["text"].replace(frm, to)
                applied += 1
    log_direct(18, "ok", f"pronunciation replacements applied: {applied}", video_id=video_id)
    return script


async def voice_consent_gate(video_id: int) -> dict:
    """Agent 17: authorized cloning only. Without documented consent we refuse.

    The show intentionally uses the two permanent preset voices, so the safe
    default is refusal - never cloning an unconsented voice.
    """
    row = db.query_one("SELECT value FROM settings_kv WHERE key='voice_clone_consent'")
    granted = bool(row and str(row.get("value", "")).lower() in ("1", "true", "yes"))
    try:
        verdict = await run_agent(17,
            "Voice cloning authorization check. Given whether a signed consent record "
            "is on file for the reference speaker, decide if cloning may proceed. "
            "Return STRICT JSON {\"allowed\": bool, \"reason\": str}. Refuse when no "
            "consent record is present; presets are always a safe fallback.",
            context={"consent_on_file": granted,
                     "reference_speaker": "channel host (permanent preset voice)",
                     "note": "The production pipeline uses permanent licensed voices by default."},
            bucket="longform", video_id=video_id, stage="voice_consent", expect_json=True,
            optional=True)
        allowed = granted and isinstance(verdict, dict) and bool(verdict.get("allowed"))
    except Exception as e:  # noqa: BLE001 - safe default is refusal, never cloning
        log.warning("voice consent agent unavailable: %s", e)
        verdict = {"allowed": False, "reason": f"check unavailable: {e}"}
        allowed = False
    if allowed:
        log_direct(17, "ok", "consent verified - cloning permitted but preset voices remain "
                             "the production default", video_id=video_id)
    else:
        log_direct(17, "ok", "cloning refused (no documented consent); using permanent "
                             "preset voices", video_id=video_id)
    return {"allowed": allowed, "verdict": verdict}


async def synthesize_lines(script: dict, video_id: int, audio_dir: Path) -> list[str]:
    """Agent 16 (Voice-over): synthesize every line; returns file paths in order."""
    await voice_consent_gate(video_id)
    audio_dir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for i, seg in enumerate(script["segments"]):
        out = audio_dir / f"line_{i:03d}_{seg['speaker']}.mp3"
        if out.exists() and out.stat().st_size > 1000:
            paths.append(str(out))
            continue
        # small natural variation between consecutive lines of same speaker
        speed = 1.0 + random.uniform(-0.02, 0.02)
        await elevenlabs.synthesize(seg["text"], seg["speaker"], str(out),
                                    bucket="longform", stage="voice",
                                    video_id=video_id, speed=speed)
        paths.append(str(out))
    log_direct(16, "ok", f"synthesized {len(paths)} lines", video_id=video_id)
    return paths


async def build_final_audio(video_id: int, line_paths: list[str],
                            script: dict) -> tuple[str, list[float]]:
    """Agent 19 (BGM+SFX Master): licensed BGM selection + mix; returns durations."""
    durations = [ff.probe_duration(p) for p in line_paths]
    full_voice = str(settings.storage_dir / "audio" / f"voice_{video_id}.mp3")
    Path(full_voice).parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(ff.concat_audio_files, line_paths, full_voice)

    bgm_lib = licensed_library("bgm")
    sfx_lib = licensed_library("sfx")
    mixed = full_voice
    chosen = None
    if bgm_lib:
        # Agent 19 picks a track fitting the emotion arc (real decision over real library)
        choice = await run_agent(19,
            "Pick the best background music track for this podcast script's emotion arc "
            "from the licensed library. Return STRICT JSON {\"track_file\": str, "
            "\"volume\": 0.05-0.18, \"why\": str}. Only choose from the provided list.",
            context={"library": [{"file": b["name"], "license": b["license"]} for b in bgm_lib],
                     "emotions": [s.get("emotion") for s in script["segments"]][:30],
                     "sfx_available": [s["name"] for s in sfx_lib]},
            bucket="longform", video_id=video_id, stage="audio_bgm", expect_json=True,
            optional=True)
        if isinstance(choice, dict):
            name = str(choice.get("track_file", ""))
            match = next((b for b in bgm_lib if b["name"] == name or Path(b["path"]).name == name), None)
            if match:
                chosen = match
                vol = max(0.05, min(0.18, float(choice.get("volume", 0.12))))
                mixed = full_voice.replace(".mp3", "_mixed.mp3")
                await asyncio.to_thread(ff.mix_audio, full_voice, chosen["path"], mixed, vol)
                db.execute(
                    "INSERT INTO assets(video_id, kind, path, provider, license_ref, meta, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (video_id, "bgm", chosen["path"], "local-licensed", chosen["license"],
                     db.jdump({"why": choice.get("why", "")}), db.now()))
        log_direct(19, "ok", f"bgm selected: {chosen['name'] if chosen else 'none'}",
                   video_id=video_id)
    else:
        log_direct(19, "ok", "no licensed BGM library present - dialogue-only mix "
                             "(no unlicensed music used)", video_id=video_id)
    return mixed, durations


async def audio_quality_check(video_id: int, line_paths: list[str]) -> dict:
    """Agent 20 (Audio Quality): measured checks on the real audio files."""
    measurements = []
    for p in line_paths[:10]:
        try:
            d = ff.probe_duration(p)
            measurements.append({"file": Path(p).name, "seconds": round(d, 2)})
        except Exception as e:  # noqa: BLE001
            measurements.append({"file": Path(p).name, "error": str(e)[:120]})
    total = sum(m.get("seconds", 0) for m in measurements)
    verdict = await run_agent(20,
        "Audio QC: given these measured line durations, flag problems (zero-length or "
        "missing files, suspiciously short lines implying truncation). Return STRICT JSON "
        "{\"pass\": bool, \"issues\": [str]}.",
        context={"measurements": measurements, "total_measured": round(total, 1)},
        bucket="longform", video_id=video_id, stage="audio_qc", expect_json=True)
    ok = True
    issues: list[str] = []
    if isinstance(verdict, dict):
        ok = bool(verdict.get("pass", True))
        issues = [str(i) for i in verdict.get("issues", [])]
    if not ok:
        raise RuntimeError(f"audio QC failed: {issues}")
    return {"pass": True, "measured_lines": len(measurements), "issues": issues}
