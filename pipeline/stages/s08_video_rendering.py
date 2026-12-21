from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pipeline.core.audio_mixer import ensure_stem_48k, render_master_episode_audio
from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


def _ass_time(seconds: float) -> str:
    sec = max(0.0, seconds)
    hrs = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    rem = sec % 60.0
    whole = int(rem)
    cs = min(99, int(round((rem - whole) * 100)))
    return f"{hrs}:{mins:02d}:{whole:02d}.{cs:02d}"


def _escape_ass(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\n", " ")
        .strip()
    )


def _chunk_words(text: str, words_per_chunk: int = 4) -> list[str]:
    words = text.split()
    if not words:
        return []
    return [
        " ".join(words[i : i + words_per_chunk])
        for i in range(0, len(words), words_per_chunk)
    ]


def _format_karaoke_chunk(words_in_chunk: list[str], active_idx: int, prefix: str = "") -> str:
    parts: list[str] = []
    for j, w in enumerate(words_in_chunk):
        escaped = _escape_ass(w)
        if j == active_idx:
            parts.append(r"{\c&H0000B0FF&\fscx106\fscy106}" + escaped + r"{\c&H00FFFFFF&\fscx100\fscy100}")
        else:
            parts.append(r"{\c&H00FFFFFF&}" + escaped)
    prefix_tag = (r"{\c&H00FFFFFF&}" + _escape_ass(prefix)) if prefix else ""
    return prefix_tag + " ".join(parts)


def _write_long_form_ass(
    ass_path: Path,
    dialogue_turns: list[dict[str, Any]],
    voice_turns: list[dict[str, Any]],
    sb_scenes: list[dict[str, Any]],
) -> None:
    dialogue_map = {int(t["turn_index"]): t for t in dialogue_turns}
    sb_map = {int(s["turn_index"]): s for s in sb_scenes}

    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Subtitle,Montserrat ExtraBold,54,&H00FFFFFF,&H0000B0FF,&H000A0A0C,&HB40F172A,-1,0,0,0,100,100,0,0,1,4,2,2,110,110,115,1
Style: Callout,Montserrat ExtraBold,36,&H0000B0FF,&H00FFFFFF,&H000F172A,&HC00F172A,-1,0,0,0,100,100,0,0,1,6,2,7,64,64,60,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    prev_end_time = 0.0

    for vt in voice_turns:
        t_idx = int(vt["turn_index"])
        start_s = max(prev_end_time, float(vt["start_sec"]))
        end_s = max(start_s + 0.2, float(vt["end_sec"]))
        dur = max(0.2, end_s - start_s)
        d_turn = dialogue_map.get(t_idx, {})
        sb_scene = sb_map.get(t_idx, {})

        speaker_name = "LIAM" if vt["speaker"] == "male_host" else "ELENA"
        callout = str(sb_scene.get("concept_callout", "")).strip()
        if callout:
            events.append(
                f"Dialogue: 1,{_ass_time(start_s)},{_ass_time(end_s)},Callout,,0,0,0,,{{\\fscx102\\fscy102\\t(0,150,\\fscx100\\fscy100)}}{_escape_ass(callout.upper())}"
            )

        chunks = _chunk_words(str(d_turn.get("text", "")), words_per_chunk=4)
        if chunks:
            slice_dur = dur / len(chunks)
            for idx, chunk in enumerate(chunks):
                c_start = max(prev_end_time, start_s + idx * slice_dur)
                c_end = end_s if idx == len(chunks) - 1 else max(c_start + 0.05, start_s + (idx + 1) * slice_dur)
                c_words = chunk.split()
                word_dur = max(0.05, (c_end - c_start) / max(1, len(c_words)))
                for w_i in range(len(c_words)):
                    w_start = max(prev_end_time, c_start + w_i * word_dur)
                    w_end = c_end if w_i == len(c_words) - 1 else max(w_start + 0.04, c_start + (w_i + 1) * word_dur)
                    prev_end_time = w_end
                    prefix = f"{speaker_name}: " if (idx == 0 and w_i == 0) else ""
                    pop = r"{\fscx108\fscy108\t(0,90,\fscx100\fscy100)}" if w_i == 0 else ""
                    events.append(
                        f"Dialogue: 0,{_ass_time(w_start)},{_ass_time(w_end)},Subtitle,,0,0,0,,{pop}{_format_karaoke_chunk(c_words, w_i, prefix)}"
                    )

    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")


