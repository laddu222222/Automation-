from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.core.tts_client import (
    EDGE_VOICES,
    GEMINI_VOICES,
    assemble_master_mp3,
    create_silence_wav,
    resolve_tts_backend,
    synthesize_turn_to_wav,
)
from pipeline.stages.base import PipelineStage

_INTER_TURN_PAUSE_SEC = 0.28


def _format_mm_ss_ms(seconds: float) -> str:
    mins = int(seconds // 60)
    secs = seconds % 60.0
    return f"{mins:02d}:{secs:05.2f}"


def _render_voice_markdown(manifest: dict[str, Any]) -> str:
    lines = [
        f"# Voice & Audio Manifest — {manifest['topic_title']}",
        "",
        f"- **Episode ID:** {manifest['episode_id']}",
        f"- **TTS Backend:** `{manifest['tts_backend']}` ({manifest['tts_model_or_engine']})",
        f"- **Master Mastering:** {manifest['mastering']}",
        f"- **Long-Form Audio:** `{manifest['long_form']['audio_file']}` ({manifest['long_form']['total_duration_seconds']:.2f}s / {manifest['long_form']['total_duration_minutes']:.2f} min)",
        "",
        "## Voice Casting",
        "",
        f"- **Male Host (Liam):** `{manifest['voices']['male_host']['voice']}`",
        f"- **Female Guest (Elena):** `{manifest['voices']['female_guest']['voice']}`",
        "",
        "## Long-Form Turn Timestamps",
        "",
    ]
    for turn in manifest["long_form"]["turns"]:
        lines.append(
            f"- **Turn {turn['turn_index']:02d} [{_format_mm_ss_ms(turn['start_sec'])}–{_format_mm_ss_ms(turn['end_sec'])}]** "
            f"`{turn['speaker']}` (`{turn['voice']}`, {turn['duration_sec']:.2f}s)"
        )
    lines.append("")
    for short in manifest["shorts"]:
        lines.append(
            f"## Short #{short['short_index']} — `{short['audio_file']}` ({short['total_duration_seconds']:.2f}s)"
        )
        lines.append("")
        for turn in short["turns"]:
            lines.append(
                f"- **Beat {turn['turn_index']:02d} [{turn['start_sec']:.2f}s–{turn['end_sec']:.2f}s]** "
                f"`{turn['speaker']}` (`{turn['voice']}`, {turn['duration_sec']:.2f}s)"
            )
        lines.append("")
    return "\n".join(lines)


class VoiceGenerationStage(PipelineStage):
    stage_id = "06_voice_generation"
    order = 6
    name = "Male & Female Voice Generation"
    milestone = "M06"
    description = (
        "Synthesizes distinct male host and female guest neural voices using "
        "free-tier edge-tts (or Gemini Flash Lite TTS fallback) with exact line timestamps "
        "and -16 LUFS ffmpeg mastering."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="GEMINI_API_KEY",
            required=False,
            paid_api=False,
            description="Gemini API key used automatically for Gemini TTS when edge-tts is unavailable locally.",
        ),
        CredentialRequirement(
            env_var="ELEVENLABS_API_KEY",
            required=False,
            paid_api=True,
            description="Optional paid TTS key; free-tier edge-tts / Gemini TTS is configured as default.",
        ),
    )

    def execute(
        self,
        ctx: EpisodeRunContext,
        config: PipelineConfig,
        state: CheckpointStateStore,
        logger: PipelineLogger,
    ) -> StageResult:
        self.ensure_ready()

        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            raise PermanentStageError("ffmpeg and ffprobe binaries are required for audio mastering.")

        backend = resolve_tts_backend(config.tts_provider)
        engine_label = (
            "edge-tts neural voices"
            if backend == "edge-tts"
            else "gemini-3.8-flash-lite-tts"
        )
        voice_map = EDGE_VOICES if backend == "edge-tts" else GEMINI_VOICES

        script_outputs = state.get_stage_outputs("02_script_generation")
        script_rel = script_outputs.get("script_file")
        if not script_rel:
            raise PermanentStageError("Stage 02 script output missing from checkpoint state.")

        script_path = config.root_dir / str(script_rel)
        if not script_path.is_file():
            raise PermanentStageError(f"Script file not found: {script_path}")

        script_data = json.loads(script_path.read_text(encoding="utf-8"))
        lf_dialogue: list[dict[str, Any]] = script_data["long_form"]["dialogue"]
        shorts_list: list[dict[str, Any]] = script_data["shorts"]

        run_dir = Path(ctx.run_dir)
        audio_dir = run_dir / "audio"
        turns_dir = audio_dir / "turns"
        temp_dir = audio_dir / "tmp"
        turns_dir.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=True, exist_ok=True)

        logger.log(
            "INFO",
            self.stage_id,
            f"Synthesizing dual-speaker voices using backend={backend} ({engine_label}).",
        )

        # Build ordered synthesis jobs for long-form + Shorts
        lf_jobs: list[tuple[dict[str, Any], Path]] = []
        for turn in lf_dialogue:
            idx = int(turn["turn_index"])
            speaker = str(turn["speaker"])
            wav_path = turns_dir / f"lf_{idx:02d}_{speaker}.wav"
            lf_jobs.append((turn, wav_path))

        short_jobs: list[tuple[int, list[tuple[dict[str, Any], Path]]]] = []
        for sh in shorts_list:
            s_idx = int(sh["short_index"])
            s_turn_jobs: list[tuple[dict[str, Any], Path]] = []
            for st in sh["dialogue"]:
                t_idx = int(st["turn_index"])
                speaker = str(st["speaker"])
                wav_path = turns_dir / f"s{s_idx}_{t_idx:02d}_{speaker}.wav"
                s_turn_jobs.append((st, wav_path))
            short_jobs.append((s_idx, s_turn_jobs))

        def _run_job(item: tuple[dict[str, Any], Path]) -> tuple[float, str]:
            turn, wav_path = item
            return synthesize_turn_to_wav(
                text=str(turn["text"]),
                speaker=str(turn["speaker"]),
                delivery_note=str(turn.get("delivery_note", "")),
                output_wav=wav_path,
                backend=backend,
                temp_dir=temp_dir,
            )

        all_jobs = list(lf_jobs)
        for _, s_list in short_jobs:
            all_jobs.extend(s_list)

        workers = 2 if backend == "edge-tts" else 1
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_run_job, all_jobs))

        # Map results back to long-form and shorts in deterministic order
        silence_wav = temp_dir / "pause_280ms.wav"
        actual_pause = create_silence_wav(silence_wav, _INTER_TURN_PAUSE_SEC)

        cursor = 0.0
        lf_turns_manifest: list[dict[str, Any]] = []
        lf_wavs: list[Path] = []
        result_offset = 0

        for idx, (turn, wav_path) in enumerate(lf_jobs):
            dur_sec, voice_name = results[result_offset + idx]
            start_sec = round(cursor, 3)
            end_sec = round(cursor + dur_sec, 3)
            lf_wavs.append(wav_path)
            lf_turns_manifest.append(
                {
                    "turn_index": int(turn["turn_index"]),
                    "speaker": str(turn["speaker"]),
                    "voice": voice_name,
                    "start_sec": start_sec,
                    "end_sec": end_sec,
                    "duration_sec": dur_sec,
                    "audio_file": str(wav_path.relative_to(config.root_dir)),
                }
            )
            cursor = end_sec + (actual_pause if idx < len(lf_jobs) - 1 else 0.0)

        result_offset += len(lf_jobs)

        lf_master_mp3 = audio_dir / "long_form.mp3"
        lf_master_dur = assemble_master_mp3(
            turn_wavs=lf_wavs,
            silence_wav=silence_wav,
            output_mp3=lf_master_mp3,
            concat_list_path=temp_dir / "concat_long_form.txt",
        )

        shorts_manifest: list[dict[str, Any]] = []
        for s_idx, s_turn_jobs in short_jobs:
            s_cursor = 0.0
            s_turns_meta: list[dict[str, Any]] = []
            s_wavs: list[Path] = []
            for j_idx, (st, wav_path) in enumerate(s_turn_jobs):
                dur_sec, voice_name = results[result_offset + j_idx]
                start_sec = round(s_cursor, 3)
                end_sec = round(s_cursor + dur_sec, 3)
                s_wavs.append(wav_path)
                s_turns_meta.append(
                    {
                        "turn_index": int(st["turn_index"]),
                        "speaker": str(st["speaker"]),
                        "voice": voice_name,
                        "start_sec": start_sec,
                        "end_sec": end_sec,
                        "duration_sec": dur_sec,
                        "audio_file": str(wav_path.relative_to(config.root_dir)),
                    }
                )
                s_cursor = end_sec + (actual_pause if j_idx < len(s_turn_jobs) - 1 else 0.0)
            result_offset += len(s_turn_jobs)

            short_mp3 = audio_dir / f"short_{s_idx}.mp3"
            short_dur = assemble_master_mp3(
                turn_wavs=s_wavs,
                silence_wav=silence_wav,
                output_mp3=short_mp3,
                concat_list_path=temp_dir / f"concat_short_{s_idx}.txt",
            )
            shorts_manifest.append(
                {
                    "short_index": s_idx,
                    "audio_file": str(short_mp3.relative_to(config.root_dir)),
                    "total_duration_seconds": short_dur,
                    "turn_count": len(s_turns_meta),
                    "turns": s_turns_meta,
                }
            )

        manifest: dict[str, Any] = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": script_data["topic_title"],
            "tts_backend": backend,
            "tts_model_or_engine": engine_label,
            "mastering": "80Hz HPF + compressor + loudnorm I=-14 TP=-1.5 LRA=11 · -1.2 dBTP limiter · 48kHz Stereo 192kbps MP3",
            "inter_turn_pause_seconds": actual_pause,
            "voices": {
                "male_host": voice_map["male_host"],
                "female_guest": voice_map["female_guest"],
            },
            "long_form": {
                "audio_file": str(lf_master_mp3.relative_to(config.root_dir)),
                "total_duration_seconds": lf_master_dur,
                "total_duration_minutes": round(lf_master_dur / 60.0, 2),
                "turn_count": len(lf_turns_manifest),
                "turns": lf_turns_manifest,
            },
            "shorts": shorts_manifest,
        }

        manifest_json = run_dir / "06_voice_manifest.json"
        manifest_md = run_dir / "06_voice_manifest_readable.md"
        manifest_json.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        manifest_md.write_text(_render_voice_markdown(manifest), encoding="utf-8")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": script_data["topic_title"],
                "topic_hash": script_data["topic_hash"],
                "audio_duration_seconds": lf_master_dur,
                "tts_backend": backend,
                "status": "voice_generated",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Mastered long-form audio ({lf_master_dur:.1f}s) and {len(shorts_manifest)} Shorts via {backend}.",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "voice_manifest_file": str(manifest_json.relative_to(config.root_dir)),
                "readable_voice_manifest_file": str(manifest_md.relative_to(config.root_dir)),
                "long_form_audio_file": str(lf_master_mp3.relative_to(config.root_dir)),
                "long_form_duration_seconds": lf_master_dur,
                "tts_backend": backend,
                "shorts_audio_files": [s["audio_file"] for s in shorts_manifest],
            },
        )
