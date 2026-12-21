from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pipeline.core.config import PipelineConfig
from pipeline.core.gemini_client import generate_structured_json
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import CredentialRequirement, EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage

_ALLOWED_SHOTS = {
    "two_shot_wide",
    "male_host_closeup",
    "female_guest_closeup",
    "male_host_medium",
    "female_guest_medium",
}

_ALLOWED_MOTIONS = {
    "slow_push_in",
    "slow_pull_out",
    "gentle_pan_left",
    "gentle_pan_right",
    "subtle_hold",
}

_MALE_LOCK = (
    "Male podcast host with curly dark hair, amber-tinted glasses, navy blazer over gray t-shirt, "
    "orange over-ear headphones, seated in cream armchair with black boom microphone"
)
_FEMALE_LOCK = (
    "Female podcast guest with curly blonde hair, black-framed glasses, white button-up blouse, "
    "black over-ear headphones, seated in cream armchair with black boom microphone"
)
_STUDIO_LOCK = (
    "Dark charcoal acoustic-tiled podcast studio, warm round wooden table with audio mixer, "
    "small center plant, two water glasses, soft studio lighting"
)

_STORYBOARD_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "long_form_scenes": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "turn_index": {"type": "INTEGER"},
                    "camera_shot": {"type": "STRING"},
                    "motion_preset": {"type": "STRING"},
                    "expression_and_gesture": {"type": "STRING"},
                    "caption_highlight": {"type": "STRING"},
                    "concept_callout": {"type": "STRING"},
                    "visual_prompt": {"type": "STRING"},
                },
                "required": [
                    "turn_index",
                    "camera_shot",
                    "motion_preset",
                    "expression_and_gesture",
                    "caption_highlight",
                    "concept_callout",
                    "visual_prompt",
                ],
            },
        },
        "shorts_storyboards": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "short_index": {"type": "INTEGER"},
                    "vertical_layout": {"type": "STRING"},
                    "scenes": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "turn_index": {"type": "INTEGER"},
                                "camera_shot": {"type": "STRING"},
                                "motion_preset": {"type": "STRING"},
                                "caption_highlight": {"type": "STRING"},
                                "visual_prompt": {"type": "STRING"},
                            },
                            "required": [
                                "turn_index",
                                "camera_shot",
                                "motion_preset",
                                "caption_highlight",
                                "visual_prompt",
                            ],
                        },
                    },
                },
                "required": ["short_index", "vertical_layout", "scenes"],
            },
        },
    },
    "required": ["long_form_scenes", "shorts_storyboards"],
}


def _resolve_reference_asset(shot: str, speaker: str) -> str:
    if shot == "two_shot_wide":
        return "assets/characters/studio.jpg"
    if "male" in shot:
        return "assets/characters/male_host.jpg"
    if "female" in shot:
        return "assets/characters/female_guest.jpg"
    return (
        "assets/characters/male_host.jpg"
        if speaker == "male_host"
        else "assets/characters/female_guest.jpg"
    )


def _normalize_shot(raw_shot: str, speaker: str, turn_index: int) -> str:
    cleaned = raw_shot.strip().lower()
    if cleaned in _ALLOWED_SHOTS:
        return cleaned
    if turn_index == 1 or turn_index % 6 == 0:
        return "two_shot_wide"
    return "male_host_closeup" if speaker == "male_host" else "female_guest_closeup"


def _normalize_motion(raw_motion: str, turn_index: int) -> str:
    cleaned = raw_motion.strip().lower()
    if cleaned in _ALLOWED_MOTIONS:
        return cleaned
    cycle = [
        "slow_push_in",
        "gentle_pan_right",
        "slow_pull_out",
        "gentle_pan_left",
        "subtle_hold",
    ]
    return cycle[(turn_index - 1) % len(cycle)]