def _write_short_ass(
    ass_path: Path,
    hook_title: str,
    dialogue_turns: list[dict[str, Any]],
    voice_turns: list[dict[str, Any]],
    sb_scenes: list[dict[str, Any]],
) -> None:
    dialogue_map = {int(t["turn_index"]): t for t in dialogue_turns}
    sb_map = {int(s["turn_index"]): s for s in sb_scenes}
    total_end = max((float(v["end_sec"]) for v in voice_turns), default=40.0)

    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: HookTop,Montserrat ExtraBold,56,&H0000B0FF,&H00FFFFFF,&H000A0A0C,&HC80F172A,-1,0,0,0,100,100,0,0,1,6,2,8,70,70,140,1
Style: ShortCap,Montserrat ExtraBold,70,&H00FFFFFF,&H0000B0FF,&H00000000,&HB40A0A0C,-1,0,0,0,100,100,1,0,1,5,2,2,72,72,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    prev_end_time = 0.0

    short_banner = " ".join(hook_title.split()[:4]).upper()
    if short_banner:
        events.append(
            f"Dialogue: 1,0:00:00.00,{_ass_time(total_end)},HookTop,,0,0,0,,{{\\fscx102\\fscy102\\t(0,200,\\fscx100\\fscy100)}}{_escape_ass(short_banner)}"
        )

    for vt in voice_turns:
        t_idx = int(vt["turn_index"])
        start_s = max(prev_end_time, float(vt["start_sec"]))
        end_s = max(start_s + 0.2, float(vt["end_sec"]))
        dur = max(0.2, end_s - start_s)
        d_turn = dialogue_map.get(t_idx, {})
        sb_scene = sb_map.get(t_idx, {})

        chunks = _chunk_words(str(d_turn.get("text", "")), words_per_chunk=3)
        if not chunks:
            fallback = str(sb_scene.get("caption_highlight", "")).strip()
            chunks = [fallback] if fallback else []

        if chunks:
            slice_dur = dur / len(chunks)
            for idx, chunk in enumerate(chunks):
                c_start = max(prev_end_time, start_s + idx * slice_dur)
                c_end = end_s if idx == len(chunks) - 1 else max(c_start + 0.05, start_s + (idx + 1) * slice_dur)
                c_words = chunk.upper().split()
                word_dur = max(0.05, (c_end - c_start) / max(1, len(c_words)))
                for w_i in range(len(c_words)):
                    w_start = max(prev_end_time, c_start + w_i * word_dur)
                    w_end = c_end if w_i == len(c_words) - 1 else max(w_start + 0.04, c_start + (w_i + 1) * word_dur)
                    prev_end_time = w_end
                    pop = r"{\fscx114\fscy114\t(0,90,\fscx100\fscy100)}" if w_i == 0 else ""
                    events.append(
                        f"Dialogue: 0,{_ass_time(w_start)},{_ass_time(w_end)},ShortCap,,0,0,0,,{pop}{_format_karaoke_chunk(c_words, w_i)}"
                    )

    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")


