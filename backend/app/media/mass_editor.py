"""10-in-1 Dark Psychology Mass Editing Engine for Step 5 of pipeline_7agent."""
from __future__ import annotations

import random
import shlex
from pathlib import Path
from typing import Optional

from ..config import PROJECT_ROOT
from ..logging_setup import log
from . import ffmpeg as ff


def _pick_sfx(category: str) -> Optional[str]:
    sfx_dir = PROJECT_ROOT / "sound SFX" / category
    if not sfx_dir.exists():
        return None
    files = [p for p in sorted(sfx_dir.iterdir()) if p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a")]
    return str(random.choice(files)) if files else None


def _ass_time(t: float) -> str:
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    cs = int(round((t - int(t)) * 100)) % 100
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _build_word_ass(audio_path: str, segments: list[dict], durations: list[float], out_ass: str) -> str:
    """Extract word timestamps with faster-whisper (CPU base) or proportional fallback -> .ass."""
    words_timed: list[dict] = []
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel("base", device="cpu", compute_type="int8")
        segs, _ = model.transcribe(audio_path, word_timestamps=True)
        for seg in segs:
            for w in getattr(seg, "words", []) or []:
                txt = (w.word or "").strip()
                if txt:
                    words_timed.append({"start": float(w.start), "end": float(w.end), "word": txt})
    except Exception as e:  # noqa: BLE001
        log.warning("faster-whisper unavailable (%s), using proportional word timing", e)
        t = 0.0
        for seg, d in zip(segments, durations):
            ws = (seg.get("text") or "").split()
            if ws:
                step = d / len(ws)
                for w in ws:
                    words_timed.append({"start": t, "end": t + step, "word": w})
                    t += step

    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,DejaVu Sans,54,&H00FFFFFF,&H0000B0FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,2,2,80,80,155,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    chunk_size = 6
    for i in range(0, len(words_timed), chunk_size):
        chunk = words_timed[i:i + chunk_size]
        for idx, active in enumerate(chunk):
            parts = []
            for j, w in enumerate(chunk):
                safe = w["word"].replace("{", "").replace("}", "")
                if j == idx:
                    parts.append(r"{\c&H0000B0FF&\fscx112\fscy112}" + safe + r"{\c&H00FFFFFF&\fscx100\fscy100}")
                else:
                    parts.append(safe)
            lines.append(f"Dialogue: 0,{_ass_time(active['start'])},{_ass_time(active['end'])},Default,,0,0,0,,{' '.join(parts)}\n")
    Path(out_ass).write_text("".join(lines), encoding="utf-8")
    return out_ass


def render_viral_episode(
    clip_paths: list[str],
    audio_paths: list[str],
    segments: list[dict],
    durations: list[float],
    bgm_path: Optional[str],
    out_dir: Path,
    final_mp4: str,
) -> str:
    """Execute the 10-in-1 Dark Psychology Mass Editing Engine."""
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_video = str(out_dir / "_raw_concat.mp4")
    voice_raw = str(out_dir / "_voice_raw.mp3")
    voice_studio = str(out_dir / "_voice_studio.wav")
    mixed_audio = str(out_dir / "_mixed_audio.wav")
    ass_path = str(out_dir / "captions_gold.ass")

    # Concatenate dialogue audio & assemble base video clips
    ff.concat_audio_files(audio_paths, voice_raw)
    seg_clips = [clip_paths[i % len(clip_paths)] for i in range(len(audio_paths))]
    ff.assemble_segments(seg_clips, audio_paths, raw_video)
    total_dur = max(1.0, ff.probe_duration(raw_video))

    # 3. Studio Voice Chain (warmth + clarity + compression + subtle echo)
    ff.run([
        "-i", voice_raw,
        "-af", "equalizer=f=110:width_type=h:width=80:g=4,equalizer=f=3500:width_type=h:width=1000:g=2.5,"
               "acompressor=threshold=-18dB:ratio=3:attack=10:release=120,aecho=0.8:0.88:35:0.12",
        "-ar", "48000", "-ac", "2", voice_studio,
    ], timeout=1800)

    # 1 & 2. Auto-ducking BGM (sidechaincompress) + Timed Repo SFX (adelay + amix) + 10. -14 LUFS
    inputs = ["-i", voice_studio]
    fc: list[str] = ["[0:a]asplit=2[v_main][v_sc]"]
    mix_labels = ["[v_main]"]
    idx = 1
    if bgm_path and Path(bgm_path).exists():
        inputs += ["-stream_loop", "-1", "-i", bgm_path]
        fc.append(f"[{idx}:a]aresample=48000,volume=0.22[bgm_raw]")
        fc.append("[bgm_raw][v_sc]sidechaincompress=threshold=0.03:ratio=6:attack=20:release=250[bgm_duck]")
        mix_labels.append("[bgm_duck]")
        idx += 1

    # Layer whoosh on scene transitions & impact/glitch on twist beats
    t_cursor = 0.0
    sfx_added = 0
    for i, d in enumerate(durations):
        if i > 0 and sfx_added < 8:
            cat = "impact_hit" if i % 2 == 0 else "whoosh"
            sfx = _pick_sfx(cat)
            if sfx:
                ms = int(t_cursor * 1000)
                inputs += ["-i", sfx]
                fc.append(f"[{idx}:a]aresample=48000,volume=0.35,adelay={ms}|{ms}[sfx{idx}]")
                mix_labels.append(f"[sfx{idx}]")
                idx += 1
                sfx_added += 1
        t_cursor += d

    if len(mix_labels) > 1:
        fc.append("".join(mix_labels) + f"amix=inputs={len(mix_labels)}:duration=first:dropout_transition=2[amixed]")
        fc.append("[amixed]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
    else:
        fc.append("[v_main]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")

    ff.run(inputs + ["-filter_complex", ";".join(fc), "-map", "[aout]", "-ar", "48000", "-ac", "2", mixed_audio], timeout=1800)

    # 4. Word-by-word gold highlight .ass captions
    _build_word_ass(voice_raw, segments, durations, ass_path)

    # 5, 6, 7, 8, 9. Grain + Vignette + Bars + Glitch/Flash + Showwaves + Top Progress Bar + Captions
    flash_expr = "between(t,4.85,5.0)+between(t,14.85,15.0)"
    vf = (
        f"[0:v]scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,fps=30,"
        f"noise=alls=7:allf=t,vignette=PI/4,eq=contrast=1.08:saturation=1.05,"
        f"negate=enable='{flash_expr}',rgbashift=rh=-6:bh=6:enable='{flash_expr}',"
        f"drawbox=x=0:y=0:w=iw:h=130:color=black@1:t=fill,"
        f"drawbox=x=0:y=ih-130:w=iw:h=130:color=black@1:t=fill,"
        f"drawbox=x=0:y=0:w='iw*(t/{total_dur:.3f})':h=5:color=#FFB000@1:t=fill[vbase];"
        f"[1:a]showwaves=s=1920x90:mode=cline:colors=#FFB000@0.65:rate=30[wave];"
        f"[vbase][wave]overlay=0:H-110:shortest=1,"
        f"ass={shlex.quote(ass_path)}[vout]"
    )
    main_rendered = str(out_dir / "_main_rendered.mp4")
    ff.run([
        "-i", raw_video, "-i", mixed_audio,
        "-filter_complex", vf,
        "-map", "[vout]", "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        main_rendered,
    ], timeout=3600)

    # 10. 5-Second Viral Hook Intro at 00:00
    if total_dur > 12.0:
        hook_clip = str(out_dir / "_hook_5s.mp4")
        ff.extract_segment(main_rendered, 0.0, 5.0, hook_clip, reencode=True)
        ff.concat_clips([hook_clip, main_rendered], final_mp4)
    else:
        Path(final_mp4).write_bytes(Path(main_rendered).read_bytes())

    return final_mp4
