from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from pipeline.core.gemini_client import GEMINI_API_BASE, get_configured_gemini_keys
from pipeline.core.retry import PermanentStageError, TransientStageError, run_with_retry

DEFAULT_TTS_MODEL = "gemini-3.8-flash-lite-tts"

EDGE_VOICES: dict[str, dict[str, str]] = {
    "male_host": {
        "voice": "en-US-AndrewMultilingualNeural",
        "rate": "+0%",
        "pitch": "-2Hz",
        "persona": "Male Host (Liam) - warm, naturally deep-medium baritone with subtle huskiness, mature confidence, and spontaneous podcast rhythm.",
    },
    "female_guest": {
        "voice": "en-US-EmmaMultilingualNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "persona": "Female Guest (Elena) - calm, sweet, warm, soft, smooth voice with natural breathy feminine texture and engaging behavioral insight.",
    },
}

GEMINI_VOICES: dict[str, dict[str, str]] = {
    "male_host": {
        "voice": "Charon",
        "style": "Warm, naturally deep baritone podcast host speaking with calm, mature confidence, subtle huskiness, and authentic conversational timing",
        "persona": "Male Host (Liam)",
    },
    "female_guest": {
        "voice": "Kore",
        "style": "Calm, sweet, warm, soft, smooth female behavioral psychologist with natural breathy feminine tone and empathetic emotional expression",
        "persona": "Female Guest (Elena)",
    },
}


_ROOT_DIR = Path(__file__).resolve().parents[2]
_EDGE_BRIDGE_SCRIPT = _ROOT_DIR / "server" / "edgeTtsBridge.mjs"


def has_edge_tts_support() -> bool:
    if shutil.which("edge-tts") is not None:
        return True
    try:
        import edge_tts  # type: ignore  # noqa: F401

        return True
    except ImportError:
        pass
    return (
        shutil.which("node") is not None
        and _EDGE_BRIDGE_SCRIPT.is_file()
        and (_ROOT_DIR / "node_modules" / "msedge-tts").is_dir()
    )


def resolve_tts_backend(preferred_provider: str = "edge-tts") -> str:
    """Resolve active TTS backend: edge-tts first when installed, else Gemini TTS if configured."""
    override = os.environ.get("PODCAST_TTS_PROVIDER", "").strip().lower()
    if override in ("edge-tts", "gemini-tts"):
        target = override
    else:
        target = preferred_provider.strip().lower() or "edge-tts"

    has_edge = has_edge_tts_support()
    has_gemini = bool(get_configured_gemini_keys())

    if target == "edge-tts":
        if has_edge:
            return "edge-tts"
        if has_gemini:
            return "gemini-tts"
        raise PermanentStageError(
            "Neither edge-tts nor Gemini API keys (GEMINI_API_KEY/2/3) are available for voice synthesis."
        )

    if target == "gemini-tts":
        if has_gemini:
            return "gemini-tts"
        if has_edge:
            return "edge-tts"
        raise PermanentStageError(
            "GEMINI_API_KEY is required when PODCAST_TTS_PROVIDER=gemini-tts."
        )

    raise PermanentStageError(f"Unsupported TTS provider configured: {target}")


def probe_audio_duration(audio_path: Path) -> float:
    """Measure exact duration in seconds using ffprobe."""
    if not audio_path.is_file() or audio_path.stat().st_size < 64:
        return 0.0
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return 0.0
    try:
        dur = float(proc.stdout.strip())
        return dur if dur > 0 else 0.0
    except ValueError:
        return 0.0


def standardize_to_wav(input_path: Path, output_wav: Path) -> float:
    """Convert raw synthesized audio into uniform 24kHz mono 16-bit PCM WAV."""
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-ar",
            "24000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(output_wav),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PermanentStageError(
            f"ffmpeg failed converting {input_path.name} to WAV: {proc.stderr[-300:]}"
        )
    dur = probe_audio_duration(output_wav)
    if dur <= 0.1:
        raise TransientStageError(f"Synthesized audio clip is unexpectedly empty: {output_wav.name}")
    return round(dur, 3)