def _probe_video_metadata(video_path: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PermanentStageError(f"ffprobe failed inspecting {video_path.name}: {proc.stderr[-250:]}")

    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v_stream or not a_stream:
        raise PermanentStageError(
            f"Rendered MP4 missing video or audio stream: {video_path.name}"
        )

    duration = float(fmt.get("duration") or 0.0)
    size_bytes = int(fmt.get("size") or video_path.stat().st_size)
    return {
        "width": int(v_stream.get("width") or 0),
        "height": int(v_stream.get("height") or 0),
        "video_codec": str(v_stream.get("codec_name") or ""),
        "audio_codec": str(a_stream.get("codec_name") or ""),
        "duration_seconds": round(duration, 3),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
    }


def _stitch_and_render(
    clip_paths: list[Path],
    audio_path: Path,
    ass_path: Path,
    output_mp4: Path,
    tmp_dir: Path,
    tag: str,
) -> dict[str, Any]:
    concat_file = tmp_dir / f"concat_{tag}.txt"
    stitched_silent = tmp_dir / f"silent_{tag}.mp4"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    lines: list[str] = []
    for clip in clip_paths:
        if not clip.is_file():
            raise PermanentStageError(f"Missing video clip for stitching: {clip}")
        escaped = str(clip.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    p1 = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_file),
            "-an",
            "-c:v",
            "copy",
            str(stitched_silent),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if p1.returncode != 0:
        raise PermanentStageError(f"ffmpeg concat failed for {tag}: {p1.stderr[-300:]}")

    ass_escaped = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
    vf_chain = (
        "eq=contrast=1.10:brightness=-0.02:saturation=0.92,"
        "colorbalance=rs=-0.03:gs=0.01:bs=0.05:rh=0.05:gh=0.01:bh=-0.04,"
        "vignette=PI/4.5,"
        f"ass='{ass_escaped}'"
    )
    p2 = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(stitched_silent),
            "-i",
            str(audio_path),
            "-vf",
            vf_chain,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-r",
            "30",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-pix_fmt",
            "yuv420p",
            "-af",
            "alimiter=limit=0.871:attack=5:release=50:asc=1:level=disabled",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output_mp4),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    stitched_silent.unlink(missing_ok=True)
    if p2.returncode != 0:
        raise PermanentStageError(
            f"ffmpeg final render failed for {output_mp4.name}: {p2.stderr[-350:]}"
        )

    return _probe_video_metadata(output_mp4)


