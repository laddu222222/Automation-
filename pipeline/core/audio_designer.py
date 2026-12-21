from __future__ import annotations

import math
import os
import random
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

from pipeline.core.audio_mixer import find_and_extract_sfx_archives, measure_peak_dbfs

SAMPLE_RATE = 48000


def is_silent_wav(wav_path: Path, threshold_db: float = -75.0) -> bool:
    """Return True if WAV is missing, tiny, or effectively pure silence."""
    if not wav_path.is_file() or wav_path.stat().st_size < 256:
        return True
    peak = measure_peak_dbfs(wav_path)
    return peak <= threshold_db


def _clamp_s16(val: float) -> int:
    if val >= 1.0:
        return 32767
    if val <= -1.0:
        return -32767
    return int(val * 32767.0)


def generate_ambient_bgm_wav(
    out_path: Path,
    duration: float = 60.0,
    sample_rate: int = SAMPLE_RATE,
) -> Path:
    """Synthesize a warm, moody dark-psychology ambient podcast bed (48 kHz stereo PCM).

    Uses a slow D-minor / F-major9 harmonic progression with gentle LFO warmth,
    subtle sub-bass pulse, and studio air shimmer—designed to sit cleanly under voice
    after audio_mixer's -24 dB level, 250 Hz-3 kHz EQ dip, and sidechain ducking.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    dur = max(4.0, float(duration))
    total_samples = int(round(dur * sample_rate))

    # D minor 9 -> Bb major 7 -> G minor 7 -> A sus4 (warm dark podcast bed)
    chords = [
        (73.42, 146.83, 174.61, 220.00, 329.63),  # Dm9
        (58.27, 116.54, 174.61, 207.65, 293.66),  # Bbmaj7
        (49.00, 98.00, 146.83, 174.61, 233.08),   # Gm7
        (55.00, 110.00, 164.81, 220.00, 293.66),  # Asus4
    ]
    chord_len = max(4.0, dur / 4.0)
    fade_in_samples = int(0.8 * sample_rate)
    fade_out_samples = int(0.8 * sample_rate)

    raw_frames = bytearray(total_samples * 4)
    two_pi = 2.0 * math.pi
    rng = random.Random(42)

    for i in range(total_samples):
        t = i / sample_rate
        chord_pos = (t / chord_len) % len(chords)
        c_idx = int(chord_pos) % len(chords)
        c_next = (c_idx + 1) % len(chords)
        c_frac = chord_pos - int(chord_pos)
        # Smooth crossfade in final 25% of each chord bar
        blend = 0.0
        if c_frac > 0.75:
            blend = (c_frac - 0.75) / 0.25
            blend = 0.5 - 0.5 * math.cos(math.pi * blend)

        freqs_a = chords[c_idx]
        freqs_b = chords[c_next]

        l_val = 0.0
        r_val = 0.0

        # Subtle rhythmic low pulse (60 BPM feel)
        pulse = 0.72 + 0.28 * math.sin(two_pi * 0.5 * t)

        for k in range(len(freqs_a)):
            fa = freqs_a[k]
            fb = freqs_b[k]
            f = fa * (1.0 - blend) + fb * blend
            detune = 1.0 + (0.0022 if k % 2 == 0 else -0.0022)
            weight = 0.28 if k == 0 else (0.18 if k == 1 else 0.11)
            if k == 0:
                weight *= pulse
            ph_l = two_pi * f * t
            ph_r = two_pi * f * detune * t + (0.35 * k)
            # Soft warm harmonic (fundamental + tiny 2nd harmonic)
            s_l = math.sin(ph_l) + 0.14 * math.sin(2.0 * ph_l)
            s_r = math.sin(ph_r) + 0.14 * math.sin(2.0 * ph_r)
            pan = 0.35 if k % 2 == 0 else 0.65
            l_val += s_l * weight * (1.1 - pan)
            r_val += s_r * weight * (0.4 + pan)

        # Very gentle air shimmer
        air = (rng.random() - 0.5) * 0.008
        l_val += air
        r_val -= air

        env = 1.0
        if i < fade_in_samples:
            env = i / max(1, fade_in_samples)
        elif i > total_samples - fade_out_samples:
            env = (total_samples - i) / max(1, fade_out_samples)

        # Peak around -6 dBFS (~0.50 linear) so audio_mixer -24 dB & -14 dB swell behave predictably
        sample_l = _clamp_s16(l_val * 0.65 * env)
        sample_r = _clamp_s16(r_val * 0.65 * env)
        struct.pack_into("<hh", raw_frames, i * 4, sample_l, sample_r)

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(raw_frames)

    return out_path


def _add_whoosh(
    buf_l: list[float],
    buf_r: list[float],
    start_sec: float,
    dur_sec: float = 0.45,
    amp: float = 0.28,
    sample_rate: int = SAMPLE_RATE,
    seed: int = 7,
) -> None:
    """Synthesize a smooth studio camera-cut whoosh transition into stereo buffers."""
    start_i = max(0, int(round(start_sec * sample_rate)))
    count = int(round(dur_sec * sample_rate))
    total = len(buf_l)
    rng = random.Random(seed)
    lp_l = 0.0
    lp_r = 0.0
    for k in range(count):
        idx = start_i + k
        if idx >= total:
            break
        u = k / max(1, count - 1)
        env = math.sin(math.pi * u) ** 1.6
        # Sweep cutoff from ~180 Hz -> 1400 Hz -> 300 Hz
        cutoff = 0.02 + 0.14 * math.sin(math.pi * u)
        n_l = rng.random() * 2.0 - 1.0
        n_r = rng.random() * 2.0 - 1.0
        lp_l = lp_l + cutoff * (n_l - lp_l)
        lp_r = lp_r + cutoff * (n_r - lp_r)
        sub = 0.35 * math.sin(2.0 * math.pi * (95.0 + 70.0 * u) * (k / sample_rate))
        buf_l[idx] += (lp_l * 1.4 + sub) * env * amp
        buf_r[idx] += (lp_r * 1.4 + sub) * env * amp


def _add_chime(
    buf_l: list[float],
    buf_r: list[float],
    start_sec: float,
    base_freq: float = 523.25,
    dur_sec: float = 1.1,
    amp: float = 0.24,
    sample_rate: int = SAMPLE_RATE,
) -> None:
    """Synthesize a clean broadcast accent chime / insight ding."""
    start_i = max(0, int(round(start_sec * sample_rate)))
    count = int(round(dur_sec * sample_rate))
    total = len(buf_l)
    two_pi = 2.0 * math.pi
    for k in range(count):
        idx = start_i + k
        if idx >= total:
            break
        t = k / sample_rate
        attack = min(1.0, t / 0.012)
        decay = math.exp(-3.6 * t)
        env = attack * decay
        s = (
            0.65 * math.sin(two_pi * base_freq * t)
            + 0.25 * math.sin(two_pi * (base_freq * 1.5) * t)
            + 0.10 * math.sin(two_pi * (base_freq * 2.0) * t)
        )
        buf_l[idx] += s * env * amp * 0.92
        buf_r[idx] += s * env * amp * 1.0


def _add_low_boom(
    buf_l: list[float],
    buf_r: list[float],
    start_sec: float,
    dur_sec: float = 0.75,
    amp: float = 0.32,
    sample_rate: int = SAMPLE_RATE,
) -> None:
    """Synthesize a subtle deep broadcast sting/impact for hook or climax scenes."""
    start_i = max(0, int(round(start_sec * sample_rate)))
    count = int(round(dur_sec * sample_rate))
    total = len(buf_l)
    two_pi = 2.0 * math.pi
    phase = 0.0
    for k in range(count):
        idx = start_i + k
        if idx >= total:
            break
        t = k / sample_rate
        freq = 110.0 * math.exp(-2.8 * t) + 46.0
        phase += two_pi * freq / sample_rate
        env = min(1.0, t / 0.01) * math.exp(-4.2 * t)
        val = math.sin(phase) * env * amp
        buf_l[idx] += val
        buf_r[idx] += val


def _load_wav_mono_or_stereo(wav_path: Path, sample_rate: int = SAMPLE_RATE) -> tuple[list[float], list[float]]:
    """Decode an arbitrary audio clip to 48 kHz stereo float samples via FFmpeg."""
    tmp_wav = wav_path.with_suffix(".tmp_48k.wav")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(wav_path),
            "-ar",
            str(sample_rate),
            "-ac",
            "2",
            "-t",
            "2.5",
            "-c:a",
            "pcm_s16le",
            str(tmp_wav),
        ],
        capture_output=True,
        check=True,
    )
    try:
        with wave.open(str(tmp_wav), "rb") as wf:
            raw = wf.readframes(wf.getnframes())
    finally:
        tmp_wav.unlink(missing_ok=True)

    count = len(raw) // 4
    left: list[float] = []
    right: list[float] = []
    for l_s, r_s in struct.iter_unpack("<hh", raw[: count * 4]):
        left.append(l_s / 32768.0)
        right.append(r_s / 32768.0)
    return left, right


def generate_scene_synced_sfx_wav(
    out_path: Path,
    scene_durations: list[float],
    extracted_sfx_files: list[Path] | None = None,
    sample_rate: int = SAMPLE_RATE,
) -> Path:
    """Build a 48 kHz stereo SFX stem aligned to scene transition timestamps.

    If extracted audio files from 2.zip / 3.zip / Audio by Mr. YTR.zip are supplied,
    places those real clips at transition cues; otherwise synthesizes crisp broadcast
    whooshes, opening hook boom, mid-point insight chime, and closing chime.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total_dur = max(4.0, sum(max(0.5, float(d)) for d in scene_durations)) if scene_durations else 60.0
    total_samples = int(round(total_dur * sample_rate))
    buf_l = [0.0] * total_samples
    buf_r = [0.0] * total_samples

    # Compute exact cut timestamps from scenes
    cut_times: list[float] = []
    cursor = 0.0
    for idx, dur in enumerate(scene_durations):
        if idx > 0:
            cut_times.append(cursor)
        cursor += max(0.5, float(dur))

    # Decode up to 6 real extracted SFX clips if zip packs were provided
    loaded_clips: list[tuple[list[float], list[float]]] = []
    if extracted_sfx_files:
        for clip_path in sorted(extracted_sfx_files)[:6]:
            try:
                loaded_clips.append(_load_wav_mono_or_stereo(clip_path, sample_rate=sample_rate))
            except Exception:
                pass

    # 1. Opening hook impact + chime
    _add_low_boom(buf_l, buf_r, start_sec=0.04, dur_sec=0.7, amp=0.30, sample_rate=sample_rate)
    _add_chime(buf_l, buf_r, start_sec=0.12, base_freq=587.33, dur_sec=0.95, amp=0.18, sample_rate=sample_rate)

    # 2. Scene cut transitions (real extracted clips if present, else smooth studio whoosh + periodic accent)
    for c_idx, t_cut in enumerate(cut_times):
        place_t = max(0.0, t_cut - 0.18)
        if loaded_clips:
            cl_l, cl_r = loaded_clips[c_idx % len(loaded_clips)]
            start_i = int(round(place_t * sample_rate))
            # Normalize clip peak lightly before adding
            peak = max(max((abs(x) for x in cl_l), default=0.0), max((abs(x) for x in cl_r), default=0.0), 1e-4)
            scale = 0.30 / peak
            for k in range(len(cl_l)):
                pos = start_i + k
                if pos >= total_samples:
                    break
                buf_l[pos] += cl_l[k] * scale
                buf_r[pos] += cl_r[k] * scale
        else:
            _add_whoosh(buf_l, buf_r, start_sec=place_t, dur_sec=0.42, amp=0.25, sample_rate=sample_rate, seed=10 + c_idx)
            if c_idx == len(cut_times) // 2:
                _add_chime(buf_l, buf_r, start_sec=t_cut + 0.05, base_freq=659.25, dur_sec=1.0, amp=0.20, sample_rate=sample_rate)

    # 3. Outro closing chime just as BGM swells
    if total_dur > 8.0:
        _add_chime(buf_l, buf_r, start_sec=max(1.0, total_dur - 5.0), base_freq=440.0, dur_sec=1.2, amp=0.20, sample_rate=sample_rate)

    # Normalize buffer peak safely to ~ -9.0 dBFS (0.3548 linear) so it sits crisply in mix
    max_amp = max(max((abs(x) for x in buf_l), default=0.0), max((abs(x) for x in buf_r), default=0.0))
    if max_amp > 1e-5:
        gain = 0.3548 / max_amp
    else:
        gain = 1.0

    raw_frames = bytearray(total_samples * 4)
    for i in range(total_samples):
        struct.pack_into("<hh", raw_frames, i * 4, _clamp_s16(buf_l[i] * gain), _clamp_s16(buf_r[i] * gain))

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(raw_frames)

    return out_path


