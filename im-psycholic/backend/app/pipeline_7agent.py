"""Streamlined 7-agent sequential YouTube automation pipeline.

1. Research & Topic Agent (Gemini)
2. Script & Scene Agent (Gemini)
3. Voiceover Agent (ElevenLabs)
4. Video Generation Agent (Kling)
5. Video Editor Agent (FFmpeg)
6. SEO & Metadata Agent (Gemini)
7. YouTube Upload Agent (YouTube Data API v3)
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from .config import CHANNEL_IDENTITY, settings
from .logging_setup import log
from .media import ffmpeg as ff
from .providers import elevenlabs, gemini, video_kling, video_local, youtube


async def run_7agent_pipeline(out_dir: Path | None = None, upload: bool = True) -> dict:
    out_dir = out_dir or (settings.storage_dir / "pipeline_7agent")
    out_dir.mkdir(parents=True, exist_ok=True)
    result: dict = {"steps": {}}

    # 1. Research & Topic Agent (Gemini)
    topic_raw = await gemini.generate_json(
        f"Pick 1 high-retention Dark Psychology + Self-Improvement podcast topic for {CHANNEL_IDENTITY['project_name']}. "
        "Return STRICT JSON: {\"title\": str, \"angle\": str}.",
        stage="7a_research",
    )
    title = topic_raw.get("title") or "The Silent Discredit: How Subtle 'Help' Undermines You"
    angle = topic_raw.get("angle") or "awareness and personal boundaries"
    result["steps"]["1_research"] = {"title": title, "angle": angle}
    await asyncio.sleep(3)

    # 2. Script & Scene Agent (Gemini)
    script_raw = await gemini.generate_json(
        f"Write a short 2-character podcast script (Male Host + Female Guest, 6-8 turns, 12-25 words each) "
        f"on '{title}' ({angle}). Include 3 visual scene prompts in the premium 3D animated "
        f"podcast style (two hosts at a round wooden table with boom-arm microphones). "
        "Return STRICT JSON: {\"segments\": [{\"speaker\": \"male\"|\"female\", \"text\": str}], "
        "\"scenes\": [{\"id\": int, \"visual\": str}]}.",
        stage="7a_script",
    )
    segments = script_raw.get("segments") or [
        {"speaker": "male", "text": "Have you ever noticed how some people disguise criticism as helpful advice?"},
        {"speaker": "female", "text": "Yes, in psychology that is often covert status sabotage, meant to lower your confidence."},
    ]
    scenes = script_raw.get("scenes") or [
        {"id": 1, "visual": "premium 3D animated podcast studio, male host with orange "
                            "sunglasses and orange headphones, female guest with black "
                            "glasses and black headphones, round wooden table with two "
                            "boom-arm microphones, dark tiled acoustic wall, warm rim light"}
    ]
    result["steps"]["2_script"] = {"segments": len(segments), "scenes": len(scenes)}
    await asyncio.sleep(3)

    # 3. Voiceover Agent (ElevenLabs)
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_paths: list[str] = []
    durations: list[float] = []
    for i, seg in enumerate(segments):
        text = (seg.get("text") or seg.get("dialogue") or seg.get("line") or "").strip()
        if not text:
            continue
        apath = audio_dir / f"line_{i:02d}.mp3"
        await elevenlabs.synthesize(text, seg.get("speaker", "male"), str(apath))
        audio_paths.append(str(apath))
        durations.append(ff.probe_duration(str(apath)))
        await asyncio.sleep(3)
    result["steps"]["3_voiceover"] = {"lines": len(audio_paths), "total_seconds": round(sum(durations), 1)}

    # 4. Video Generation Agent (Kling max 5 clips, FFmpeg zoom/pan on images for remaining)
    scenes_dir = out_dir / "scenes"
    scenes_dir.mkdir(parents=True, exist_ok=True)
    clip_paths: list[str] = []
    kling_used = 0
    for idx, sc in enumerate(scenes):
        if kling_used < 5:
            cpath = scenes_dir / f"scene_{idx:02d}_kling.mp4"
            clip = await video_kling.generate_clip(sc["visual"], 5, cpath, stage="7a_kling")
            if clip and Path(clip).exists():
                clip_paths.append(str(clip))
                kling_used += 1
                await asyncio.sleep(3)
                continue
        lpath = scenes_dir / f"scene_{idx:02d}_local.mp4"
        clip = await video_local.generate_clip(sc["visual"], 5, lpath, stage="7a_local")
        if not clip or not Path(clip).exists():
            raise RuntimeError(f"Video generation failed for scene {idx}")
        clip_paths.append(str(clip))
        await asyncio.sleep(3)
    result["steps"]["4_video"] = {"clips": len(clip_paths), "kling_clips": kling_used}

    # 5. Video Editor Agent (FFmpeg)
    master = str(out_dir / "master.mp4")
    srt = str(out_dir / "captions.srt")
    final_mp4 = str(out_dir / "final_7agent.mp4")
    seg_clips = [clip_paths[i % len(clip_paths)] for i in range(len(audio_paths))]
    ff.assemble_segments(seg_clips, audio_paths, master)
    t = 0.0
    srt_segs = []
    for seg, d in zip(segments, durations):
        srt_segs.append({"start": t, "end": t + d, "text": seg["text"]})
        t += d
    ff.generate_srt(srt_segs, srt)
    ff.burn_subtitles(master, srt, final_mp4)
    result["steps"]["5_editor"] = {"final_mp4": final_mp4}
    await asyncio.sleep(3)

    # 6. SEO & Metadata Agent (Gemini)
    seo = await gemini.generate_json(
        f"Generate YouTube SEO metadata for '{title}'. Return STRICT JSON: "
        "{\"title\": str, \"description\": str, \"tags\": [str]}.",
        stage="7a_seo",
    )
    meta = {
        "title": (seo.get("title") or title)[:100],
        "description": seo.get("description") or title,
        "tags": seo.get("tags") or ["dark psychology", "self improvement"],
        "containsSyntheticMedia": True,
    }
    result["steps"]["6_seo"] = meta
    await asyncio.sleep(3)

    # 7. YouTube Upload Agent (YouTube Data API v3)
    if upload:
        yt_res = await youtube.upload_video(
            final_mp4,
            title=meta["title"],
            description=meta["description"],
            tags=meta["tags"],
            privacy_status="unlisted",
            contains_synthetic_media=True,
        )
        result["steps"]["7_youtube"] = yt_res
    else:
        result["steps"]["7_youtube"] = {"status": "skipped"}

    log.info("7-agent pipeline complete: %s", json.dumps(result, default=str)[:400])
    return result