class VideoRenderingStage(PipelineStage):
    stage_id = "08_video_rendering"
    order = 8
    name = "Video Editing & Rendering"
    milestone = "M08"
    description = (
        "Renders the final 16:9 1080p podcast video and two 9:16 Shorts with non-overlapping 3-4 word "
        "subtitles, WrapStyle=2, and MarginV=260 bottom safe-zone."
    )
    implemented = True
    credential_requirements = ()

    def execute(
        self,
        ctx: EpisodeRunContext,
        config: PipelineConfig,
        state: CheckpointStateStore,
        logger: PipelineLogger,
    ) -> StageResult:
        self.ensure_ready()

        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            raise PermanentStageError("ffmpeg and ffprobe binaries are required for video rendering.")

        script_rel = state.get_stage_outputs("02_script_generation").get("script_file")
        sb_rel = state.get_stage_outputs("03_storyboard").get("storyboard_file")
        voice_rel = state.get_stage_outputs("06_voice_generation").get("voice_manifest_file")
        lipsync_rel = state.get_stage_outputs("07_lip_sync").get("lipsync_manifest_file")

        for label, rel in (
            ("02_script_generation", script_rel),
            ("03_storyboard", sb_rel),
            ("06_voice_generation", voice_rel),
            ("07_lip_sync", lipsync_rel),
        ):
            if not rel:
                raise PermanentStageError(f"Required prerequisite stage output missing: {label}")

        script_data = json.loads((config.root_dir / str(script_rel)).read_text(encoding="utf-8"))
        storyboard = json.loads((config.root_dir / str(sb_rel)).read_text(encoding="utf-8"))
        voice_manifest = json.loads((config.root_dir / str(voice_rel)).read_text(encoding="utf-8"))
        lipsync_manifest = json.loads((config.root_dir / str(lipsync_rel)).read_text(encoding="utf-8"))

        run_dir = Path(ctx.run_dir)
        out_dir = run_dir / "output"
        subs_dir = out_dir / "subtitles"
        tmp_dir = out_dir / "tmp"
        out_dir.mkdir(parents=True, exist_ok=True)

        logger.log("INFO", self.stage_id, "Generating non-overlapping ASS subtitles (WrapStyle=2, MarginV=260) and rendering MP4s.")

        lf_ass = subs_dir / "long_form.ass"
        _write_long_form_ass(
            ass_path=lf_ass,
            dialogue_turns=script_data["long_form"]["dialogue"],
            voice_turns=voice_manifest["long_form"]["turns"],
            sb_scenes=storyboard["long_form"]["scenes"],
        )
        lf_clips = [
            config.root_dir / str(c["clip_file"])
            for c in lipsync_manifest["long_form"]["clips"]
        ]
        lf_scene_durs = [
            float(c.get("actual_duration_sec", 5.0))
            for c in lipsync_manifest["long_form"]["clips"]
        ]
        lf_total_dur = max(1.0, sum(lf_scene_durs))
        lf_voice_raw = config.root_dir / str(voice_manifest["long_form"]["audio_file"])
        lf_mix_dir = tmp_dir / "audio_master_long_form"
        lf_mix_dir.mkdir(parents=True, exist_ok=True)
        ensure_stem_48k(lf_voice_raw, lf_mix_dir / "voiceover.wav", channels=1, fallback_duration=lf_total_dur)
        lf_master_wav = lf_mix_dir / "master_audio.wav"
        lf_audio_info = render_master_episode_audio(
            audio_dir=lf_mix_dir,
            total_duration=lf_total_dur,
            output_wav=lf_master_wav,
            scene_durations=lf_scene_durs,
        )

        lf_mp4 = out_dir / "podcast_episode.mp4"
        lf_meta = _stitch_and_render(
            clip_paths=lf_clips,
            audio_path=lf_master_wav,
            ass_path=lf_ass,
            output_mp4=lf_mp4,
            tmp_dir=tmp_dir,
            tag="long_form",
        )

        shorts_rendered: list[dict[str, Any]] = []
        shorts_voice_map = {int(s["short_index"]): s for s in voice_manifest["shorts"]}
        shorts_script_map = {int(s["short_index"]): s for s in script_data["shorts"]}
        shorts_sb_map = {int(s["short_index"]): s for s in storyboard["shorts"]}

        for sh_clips in lipsync_manifest["shorts"]:
            s_idx = int(sh_clips["short_index"])
            s_voice = shorts_voice_map[s_idx]
            s_script = shorts_script_map[s_idx]
            s_sb = shorts_sb_map[s_idx]

            s_ass = subs_dir / f"short_{s_idx}.ass"
            _write_short_ass(
                ass_path=s_ass,
                hook_title=str(s_script.get("title", "")),
                dialogue_turns=s_script["dialogue"],
                voice_turns=s_voice["turns"],
                sb_scenes=s_sb["scenes"],
            )
            s_clip_paths = [config.root_dir / str(c["clip_file"]) for c in sh_clips["clips"]]
            s_scene_durs = [float(c.get("actual_duration_sec", 4.0)) for c in sh_clips["clips"]]
            s_total_dur = max(1.0, sum(s_scene_durs))
            s_voice_raw = config.root_dir / str(s_voice["audio_file"])
            s_mix_dir = tmp_dir / f"audio_master_short_{s_idx}"
            s_mix_dir.mkdir(parents=True, exist_ok=True)
            ensure_stem_48k(s_voice_raw, s_mix_dir / "voiceover.wav", channels=1, fallback_duration=s_total_dur)
            s_master_wav = s_mix_dir / "master_audio.wav"
            render_master_episode_audio(
                audio_dir=s_mix_dir,
                total_duration=s_total_dur,
                output_wav=s_master_wav,
                scene_durations=s_scene_durs,
            )

            s_mp4 = out_dir / f"short_{s_idx}.mp4"
            s_meta = _stitch_and_render(
                clip_paths=s_clip_paths,
                audio_path=s_master_wav,
                ass_path=s_ass,
                output_mp4=s_mp4,
                tmp_dir=tmp_dir,
                tag=f"short_{s_idx}",
            )
            shorts_rendered.append(
                {
                    "short_index": s_idx,
                    "title": s_script["title"],
                    "video_file": str(s_mp4.relative_to(config.root_dir)),
                    "subtitle_file": str(s_ass.relative_to(config.root_dir)),
                    **s_meta,
                }
            )

        manifest = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": script_data["topic_title"],
            "renderer": "ffmpeg_libx264_libass_3stem_mastered",
            "audio_mastering": lf_audio_info,
            "long_form": {
                "title": script_data["long_form"]["seo"]["title"],
                "video_file": str(lf_mp4.relative_to(config.root_dir)),
                "subtitle_file": str(lf_ass.relative_to(config.root_dir)),
                **lf_meta,
            },
            "shorts": shorts_rendered,
        }

        manifest_path = run_dir / "08_render_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        # Mirror watermark-free unified outputs & auto chapter metadata into output/
        unified_out_dir = config.root_dir / "output"
        unified_out_dir.mkdir(parents=True, exist_ok=True)
        if lf_mp4.is_file():
            shutil.copy2(lf_mp4, unified_out_dir / "final_podcast_episode.mp4")
        if shorts_rendered:
            first_short = config.root_dir / str(shorts_rendered[0]["video_file"])
            if first_short.is_file():
                shutil.copy2(first_short, unified_out_dir / "final_short.mp4")

        try:
            from flow_pipeline.mass_editor import inject_youtube_chapters

            chapter_cursor = 0.0
            chapters_payload: list[dict[str, Any]] = []
            sb_scene_map = {int(s["turn_index"]): s for s in storyboard["long_form"]["scenes"]}
            for idx, clip_info in enumerate(lipsync_manifest["long_form"]["clips"]):
                t_idx = int(clip_info.get("turn_index", idx + 1))
                sb_item = sb_scene_map.get(t_idx, {})
                ch_title = str(
                    sb_item.get("concept_callout")
                    or sb_item.get("caption_highlight")
                    or f"Segment {idx + 1}"
                ).strip()[:60]
                if idx == 0:
                    ch_title = "Viral Hook & Intro"
                chapters_payload.append({"start_sec": chapter_cursor, "title": ch_title})
                chapter_cursor += float(clip_info.get("actual_duration_sec", 5.0))

            seo = script_data["long_form"]["seo"]
            meta_file = unified_out_dir / "metadata.json"
            meta_file.write_text(
                json.dumps(
                    {
                        "title": seo.get("title", script_data["topic_title"]),
                        "description": seo.get("description", ""),
                        "tags": seo.get("tags", []),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            updated_meta = inject_youtube_chapters(meta_file, chapters_payload)
            if updated_meta.get("description") and updated_meta["description"] != seo.get("description"):
                seo["description"] = updated_meta["description"]
                (config.root_dir / str(script_rel)).write_text(
                    json.dumps(script_data, indent=2) + "\n",
                    encoding="utf-8",
                )
        except Exception as exc:
            logger.log("WARNING", self.stage_id, f"Chapter injection note: {exc}")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": script_data["topic_title"],
                "rendered_duration_seconds": lf_meta["duration_seconds"],
                "rendered_size_mb": lf_meta["size_mb"],
                "status": "videos_rendered_non_overlapping_subs",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Rendered podcast_episode.mp4 and {len(shorts_rendered)} Shorts with clean non-overlapping subtitles.",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "render_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "long_form_video_file": str(lf_mp4.relative_to(config.root_dir)),
                "long_form_duration_seconds": lf_meta["duration_seconds"],
                "long_form_size_mb": lf_meta["size_mb"],
                "shorts_video_files": [s["video_file"] for s in shorts_rendered],
            },
        )
