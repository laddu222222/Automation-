"""Video production engine (spec section 10).

Scene continuity (24) + emotion cues (25) shape prompts BEFORE generation,
then scene generation (22) via the provider chain, grading (23),
assembly (21/26), subtitles (27) and final QC (28).
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

from .. import db, quota
from ..agents import run_agent, log_direct
from ..config import settings, CHANNEL_IDENTITY
from ..logging_setup import log
from ..media import ffmpeg as ff
from ..providers import video_base

STYLE_SUFFIX = (" | premium 3D animated podcast scene, dark moody luxury studio: two "
                "permanent hosts sharing ONE round wooden podcast table with two "
                "black boom-arm condenser microphones and a small mixer, cream "
                "armchairs, dark tiled acoustic-panel wall with potted plants, "
                "dramatic chiaroscuro lighting with deep shadows, subtle blue accent "
                "glow and one warm practical lamp, glossy wood grain, high-contrast "
                "cinematic film grade, shallow depth of field, consistent character "
                "designs across scenes, no text, no watermark, no logos, "
                "not photorealistic, not live action")


def character_block() -> str:
    """Exact wardrobe/appearance for the two hosts, repeated in every prompt."""
    male = CHANNEL_IDENTITY["male_character"]
    female = CHANNEL_IDENTITY["female_character"]
    return (f"Characters: {male['name']} - {male['appearance']}; "
            f"{female['name']} - {female['appearance']}.")


async def refine_scene_prompts(script: dict, video_id: int) -> list[dict]:
    """Agents 24 (continuity) + 25 (emotion): adjust scene prompts pre-generation."""
    scenes = script.get("scenes", [])
    if not scenes:
        raise RuntimeError("script has no scenes")

    continuity = await run_agent(24,
        "Review these scene descriptions for character/costume/lighting continuity in a "
        "3D animated podcast universe. Return STRICT JSON {\"fixes\": [{\"id\": int, "
        "\"visual\": str}] } with corrected visuals keeping identity identical across "
        "scenes. Empty fixes if already consistent.",
        context={"scenes": scenes},
        bucket="longform", video_id=video_id, stage="video_continuity", expect_json=True)
    if isinstance(continuity, dict):
        for fix in continuity.get("fixes", []) or []:
            if isinstance(fix, dict):
                for s in scenes:
                    if str(s["id"]) == str(fix.get("id")) and fix.get("visual"):
                        s["visual"] = str(fix["visual"])[:600]

    emotions = await run_agent(25,
        "Assign an emotional tone and expression direction per scene based on the dialogue "
        "emotion map. Return STRICT JSON {\"cues\": [{\"id\": int, \"expression\": str, "
        "\"camera\": str}]} for the given scene ids.",
        context={"scenes": [s["id"] for s in scenes],
                 "emotions": [{"scene_id": s.get("scene_id"), "emotion": s.get("emotion")}
                              for s in script["segments"][:40]]},
        bucket="longform", video_id=video_id, stage="video_emotion", expect_json=True)
    if isinstance(continuity, dict) or isinstance(emotions, dict):
        cue_map = {}
        if isinstance(emotions, dict):
            for c in emotions.get("cues", []) or []:
                if isinstance(c, dict):
                    cue_map[str(c.get("id"))] = c
        for s in scenes:
            c = cue_map.get(str(s["id"]))
            if c:
                s["expression"] = str(c.get("expression", ""))[:200]
                if c.get("camera"):
                    s["camera"] = str(c["camera"])[:200]
    log_direct(24, "ok", f"continuity reviewed for {len(scenes)} scenes", video_id=video_id)
    log_direct(25, "ok", f"emotion cues assigned for {len(scenes)} scenes", video_id=video_id)
    return scenes


async def generate_scenes(script: dict, video_id: int, scenes: list[dict]) -> dict[int, str]:
    """Agent 22 (Scene Generator): one visual per scene via the provider chain."""
    out_dir = settings.storage_dir / "scenes" / str(video_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    clip_map: dict[int, str] = {}
    errors: list[str] = []
    for s in scenes:
        sid = int(s["id"])
        prompt = (f"{s.get('visual','podcast studio scene')} - camera: {s.get('camera','slow push-in')}"
                  f" - expression: {s.get('expression','natural')} - b-roll idea: {s.get('broll','')}"
                  + " " + character_block()
                  + STYLE_SUFFIX)
        path, used = await video_base.generate_clip(
            prompt, 8, out_dir, f"scene_{sid:02d}",
            bucket="longform", stage="scene_gen", video_id=video_id)
        if path:
            clip_map[sid] = str(path)
        else:
            errors.append(f"scene {sid}: {used}")
    if not clip_map:
        raise RuntimeError(f"scene generation failed for all scenes: {errors[:3]}")
    if errors:
        log.warning("some scenes failed (%s) - reusing nearest generated scene", len(errors))
        fallback = next(iter(clip_map.values()))
        for s in scenes:
            clip_map.setdefault(int(s["id"]), fallback)
    log_direct(22, "ok", f"generated {len(clip_map)} scenes via provider chain",
               video_id=video_id)
    return clip_map


async def color_grade(clip_map: dict[int, str], video_id: int) -> dict[int, str]:
    """Agent 23: consistent cinematic grade across all scenes."""
    params = await run_agent(23,
        "Choose ONE consistent cinematic color-grade preset for a dark-psychology 3D "
        "animated podcast (cool shadows, warm key light). Return STRICT JSON "
        "{\"contrast\": 1.0-1.3, \"saturation\": 0.9-1.2, \"brightness\": -0.05..0.05}.",
        bucket="longform", video_id=video_id, stage="video_grade", expect_json=True)
    contrast, saturation, brightness = 1.06, 1.08, 0.0
    if isinstance(params, dict):
        try:
            contrast = max(1.0, min(1.3, float(params.get("contrast", contrast))))
            saturation = max(0.9, min(1.2, float(params.get("saturation", saturation))))
            brightness = max(-0.05, min(0.05, float(params.get("brightness", 0.0))))
        except (TypeError, ValueError):
            pass
    out_dir = settings.storage_dir / "scenes" / str(video_id)
    graded: dict[int, str] = {}
    for sid, path in clip_map.items():
        out = out_dir / f"graded_{sid:02d}.mp4"
        try:
            await asyncio.to_thread(
                ff.run, ["-i", path,
                         "-vf", f"eq=contrast={contrast}:saturation={saturation}:"
                                f"brightness={brightness},format=yuv420p",
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                         "-c:a", "copy", str(out)])
            graded[sid] = str(out)
        except Exception as e:  # noqa: BLE001 - fall back to ungraded clip
            log.warning("grade failed for scene %s: %s", sid, e)
            graded[sid] = path
    log_direct(23, "ok", f"graded {len(graded)} scenes", video_id=video_id)
    return graded


async def assemble(script: dict, clip_map: dict[int, str], line_paths: list[str],
                   durations: list[float], video_id: int) -> str:
    """Agents 21 + 26: assemble master timeline (clip per line, voice per line)."""
    master = settings.storage_dir / "longform" / f"master_{video_id}.mp4"
    master.parent.mkdir(parents=True, exist_ok=True)
    video_paths: list[str] = []
    fallback_clip = next(iter(clip_map.values()))
    for seg in script["segments"]:
        video_paths.append(clip_map.get(int(seg.get("scene_id", 0)), fallback_clip))
    await asyncio.to_thread(ff.assemble_segments, video_paths, line_paths, str(master))
    log_direct(21, "ok", f"assembled {len(video_paths)} segments", video_id=video_id)
    log_direct(26, "ok", "master timeline edited", video_id=video_id)
    return str(master)


async def build_subtitles(script: dict, durations: list[float], video_id: int) -> str:
    """Agent 27: timed professional subtitles from measured line durations."""
    srt_path = settings.storage_dir / "subtitles" / f"subs_{video_id}.srt"
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    t = 0.0
    segments = []
    for seg, d in zip(script["segments"], durations):
        segments.append({"start": t, "end": t + d, "text": seg["text"]})
        t += d
    await asyncio.to_thread(ff.generate_srt, segments, str(srt_path))
    log_direct(27, "ok", f"SRT generated covering {round(t,1)}s", video_id=video_id)
    return str(srt_path)


async def final_qc(master: str, srt: str, video_id: int) -> dict:
    """Agent 28: measured final QC (duration, streams, resolution) + verdict."""
    info = await asyncio.to_thread(ff.probe_video, master)
    duration = float(info.get("format", {}).get("duration", 0))
    vstreams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    astreams = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    width = vstreams[0].get("width") if vstreams else 0
    height = vstreams[0].get("height") if vstreams else 0
    measurements = {"duration_seconds": round(duration, 1),
                    "width": width, "height": height,
                    "has_audio": bool(astreams), "has_video": bool(vstreams),
                    "subtitles_file": Path(srt).name}

    verdict = await run_agent(28,
        "Final QC verdict for this rendered video. Rules: duration >= 480s (8 min), "
        "16:9 video present, audio present, subtitles present, no critical defects. "
        "Return STRICT JSON {\"pass\": bool, \"issues\": [str]}.",
        context={"measurements": measurements},
        bucket="longform", video_id=video_id, stage="video_final_qc", expect_json=True)
    issues = []
    passed = duration >= settings.min_longform_seconds and bool(vstreams) and bool(astreams)
    if isinstance(verdict, dict):
        issues = [str(i) for i in verdict.get("issues", [])]
        passed = passed and bool(verdict.get("pass", False))
    if duration < settings.min_longform_seconds:
        issues.append(f"duration {duration:.0f}s below minimum "
                      f"{settings.min_longform_seconds}s")
    return {"pass": passed, "issues": issues, "measurements": measurements}


async def apply_bgm(master: str, video_id: int) -> str:
    """If a licensed BGM was chosen during audio stage, mix it under dialogue."""
    asset = db.query_one(
        "SELECT * FROM assets WHERE video_id=? AND kind='bgm' ORDER BY created_at DESC LIMIT 1",
        (video_id,))
    if not asset:
        return master
    out = str(Path(master).with_name(f"bgm_{video_id}.mp4"))
    try:
        await asyncio.to_thread(ff.overlay_bgm, master, asset["path"], out, 0.12)
        return out
    except Exception as e:  # noqa: BLE001 - never lose the master over BGM
        log.warning("bgm overlay failed, keeping master: %s", e)
        return master


async def burn_subtitles(master: str, srt: str, video_id: int) -> str:
    out = str(Path(master).with_name(f"final_{video_id}.mp4"))
    await asyncio.to_thread(ff.burn_subtitles, master, srt, out)
    return out