def _ensure_locked_prompt(raw_prompt: str, shot: str, speaker: str) -> str:
    base = raw_prompt.strip()
    if shot == "two_shot_wide":
        prefix = f"{_STUDIO_LOCK}. Left: {_MALE_LOCK}. Right: {_FEMALE_LOCK}."
    elif speaker == "male_host" or "male" in shot:
        prefix = f"{_MALE_LOCK} in {_STUDIO_LOCK}."
    else:
        prefix = f"{_FEMALE_LOCK} in {_STUDIO_LOCK}."
    return f"{prefix} {base}".strip() if base else prefix


def _format_mm_ss(total_sec: int) -> str:
    mins = total_sec // 60
    secs = total_sec % 60
    return f"{mins:02d}:{secs:02d}"


def _render_storyboard_markdown(board: dict[str, Any]) -> str:
    lines = [
        f"# Storyboard — {board['topic_title']}",
        "",
        f"- **Episode ID:** {board['episode_id']}",
        f"- **Total Duration:** {_format_mm_ss(board['long_form']['total_duration_seconds'])}",
        f"- **Long-Form Scenes:** {len(board['long_form']['scenes'])}",
        f"- **Shorts Storyboards:** {len(board['shorts'])}",
        "",
        "## Long-Form 16:9 Scenes",
        "",
    ]
    for s in board["long_form"]["scenes"]:
        lines.append(
            f"- **Scene {s['scene_index']:02d} [{_format_mm_ss(s['start_sec'])}–{_format_mm_ss(s['end_sec'])}]** "
            f"`{s['camera_shot']}` · `{s['motion_preset']}` · `{s['reference_asset']}`"
        )
        lines.append(f"  - Caption Focus: **{s['caption_highlight']}** | Callout: {s['concept_callout']}")
        lines.append(f"  - Visual: {s['visual_prompt']}")
    lines.append("")

    for short in board["shorts"]:
        lines.append(
            f"## Short #{short['short_index']} (9:16 Vertical — {short['vertical_layout']})"
        )
        lines.append("")
        for s in short["scenes"]:
            lines.append(
                f"- **Beat {s['scene_index']:02d} [{s['start_sec']}s–{s['end_sec']}s]** "
                f"`{s['camera_shot']}` · `{s['reference_asset']}` · Focus: **{s['caption_highlight']}**"
            )
        lines.append("")

    return "\n".join(lines)


