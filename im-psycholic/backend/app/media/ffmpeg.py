"""ffmpeg helpers - rendering, assembly, Shorts extraction, audio mixing.

All heavy work runs in threads (asyncio.to_thread) to keep the API responsive.
"""
from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import Optional


class FFmpegError(RuntimeError):
    pass


def run(args: list[str], timeout: int = 1800) -> str:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise FFmpegError(f"ffmpeg timed out after {timeout}s: {' '.join(cmd[:8])}...") from e
    if proc.returncode != 0:
        raise FFmpegError(f"ffmpeg failed ({proc.returncode}): {proc.stderr[-1200:]}")
    return proc.stdout


def probe_duration(path: str) -> float:
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "json", path]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise FFmpegError(f"ffprobe failed: {proc.stderr[-600:]}")
    try:
        return float(json.loads(proc.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError) as e:
        raise FFmpegError(f"ffprobe unparseable: {e}") from e


def probe_video(path: str) -> dict:
    cmd = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise FFmpegError(f"ffprobe failed: {proc.stderr[-600:]}")
    return json.loads(proc.stdout)


def audio_stats(path: str) -> dict:
    """Measure loudness (dB) with ffmpeg volumedetect - real, no estimates."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", path,
           "-af", "volumedetect", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired as e:
        raise FFmpegError(f"volumedetect timed out: {path}") from e
    text = (proc.stderr or "") + (proc.stdout or "")
    def _val(name: str) -> Optional[float]:
        m = re.search(rf"{name}:\s*(-?[\d.]+)\s*dB", text)
        return float(m.group(1)) if m else None
    return {"mean_db": _val("mean_volume"), "max_db": _val("max_volume")}


def animate_still(still: str, out: str, duration: int, fps: int = 30) -> None:
    """Ken Burns camera move on a still -> cinematic clip (local provider).

    Images arrive square (1024x1024) from the image providers, so the frame is
    filled with an aspect-preserving scale + crop; a plain scale would stretch
    the characters horizontally and distort the whole look.
    """
    d = max(3, int(duration))
    frames = d * fps
    # alternate push-in / pull-out for visual variety per scene index
    vf = (
        f"scale=3840:2160:force_original_aspect_ratio=increase,"
        f"crop=3840:2160:(iw-3840)/2:(ih-2160)*0.35,"
        f"zoompan=z='min(zoom+0.0009,1.25)':"
        f"d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps={fps},"
        f"eq=contrast=1.06:saturation=1.08,format=yuv420p"
    )
    run(["-loop", "1", "-i", still, "-vf", vf, "-t", str(d), "-c:v", "libx264",
         "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", out], timeout=600)


def concat_clips(paths: list[str], out: str) -> None:
    if not paths:
        raise FFmpegError("no clips to concat")
    if len(paths) == 1:
        Path(out).write_bytes(Path(paths[0]).read_bytes())
        return
    listfile = out + ".concat.txt"
    with open(listfile, "w", encoding="utf-8") as f:
        for p in paths:
            f.write(f"file '{Path(p).resolve()}'\n")
    run(["-f", "concat", "-safe", "0", "-i", listfile, "-c", "copy", out])
    Path(listfile).unlink(missing_ok=True)


def assemble_segments(video_paths: list[str], audio_paths: list[str], out: str) -> str:
    """Build the final video from (clip, voice line) segments.

    Per segment: the clip is looped/trimmed so it lasts at least as long as
    its voice line (never cut speech), then muxed. Segments are concatenated.
    """
    if not video_paths:
        raise FFmpegError("no video segments")
    n = min(len(video_paths), len(audio_paths)) if audio_paths else len(video_paths)
    workdir = Path(out).parent / "_segments"
    workdir.mkdir(parents=True, exist_ok=True)
    muxed: list[str] = []
    for i in range(n):
        v, a = video_paths[i], audio_paths[i]
        dur_v = probe_duration(v)
        dur_a = probe_duration(a)
        target = max(dur_v, dur_a) + 0.05
        seg_out = str(workdir / f"seg_{i:03d}.mp4")
        loop_count = int(target // dur_v) + 1 if dur_v > 0 else 0
        args = ["-stream_loop", str(max(loop_count - 1, 0)), "-i", v, "-i", a,
                "-map", "0:v:0", "-map", "1:a:0",
                "-t", f"{target:.3f}", "-c:v", "libx264", "-preset", "veryfast",
                "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-ac", "2", seg_out]
        run(args, timeout=1800)
        muxed.append(seg_out)
    if len(muxed) == 1:
        Path(out).write_bytes(Path(muxed[0]).read_bytes())
    else:
        concat_clips(muxed, out)
    return out


def mux_audio(video: str, audio: str, out: str, shortest: bool = True) -> None:
    args = ["-i", video, "-i", audio, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-map", "0:v:0", "-map", "1:a:0"]
    if shortest:
        args.append("-shortest")
    args.append(out)
    run(args, timeout=3600)


def mix_audio(main_audio: str, bgm: Optional[str], out: str,
              bgm_volume: float = 0.12, sfx: Optional[list[tuple[str, float]]] = None) -> None:
    """Dialogue stays primary; BGM ducked under it; optional timed SFX."""
    inputs = ["-i", main_audio]
    filters = ["[0:a]aresample=48000[main]"]
    if bgm and Path(bgm).exists():
        inputs += ["-i", bgm]
        filters.append(f"[1:a]aresample=48000,volume={bgm_volume},aloop=loop=-1:size=2e9[bgm]")
        filters.append("[main][bgm]amix=inputs=2:duration=first:dropout_transition=3[mix]")
        out_label = "[mix]"
    else:
        out_label = "[main]"
    run(inputs + ["-filter_complex", ";".join(filters), "-map", out_label,
                  "-c:a", "aac", "-b:a", "192k", out], timeout=3600)


def burn_subtitles(video: str, srt: str, out: str, font: Optional[str] = None) -> None:
    style = ("FontName=DejaVu Sans,FontSize=14,Bold=1,PrimaryColour=&H00FFFFFF,"
             "OutlineColour=&H80000000,BorderStyle=1,Outline=2,Shadow=0,MarginV=32")
    sub_filter = f"subtitles={shlex.quote(srt)}:force_style={shlex.quote(style)}"
    run(["-i", video, "-vf", sub_filter, "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy", out], timeout=3600)


def prepend_intro(intro: str, content: str, out: str) -> None:
    """Concatenate a 9:16 intro card before a rendered Short (normalised)."""
    run(["-i", intro, "-i", content, "-filter_complex",
         "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
         "crop=1080:1920,setsar=1,fps=30[v0];"
         "[1:v]scale=1080:1920:force_original_aspect_ratio=increase,"
         "crop=1080:1920,setsar=1,fps=30[v1];"
         "[v0][v1]concat=n=2:v=1:a=0[v];"
         "[0:a]aresample=48000,pan=stereo|c0=c0|c1=c1[a0];"
         "[1:a]aresample=48000,pan=stereo|c0=c0|c1=c1[a1];"
         "[a0][a1]concat=n=2:v=0:a=1[a]",
         "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", out], timeout=1800)


def to_vertical(video: str, out: str, seconds: Optional[float] = None) -> None:
    """Center-crop / pad to 9:16 for Shorts (keeps subject centered)."""
    vf = ("scale=1080:1920:force_original_aspect_ratio=increase,"
          "crop=1080:1920,setsar=1")
    args = ["-i", video, "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-c:a", "aac"]
    if seconds:
        args += ["-t", f"{seconds:.2f}"]
    args.append(out)
    run(args, timeout=1800)


def extract_segment(video: str, start: float, duration: float, out: str,
                    reencode: bool = True) -> None:
    args = ["-ss", f"{start:.3f}", "-i", video, "-t", f"{duration:.3f}"]
    if reencode:
        args += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                 "-c:a", "aac"]
    else:
        args += ["-c", "copy"]
    args.append(out)
    run(args, timeout=1800)


def generate_srt(segments: list[dict], out: str, max_words_per_cue: int = 9) -> str:
    """segments: [{start, end, text}] (seconds). Splits long lines into readable cues."""
    def ts(t: float) -> str:
        ms = int(round((t - int(t)) * 1000))
        s = int(t) % 60
        m = (int(t) // 60) % 60
        h = int(t) // 3600
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    idx = 1
    with open(out, "w", encoding="utf-8") as f:
        for seg in segments:
            text = str(seg.get("text", "")).replace("\n", " ").strip()
            if not text:
                continue
            start = float(seg["start"])
            end = float(seg["end"])
            words = text.split()
            if len(words) <= max_words_per_cue or end <= start:
                f.write(f"{idx}\n{ts(start)} --> {ts(end)}\n{text}\n\n")
                idx += 1
                continue
            chunks = [" ".join(words[i:i + max_words_per_cue])
                      for i in range(0, len(words), max_words_per_cue)]
            total_words = len(words)
            cur = start
            for chunk in chunks:
                dur = (end - start) * (len(chunk.split()) / total_words)
                nxt = min(end, cur + dur)
                f.write(f"{idx}\n{ts(cur)} --> {ts(nxt)}\n{chunk}\n\n")
                idx += 1
                cur = nxt
    return out


def overlay_bgm(video: str, bgm: str, out: str, volume: float = 0.12) -> None:
    """Mix ducked background music under the existing dialogue track (video copied)."""
    run(["-i", video, "-i", bgm,
         "-filter_complex", f"[1:a]volume={volume},aresample=48000[b];"
                            f"[0:a][b]amix=inputs=2:duration=first:dropout_transition=3[a]",
         "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
         out], timeout=3600)


def concat_audio_files(paths: list[str], out: str) -> str:
    if not paths:
        raise FFmpegError("no audio files")
    if len(paths) == 1:
        Path(out).write_bytes(Path(paths[0]).read_bytes())
        return out
    inputs: list[str] = []
    for p in paths:
        inputs += ["-i", p]
    fc = "".join(f"[{i}:a]" for i in range(len(paths))) + \
        f"concat=n={len(paths)}:v=0:a=1[a]"
    run(inputs + ["-filter_complex", fc, "-map", "[a]", "-c:a", "libmp3lame",
                  "-q:a", "2", out], timeout=1800)
    return out
