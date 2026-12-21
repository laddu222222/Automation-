"""Automated Shorts production engine (spec section 11).

Shorts are extracted EXCLUSIVELY from that day's completed long-form video -
no independent topic research. 2-3 clips, 20-30s, vertical 9:16, captions,
individual metadata, then queued for publishing.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Optional

from .. import db
from ..agents import run_agent, log_direct
from ..config import settings
from ..logging_setup import log, audit
from ..media import ffmpeg as ff
from ..providers import two_d_studio
from . import seo

MIN_LEN, MAX_LEN = 20.0, 30.0
SELECTION_CRITERIA = ("1) viral-potential moments 2) shocking or surprising facts "
                      "3) powerful questions 4) emotional moments 5) memorable insights. "
                      "Never guarantee virality - pick genuinely engaging moments only.")


def _intro_text(quote: str) -> str:
    """Short, honest opening line for the 2D Studio kinetic card."""
    sentence = re.split(r"(?<=[.!?])\s+", (quote or "").strip())[0]
    words = sentence.split()[:7]
    return " ".join(words)[:52].strip()


def _timeline(script: dict) -> list[dict]:
    """Segment start/end times from measured line durations."""
    durations = script.get("line_durations") or []
    t = 0.0
    out = []
    for i, seg in enumerate(script.get("segments", [])):
        d = float(durations[i]) if i < len(durations) else 2.5
        out.append({"index": i, "start": t, "end": t + d,
                    "text": seg.get("text", ""), "speaker": seg.get("speaker", "male")})
        t += d
    return out


async def _measure_short(path: str, srt: str | Path) -> dict:
    """Real, measured QC for a rendered Short (no invented pass)."""
    info = await asyncio.to_thread(ff.probe_video, path)
    duration = float((info.get("format") or {}).get("duration") or 0)
    vstreams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    astreams = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    width = int(vstreams[0].get("width") or 0) if vstreams else 0
    height = int(vstreams[0].get("height") or 0) if vstreams else 0
    audio = await asyncio.to_thread(ff.audio_stats, path) if astreams else {}
    srt_ok = Path(srt).exists() and Path(srt).stat().st_size > 0
    issues: list[str] = []
    if not (15.0 <= duration <= 60.0):
        issues.append(f"duration {duration:.1f}s outside 15-60s")
    if not vstreams:
        issues.append("video stream missing")
    if not astreams:
        issues.append("audio stream missing")
    if vstreams and height <= width:
        issues.append(f"not vertical ({width}x{height})")
    if not srt_ok:
        issues.append("subtitle file missing or empty")
    mean_db = audio.get("mean_db")
    if mean_db is not None and mean_db < -55.0:
        issues.append(f"audio effectively silent (mean {mean_db:.1f} dB)")
    return {
        "pass": not issues,
        "issues": issues,
        "measurements": {
            "duration_seconds": round(duration, 1),
            "width": width, "height": height,
            "has_video": bool(vstreams), "has_audio": bool(astreams),
            "subtitles_file": Path(srt).name,
            "audio_mean_db": mean_db, "audio_max_db": audio.get("max_db"),
        },
    }


async def extract_shorts(long_video: dict) -> list[dict]:
    """Full Shorts workflow from a completed long-form video row."""
    lv_id = long_video["id"]
    file_path = long_video.get("file_path")
    if not file_path or not Path(file_path).exists():
        raise RuntimeError(f"long-form file missing for video {lv_id}")
    script = db.jload(long_video.get("script"), {}) or {}
    total = float(long_video.get("duration_seconds") or ff.probe_duration(file_path))
    timeline = _timeline(script)
    if not timeline:
        raise RuntimeError("no transcript timeline available for shorts extraction")

    # 1) Agent 13 selects high-value moments from the real transcript
    picks_raw = await run_agent(13,
        f"From this transcript timeline of a {int(total)}s video, select the "
        f"{settings.daily_shorts_min}-{settings.daily_shorts_max} best short-clip moments. "
        f"Selection criteria: {SELECTION_CRITERIA} "
        "Each clip must be self-contained (context preserved from the long video). "
        "Return STRICT JSON {\"moments\": [{\"start\": float, \"end\": float, "
        "\"reason\": str}]}. start/end must be inside the transcript timeline and "
        "20-30 seconds long.",
        context={"timeline": timeline, "total_seconds": round(total, 1)},
        bucket="shorts", video_id=lv_id, stage="shorts_select", expect_json=True)

    moments = _parse_moments(picks_raw, timeline, total)
    if not moments:
        # deterministic fallback: evenly spaced engaging windows (still from THIS video)
        n = settings.daily_shorts_min
        step = total / (n + 1)
        moments = [{"start": i * step, "end": min(i * step + 25, total - 1),
                    "reason": "fallback even distribution"} for i in range(1, n + 1)]
    moments = moments[:settings.daily_shorts_max]

    out_dir = settings.storage_dir / "shorts" / str(lv_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    created: list[dict] = []

    for i, m in enumerate(moments):
        start = max(0.0, float(m["start"]))
        end = min(total, float(m["end"]))
        if end - start < MIN_LEN:
            end = min(total, start + MIN_LEN)
        if end - start > MAX_LEN:
            end = start + MAX_LEN
        if end - start < 5:
            continue

        clip_raw = out_dir / f"short_{i}_raw.mp4"
        await asyncio_to_thread_extract(file_path, start, end - start, str(clip_raw))

        # 2) vertical 9:16 conversion
        clip_vert = out_dir / f"short_{i}_916.mp4"
        await asyncio_to_thread_vertical(str(clip_raw), str(clip_vert))

        # 3) captions for exactly this window (original meaning preserved)
        seg_window = [s for s in timeline if s["end"] > start and s["start"] < end]
        srt_segments = [{"start": max(0.0, s["start"] - start),
                         "end": min(end - start, s["end"] - start),
                         "text": s["text"]} for s in seg_window]
        srt = out_dir / f"short_{i}.srt"
        await asyncio_to_thread_srt(srt_segments, str(srt))
        clip_final = out_dir / f"short_{i}_final.mp4"
        await asyncio_to_thread_subs(str(clip_vert), str(srt), str(clip_final))
        actual = await asyncio_to_thread_probe(str(clip_final))

        # 4) frame as thumbnail
        thumb = out_dir / f"short_{i}_thumb.jpg"
        await asyncio_to_thread_frame(str(clip_final), str(thumb))
        quote = next((s["text"] for s in seg_window), "")

        # 4b) optional branded 9:16 kinetic intro (local 2D Studio engine).
        # Keep the published Short within the 20-30s spec: only prepend when
        # the extracted content leaves room for the card.
        if settings.shorts_2d_intro and two_d_studio.available() and actual <= 28.0:
            intro_text = _intro_text(quote)
            if intro_text:
                card = await two_d_studio.render_intro(
                    intro_text, out_dir=out_dir / f"intro_{i}",
                    style=settings.shorts_2d_style, duration=1.6)
                if card and Path(card["video"]).exists():
                    with_intro = out_dir / f"short_{i}_intro.mp4"
                    try:
                        await asyncio.to_thread(
                            ff.prepend_intro, card["video"], str(clip_final),
                            str(with_intro))
                        probed = await asyncio_to_thread_probe(str(with_intro))
                        if probed >= MIN_LEN:
                            clip_final = with_intro
                            actual = probed
                            if card.get("cover") and Path(card["cover"]).exists():
                                thumb = Path(card["cover"])
                            log.info("short %s: 2D Studio %s intro added (%.1fs)",
                                     i, card.get("style"), probed)
                    except Exception as e:  # noqa: BLE001 - keep the raw Short
                        log.warning("2D Studio intro prepend failed: %s", e)

        # 5) individual metadata (agents 33-37 with shorts context)
        metadata = await seo.generate_metadata(
            title_hint=f"{m['reason']}: {quote[:60]}",
            script={"segments": seg_window}, keywords=[],
            video_id=lv_id, kind="short")

        # 5b) measured QC so the final gate sees real, verifiable media checks.
        qc = await _measure_short(str(clip_final), srt)
        if not qc["pass"]:
            log.warning("short %s QC issues: %s", i, qc["issues"])

        # 6) create short row in the queue (status Ready to Publish after gates)
        short_id = db.execute(
            """INSERT INTO videos(kind, parent_video_id, topic_id, status, stage, title,
                   script, transcript, duration_seconds, file_path, thumbnail_path,
                   metadata, qc_report, created_at, updated_at)
               VALUES ('short', ?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (lv_id, long_video.get("topic_id"), "quality_check", "shorts_qc",
             metadata["title"],
             db.jdump({"moment": m, "segments": seg_window}),
             quote[:4000], int(actual), str(clip_final), str(thumb),
             db.jdump(metadata), db.jdump(qc), db.now(), db.now()))
        log_direct(26, "ok", f"short {short_id} extracted {start:.0f}-{end:.0f}s "
                             f"({m['reason'][:60]})", video_id=short_id)
        log_direct(27, "ok", f"short {short_id} captions burned", video_id=short_id)
        created.append({"id": short_id, "start": start, "end": end,
                        "duration": actual, "reason": m["reason"]})

    audit("shorts_extracted", long_video_id=lv_id, count=len(created))
    return created