def ensure_episode_audio_stems(
    audio_dir: Path,
    total_duration: float = 60.0,
    scene_durations: list[float] | None = None,
    search_dirs: list[Path] | None = None,
    force_replace_silent: bool = True,
) -> dict[str, Any]:
    """Ensure sfx_track.wav and bgm_loop.wav contain real audible audio (never -91 dB anullsrc)."""
    audio_dir.mkdir(parents=True, exist_ok=True)
    sfx_path = audio_dir / "sfx_track.wav"
    bgm_path = audio_dir / "bgm_loop.wav"

    # Respect explicit opt-out for automated unit tests targeting silent failure cases
    if os.environ.get("PODCAST_DISABLE_AUTO_STEMS", "").strip() == "1":
        return {"sfx_generated": False, "bgm_generated": False, "extracted_sfx_count": 0}

    extract_dest = audio_dir / "master_work" / "extracted_sfx"
    dirs = search_dirs or [
        audio_dir,
        audio_dir.parent,
        Path.cwd(),
        Path.cwd() / "audio",
        Path.cwd() / "assets",
    ]
    extracted_sfx = find_and_extract_sfx_archives(dirs, extract_dest)

    # Auto-detect episode.json if scene_durations wasn't passed
    if not scene_durations:
        ep_json = audio_dir.parent / "episode.json"
        if ep_json.is_file():
            try:
                import json
                data = json.loads(ep_json.read_text(encoding="utf-8"))
                scene_durations = [float(s.get("duration", 4.0)) for s in data.get("scenes", [])]
            except Exception:
                scene_durations = None
        if not scene_durations:
            # Default 10-scene cadence matching build_video.sh
            scene_durations = [4.0, 5.0, 6.0, 7.0, 7.0, 6.0, 7.0, 7.0, 6.0, 5.0]
            scale = total_duration / sum(scene_durations)
            scene_durations = [round(d * scale, 2) for d in scene_durations]

    bgm_generated = False
    if not bgm_path.is_file() or (force_replace_silent and is_silent_wav(bgm_path)):
        generate_ambient_bgm_wav(bgm_path, duration=max(16.0, float(total_duration)))
        bgm_generated = True

    sfx_generated = False
    if not sfx_path.is_file() or (force_replace_silent and is_silent_wav(sfx_path)):
        generate_scene_synced_sfx_wav(
            sfx_path,
            scene_durations=scene_durations,
            extracted_sfx_files=extracted_sfx,
        )
        sfx_generated = True

    return {
        "sfx_generated": sfx_generated,
        "bgm_generated": bgm_generated,
        "extracted_sfx_count": len(extracted_sfx),
    }