def _synthesize_edge_tts(text: str, speaker: str, raw_mp3: Path) -> None:
    profile = EDGE_VOICES.get(speaker, EDGE_VOICES["male_host"])
    raw_mp3.parent.mkdir(parents=True, exist_ok=True)

    try:
        import edge_tts  # type: ignore

        async def _save() -> None:
            communicate = edge_tts.Communicate(
                text=text,
                voice=profile["voice"],
                rate=profile["rate"],
                pitch=profile["pitch"],
            )
            await communicate.save(str(raw_mp3))

        asyncio.run(_save())
        return
    except ImportError:
        pass

    cli_bin = shutil.which("edge-tts")
    if cli_bin:
        proc = subprocess.run(
            [
                cli_bin,
                "--voice",
                profile["voice"],
                "--rate",
                profile["rate"],
                "--pitch",
                profile["pitch"],
                "--text",
                text,
                "--write-media",
                str(raw_mp3),
            ],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if proc.returncode != 0:
            raise TransientStageError(f"edge-tts CLI error: {proc.stderr[-300:]}")
        return

    node_bin = shutil.which("node")
    if node_bin and _EDGE_BRIDGE_SCRIPT.is_file():
        proc = subprocess.run(
            [
                node_bin,
                str(_EDGE_BRIDGE_SCRIPT),
                "--voice",
                profile["voice"],
                "--rate",
                profile["rate"],
                "--pitch",
                profile["pitch"],
                "--text",
                text,
                "--out",
                str(raw_mp3),
            ],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if proc.returncode != 0:
            raise TransientStageError(
                f"edge-tts node bridge error: {(proc.stderr or proc.stdout)[-300:]}"
            )
        return

    raise PermanentStageError("edge-tts package, CLI, or node bridge is not available.")


def _synthesize_gemini_tts(
    text: str,
    speaker: str,
    delivery_note: str,
    raw_wav: Path,
    timeout_seconds: int = 90,
) -> None:
    keys = get_configured_gemini_keys()
    if not keys:
        raise PermanentStageError("No GEMINI_API_KEY configured for Gemini TTS.")

    profile = GEMINI_VOICES.get(speaker, GEMINI_VOICES["male_host"])
    style_instruction = profile["style"]
    if delivery_note.strip():
        style_instruction = f"{style_instruction}. Delivery cue: {delivery_note.strip()}"

    url = f"{GEMINI_API_BASE}/{DEFAULT_TTS_MODEL}:generateContent"
    payload: dict[str, Any] = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": text,
                        "speechMetadata": {
                            "style": style_instruction,
                        },
                    }
                ],
            }
        ],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {
                        "voiceName": profile["voice"],
                    }
                }
            },
        },
    }

    raw_body = ""
    for k_idx, key in enumerate(keys):
        request = urllib.request.Request(
            url=url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": key,
                "User-Agent": "aistudio-build",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as resp:
                raw_body = resp.read().decode("utf-8")
            break
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                err_body = str(exc)
            if exc.code in (429, 503) and (k_idx + 1) < len(keys):
                print(f"[GeminiTTS] HTTP {exc.code} on key {k_idx + 1}/{len(keys)}. Rotating to next key...")
                continue
            if exc.code in (400, 401, 403, 404):
                if exc.code in (401, 403) and (k_idx + 1) < len(keys):
                    continue
                raise PermanentStageError(
                    f"Gemini TTS rejected request (HTTP {exc.code}): {err_body}"
                ) from exc
            raise TransientStageError(
                f"Gemini TTS temporary error (HTTP {exc.code}): {err_body}"
            ) from exc
        except urllib.error.URLError as exc:
            if (k_idx + 1) < len(keys):
                continue
            raise TransientStageError(f"Network error calling Gemini TTS: {exc.reason}") from exc
        except TimeoutError as exc:
            if (k_idx + 1) < len(keys):
                continue
            raise TransientStageError("Gemini TTS request timed out.") from exc

    try:
        parsed = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise TransientStageError("Gemini TTS returned malformed JSON.") from exc

    candidates = parsed.get("candidates") or []
    if not candidates:
        block_reason = parsed.get("promptFeedback", {}).get("blockReason")
        raise TransientStageError(
            f"Gemini TTS returned no candidates (blockReason={block_reason})."
        )

    parts = candidates[0].get("content", {}).get("parts") or []
    b64_audio: str | None = None
    for part in parts:
        if isinstance(part, dict):
            inline = part.get("inlineData") or {}
            if isinstance(inline, dict) and inline.get("data"):
                b64_audio = str(inline["data"])
                break

    if not b64_audio:
        raise TransientStageError("Gemini TTS response contained no inline audio bytes.")

    wav_bytes = base64.b64decode(b64_audio)
    if len(wav_bytes) < 64:
        raise TransientStageError("Gemini TTS decoded audio payload was empty.")

    raw_wav.parent.mkdir(parents=True, exist_ok=True)
    raw_wav.write_bytes(wav_bytes)


def synthesize_turn_to_wav(
    text: str,
    speaker: str,
    delivery_note: str,
    output_wav: Path,
    backend: str,
    temp_dir: Path,
) -> tuple[float, str]:
    """Synthesize a single dialogue turn to standardized WAV with retry and checkpoint reuse."""
    existing_dur = probe_audio_duration(output_wav)
    if existing_dur > 0.25:
        voice_name = (
            EDGE_VOICES[speaker]["voice"]
            if backend == "edge-tts"
            else GEMINI_VOICES[speaker]["voice"]
        )
        return round(existing_dur, 3), voice_name

    clean_text = " ".join(text.split())
    if not clean_text:
        raise PermanentStageError(f"Empty dialogue line passed to TTS for {output_wav.name}.")

    temp_dir.mkdir(parents=True, exist_ok=True)

    def _attempt() -> tuple[float, str]:
        if backend == "edge-tts":
            raw_mp3 = temp_dir / f"{output_wav.stem}.raw.mp3"
            _synthesize_edge_tts(clean_text, speaker, raw_mp3)
            dur = standardize_to_wav(raw_mp3, output_wav)
            raw_mp3.unlink(missing_ok=True)
            return dur, EDGE_VOICES[speaker]["voice"]

        raw_wav = temp_dir / f"{output_wav.stem}.raw.wav"
        _synthesize_gemini_tts(clean_text, speaker, delivery_note, raw_wav)
        dur = standardize_to_wav(raw_wav, output_wav)
        raw_wav.unlink(missing_ok=True)
        return dur, GEMINI_VOICES[speaker]["voice"]

    result, _attempts = run_with_retry(_attempt, max_attempts=3, base_delay_seconds=2.5)
    return result


def create_silence_wav(silence_wav: Path, duration_sec: float = 0.28) -> float:
    """Create a deterministic room-tone silence WAV clip for conversational pauses."""
    silence_wav.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=24000:cl=mono",
            "-t",
            f"{duration_sec:.3f}",
            "-c:a",
            "pcm_s16le",
            str(silence_wav),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PermanentStageError(f"Failed generating silence gap clip: {proc.stderr[-250:]}")
    return round(probe_audio_duration(silence_wav), 3)


def assemble_master_mp3(
    turn_wavs: list[Path],
    silence_wav: Path,
    output_mp3: Path,
    concat_list_path: Path,
) -> float:
    """Concatenate ordered turn WAVs with inter-turn pauses and master to -16 LUFS stereo MP3."""
    if not turn_wavs:
        raise PermanentStageError("No synthesized turn WAVs provided for master assembly.")

    lines: list[str] = []
    for idx, wav_path in enumerate(turn_wavs):
        escaped = str(wav_path.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
        if idx < len(turn_wavs) - 1:
            sil_escaped = str(silence_wav.resolve()).replace("'", "'\\''")
            lines.append(f"file '{sil_escaped}'")

    concat_list_path.parent.mkdir(parents=True, exist_ok=True)
    concat_list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list_path),
            "-af",
            "highpass=f=80,acompressor=threshold=-20dB:ratio=2.5:attack=15:release=120:makeup=2dB,loudnorm=I=-14:TP=-1.5:LRA=11,alimiter=limit=0.871:attack=5:release=50:asc=1:level=disabled",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-b:a",
            "192k",
            str(output_mp3),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PermanentStageError(f"ffmpeg mastering failed for {output_mp3.name}: {proc.stderr[-300:]}")

    dur = probe_audio_duration(output_mp3)
    if dur <= 0.5:
        raise PermanentStageError(f"Mastered MP3 has invalid duration: {output_mp3.name}")
    return round(dur, 3)