def _parse_moments(raw, timeline: list[dict], total: float) -> list[dict]:
    items = []
    if isinstance(raw, dict):
        items = raw.get("moments", []) or []
    elif isinstance(raw, list):
        items = raw
    out = []
    for m in items:
        if not isinstance(m, dict):
            continue
        try:
            start, end = float(m["start"]), float(m["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if start < 0 or start >= total:
            continue
        end = min(end, total)
        if end - start < MIN_LEN:
            end = min(total, start + MIN_LEN)
        if end - start > MAX_LEN:
            end = start + MAX_LEN
        if end - start >= 5:
            out.append({"start": start, "end": end,
                        "reason": str(m.get("reason", "engaging moment"))[:200]})
    return out


# --- small thread wrappers (ffmpeg is blocking) ----------------------
async def asyncio_to_thread_extract(src: str, start: float, dur: float, out: str) -> None:
    import asyncio
    await asyncio.to_thread(ff.extract_segment, src, start, dur, out)


async def asyncio_to_thread_vertical(src: str, out: str) -> None:
    import asyncio
    await asyncio.to_thread(ff.to_vertical, src, out)


async def asyncio_to_thread_srt(segments: list, out: str) -> None:
    import asyncio
    await asyncio.to_thread(ff.generate_srt, segments, out)


async def asyncio_to_thread_subs(src: str, srt: str, out: str) -> None:
    import asyncio
    await asyncio.to_thread(ff.burn_subtitles, src, srt, out)


async def asyncio_to_thread_probe(src: str) -> float:
    import asyncio
    return await asyncio.to_thread(ff.probe_duration, src)


async def asyncio_to_thread_frame(src: str, out: str) -> None:
    import asyncio
    def _grab():
        ff.run(["-ss", "0.5", "-i", src, "-frames:v", "1", "-q:v", "2", out])
    await asyncio.to_thread(_grab)