class StoryboardStage(PipelineStage):
    stage_id = "03_storyboard"
    order = 3
    name = "Storyboard Creation"
    milestone = "M05"
    description = (
        "Builds beat-by-beat camera framing, speaker cues, and visual prompts "
        "locked to the male host and female guest studio reference traits."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="GEMINI_API_KEY",
            required=True,
            paid_api=False,
            description="Gemini API key for structured storyboard planning.",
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

        for asset_name in ("studio.jpg", "male_host.jpg", "female_guest.jpg"):
            if not (config.assets_dir / asset_name).is_file():
                raise PermanentStageError(
                    f"Missing locked reference asset: assets/characters/{asset_name}"
                )

        script_outputs = state.get_stage_outputs("02_script_generation")
        script_rel = script_outputs.get("script_file")
        if not script_rel:
            raise PermanentStageError("Stage 02 script output missing from checkpoint state.")

        script_path = config.root_dir / str(script_rel)
        if not script_path.is_file():
            raise PermanentStageError(f"Script file not found: {script_path}")

        script_data = json.loads(script_path.read_text(encoding="utf-8"))
        lf_turns: list[dict[str, Any]] = script_data["long_form"]["dialogue"]
        shorts_list: list[dict[str, Any]] = script_data["shorts"]

        condensed_turns = [
            {
                "turn_index": t["turn_index"],
                "speaker": t["speaker"],
                "beat_type": t.get("beat_type", "deep_dive"),
                "estimated_seconds": t["estimated_seconds"],
                "summary": t["text"][:220],
            }
            for t in lf_turns
        ]
        condensed_shorts = [
            {
                "short_index": sh["short_index"],
                "title": sh["title"],
                "turns": [
                    {
                        "turn_index": st["turn_index"],
                        "speaker": st["speaker"],
                        "estimated_seconds": st["estimated_seconds"],
                        "summary": st["text"][:180],
                    }
                    for st in sh["dialogue"]
                ],
            }
            for sh in shorts_list
        ]

        system_instruction = (
            "You are the visual director for a two-person Dark Psychology & Self-Improvement video podcast.\n"
            "Strictly maintain visual consistency with our reference assets:\n"
            f"- male_host: {_MALE_LOCK}\n"
            f"- female_guest: {_FEMALE_LOCK}\n"
            f"- studio: {_STUDIO_LOCK}\n\n"
            "Rules:\n"
            "1. camera_shot MUST be one of: two_shot_wide, male_host_closeup, female_guest_closeup, "
            "male_host_medium, female_guest_medium.\n"
            "2. Match camera_shot to the active speaker on dialogue turns, using two_shot_wide for "
            "cold opens, transitions, and closing wrap-ups.\n"
            "3. motion_preset MUST be one of: slow_push_in, slow_pull_out, gentle_pan_left, "
            "gentle_pan_right, subtle_hold.\n"
            "4. caption_highlight must be 2 to 5 high-impact words from that turn.\n"
            "5. concept_callout must be a concise 2 to 4 word psychological concept label.\n"
            "6. Produce exactly one scene entry for every turn_index in long_form and every turn_index in each Short."
        )

        prompt = (
            f"Create the complete storyboard for episode {ctx.episode_id} ('{script_data['topic_title']}').\n\n"
            f"Long-form turns ({len(condensed_turns)} turns):\n"
            f"{json.dumps(condensed_turns)}\n\n"
            f"Shorts ({len(condensed_shorts)} Shorts):\n"
            f"{json.dumps(condensed_shorts)}"
        )

        logger.log("INFO", self.stage_id, "Generating character-locked storyboard via Gemini.")
        raw_board = generate_structured_json(
            prompt=prompt,
            response_schema=_STORYBOARD_SCHEMA,
            system_instruction=system_instruction,
            timeout_seconds=150,
        )

        raw_lf_map: dict[int, dict[str, Any]] = {
            int(item["turn_index"]): item
            for item in (raw_board.get("long_form_scenes") or [])
            if isinstance(item, dict) and "turn_index" in item
        }

        lf_scenes: list[dict[str, Any]] = []
        cursor_sec = 0
        for turn in lf_turns:
            idx = int(turn["turn_index"])
            speaker = str(turn["speaker"])
            dur = int(turn["estimated_seconds"])
            ai_scene = raw_lf_map.get(idx, {})
            shot = _normalize_shot(str(ai_scene.get("camera_shot", "")), speaker, idx)
            motion = _normalize_motion(str(ai_scene.get("motion_preset", "")), idx)
            ref_asset = _resolve_reference_asset(shot, speaker)
            caption = str(ai_scene.get("caption_highlight", "")).strip() or " ".join(
                str(turn["text"]).split()[:4]
            )
            callout = str(ai_scene.get("concept_callout", "")).strip() or str(
                turn.get("beat_type", "Insight")
            ).replace("_", " ").title()
            gesture = (
                str(ai_scene.get("expression_and_gesture", "")).strip()
                or "Engaged studio conversation leaning toward microphone"
            )
            visual_prompt = _ensure_locked_prompt(
                str(ai_scene.get("visual_prompt", "")), shot, speaker
            )

            lf_scenes.append(
                {
                    "scene_index": idx,
                    "turn_index": idx,
                    "speaker": speaker,
                    "beat_type": turn.get("beat_type", "deep_dive"),
                    "start_sec": cursor_sec,
                    "end_sec": cursor_sec + dur,
                    "duration_sec": dur,
                    "camera_shot": shot,
                    "motion_preset": motion,
                    "reference_asset": ref_asset,
                    "expression_and_gesture": gesture,
                    "caption_highlight": caption,
                    "concept_callout": callout,
                    "visual_prompt": visual_prompt,
                    "text": turn["text"],
                }
            )
            cursor_sec += dur

        raw_shorts_map: dict[int, dict[str, Any]] = {
            int(item["short_index"]): item
            for item in (raw_board.get("shorts_storyboards") or [])
            if isinstance(item, dict) and "short_index" in item
        }

        shorts_boards: list[dict[str, Any]] = []
        for short_item in shorts_list:
            s_idx = int(short_item["short_index"])
            ai_short = raw_shorts_map.get(s_idx, {})
            ai_scenes_map: dict[int, dict[str, Any]] = {
                int(sc["turn_index"]): sc
                for sc in (ai_short.get("scenes") or [])
                if isinstance(sc, dict) and "turn_index" in sc
            }

            short_scenes: list[dict[str, Any]] = []
            s_cursor = 0
            for st in short_item["dialogue"]:
                t_idx = int(st["turn_index"])
                speaker = str(st["speaker"])
                dur = int(st["estimated_seconds"])
                ai_sc = ai_scenes_map.get(t_idx, {})
                shot = _normalize_shot(
                    str(ai_sc.get("camera_shot", "")),
                    speaker,
                    t_idx + 1,  # Keep Shorts tight on active speaker
                )
                if shot == "two_shot_wide":
                    shot = (
                        "male_host_closeup"
                        if speaker == "male_host"
                        else "female_guest_closeup"
                    )
                motion = _normalize_motion(str(ai_sc.get("motion_preset", "")), t_idx)
                ref_asset = _resolve_reference_asset(shot, speaker)
                caption = str(ai_sc.get("caption_highlight", "")).strip() or " ".join(
                    str(st["text"]).split()[:4]
                )
                visual_prompt = _ensure_locked_prompt(
                    str(ai_sc.get("visual_prompt", "")), shot, speaker
                )
                short_scenes.append(
                    {
                        "scene_index": t_idx,
                        "turn_index": t_idx,
                        "speaker": speaker,
                        "start_sec": s_cursor,
                        "end_sec": s_cursor + dur,
                        "duration_sec": dur,
                        "camera_shot": shot,
                        "motion_preset": motion,
                        "reference_asset": ref_asset,
                        "caption_highlight": caption,
                        "visual_prompt": visual_prompt,
                        "text": st["text"],
                    }
                )
                s_cursor += dur

            shorts_boards.append(
                {
                    "short_index": s_idx,
                    "title": short_item["title"],
                    "aspect_ratio": "9:16",
                    "resolution": "1080x1920",
                    "vertical_layout": str(
                        ai_short.get("vertical_layout", "active_speaker_center_crop")
                    ),
                    "total_duration_seconds": s_cursor,
                    "scenes": short_scenes,
                }
            )

        storyboard_bundle: dict[str, Any] = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": script_data["topic_title"],
            "character_locks": {
                "male_host": _MALE_LOCK,
                "female_guest": _FEMALE_LOCK,
                "studio": _STUDIO_LOCK,
            },
            "reference_assets": {
                "studio": "assets/characters/studio.jpg",
                "male_host": "assets/characters/male_host.jpg",
                "female_guest": "assets/characters/female_guest.jpg",
            },
            "long_form": {
                "aspect_ratio": "16:9",
                "resolution": "1920x1080",
                "total_duration_seconds": cursor_sec,
                "scene_count": len(lf_scenes),
                "scenes": lf_scenes,
            },
            "shorts": shorts_boards,
        }

        run_dir = Path(ctx.run_dir)
        json_path = run_dir / "03_storyboard.json"
        md_path = run_dir / "03_storyboard_readable.md"
        json_path.write_text(json.dumps(storyboard_bundle, indent=2) + "\n", encoding="utf-8")
        md_path.write_text(_render_storyboard_markdown(storyboard_bundle), encoding="utf-8")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": script_data["topic_title"],
                "topic_hash": script_data["topic_hash"],
                "storyboard_scenes": len(lf_scenes),
                "status": "storyboard_created",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Created {len(lf_scenes)} long-form scenes and {len(shorts_boards)} Shorts storyboards.",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "storyboard_file": str(json_path.relative_to(config.root_dir)),
                "readable_storyboard_file": str(md_path.relative_to(config.root_dir)),
                "long_form_scene_count": len(lf_scenes),
                "shorts_storyboard_count": len(shorts_boards),
            },
        )
