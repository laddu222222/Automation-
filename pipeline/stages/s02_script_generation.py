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

WORDS_PER_MINUTE = 150
MIN_LONGFORM_WORDS = 1150

_SCRIPT_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "long_form": {
            "type": "OBJECT",
            "properties": {
                "seo": {
                    "type": "OBJECT",
                    "properties": {
                        "title": {"type": "STRING"},
                        "description": {"type": "STRING"},
                        "tags": {
                            "type": "ARRAY",
                            "items": {"type": "STRING"},
                        },
                        "thumbnail_concept": {
                            "type": "OBJECT",
                            "properties": {
                                "headline_text": {"type": "STRING"},
                                "subtext": {"type": "STRING"},
                                "visual_direction": {"type": "STRING"},
                                "color_palette": {"type": "STRING"},
                            },
                            "required": [
                                "headline_text",
                                "subtext",
                                "visual_direction",
                                "color_palette",
                            ],
                        },
                    },
                    "required": ["title", "description", "tags", "thumbnail_concept"],
                },
                "dialogue": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "turn_index": {"type": "INTEGER"},
                            "speaker": {"type": "STRING"},
                            "beat_type": {"type": "STRING"},
                            "delivery_note": {"type": "STRING"},
                            "text": {"type": "STRING"},
                        },
                        "required": [
                            "turn_index",
                            "speaker",
                            "beat_type",
                            "delivery_note",
                            "text",
                        ],
                    },
                },
            },
            "required": ["seo", "dialogue"],
        },
        "shorts": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "short_index": {"type": "INTEGER"},
                    "title": {"type": "STRING"},
                    "description": {"type": "STRING"},
                    "tags": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "hook_text": {"type": "STRING"},
                    "dialogue": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "turn_index": {"type": "INTEGER"},
                                "speaker": {"type": "STRING"},
                                "delivery_note": {"type": "STRING"},
                                "text": {"type": "STRING"},
                            },
                            "required": [
                                "turn_index",
                                "speaker",
                                "delivery_note",
                                "text",
                            ],
                        },
                    },
                },
                "required": [
                    "short_index",
                    "title",
                    "description",
                    "tags",
                    "hook_text",
                    "dialogue",
                ],
            },
        },
    },
    "required": ["long_form", "shorts"],
}


def _normalize_speaker(raw_speaker: str) -> str:
    lowered = raw_speaker.strip().lower()
    if "female" in lowered or "guest" in lowered or "elena" in lowered:
        return "female_guest"
    return "male_host"


def _count_words(turns: list[dict[str, Any]]) -> int:
    return sum(len(str(turn.get("text", "")).split()) for turn in turns)


def _annotate_durations(turns: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
    annotated: list[dict[str, Any]] = []
    total_words = 0
    total_seconds = 0
    for idx, turn in enumerate(turns, start=1):
        text = " ".join(str(turn.get("text", "")).split())
        if not text:
            continue
        words = len(text.split())
        seconds = max(3, round((words / WORDS_PER_MINUTE) * 60))
        total_words += words
        total_seconds += seconds
        annotated.append(
            {
                "turn_index": idx,
                "speaker": _normalize_speaker(str(turn.get("speaker", "male_host"))),
                "beat_type": str(turn.get("beat_type", "deep_dive")).strip() or "deep_dive",
                "delivery_note": str(turn.get("delivery_note", "conversational")).strip(),
                "text": text,
                "word_count": words,
                "estimated_seconds": seconds,
            }
        )
    return annotated, total_words, total_seconds


def _render_readable_markdown(script_data: dict[str, Any]) -> str:
    lf = script_data["long_form"]
    seo = lf["seo"]
    lines = [
        f"# {seo['title']}",
        "",
        f"- **Episode ID:** {script_data['episode_id']}",
        f"- **Topic:** {script_data['topic_title']}",
        f"- **Word Count:** {lf['word_count']} words",
        f"- **Estimated Duration:** {lf['estimated_duration_minutes']:.1f} minutes ({lf['estimated_duration_seconds']}s)",
        f"- **Thumbnail Headline:** {seo['thumbnail_concept']['headline_text']}",
        "",
        "## Long-Form Podcast Script",
        "",
    ]
    for turn in lf["dialogue"]:
        speaker_label = "Male Host (Liam)" if turn["speaker"] == "male_host" else "Female Guest (Elena)"
        lines.append(f"**[{turn['turn_index']:02d} · {speaker_label} · {turn['beat_type']}]**")
        lines.append(turn["text"])
        lines.append("")

    for short in script_data["shorts"]:
        lines.extend(
            [
                f"## YouTube Short #{short['short_index']}: {short['title']}",
                f"- **Estimated Duration:** {short['estimated_duration_seconds']}s ({short['word_count']} words)",
                f"- **Hook:** {short['hook_text']}",
                "",
            ]
        )
        for turn in short["dialogue"]:
            speaker_label = "Male Host (Liam)" if turn["speaker"] == "male_host" else "Female Guest (Elena)"
            lines.append(f"**[{speaker_label}]** {turn['text']}")
        lines.append("")

    return "\n".join(lines)


class ScriptGenerationStage(PipelineStage):
    stage_id = "02_script_generation"
    order = 2
    name = "Script Generation"
    milestone = "M04"
    description = (
        "Generates an 8–10 minute male/female podcast script, two 45–60s Shorts "
        "scripts, and SEO titles, descriptions, and tags."
    )
    implemented = True
    credential_requirements = (
        CredentialRequirement(
            env_var="GEMINI_API_KEY",
            required=True,
            paid_api=False,
            description="Gemini API key for dialogue scripting and YouTube SEO metadata.",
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

        topic_outputs = state.get_stage_outputs("01_topic_selection")
        topic_rel = topic_outputs.get("topic_file")
        if not topic_rel:
            raise PermanentStageError("Stage 01 topic output missing from checkpoint state.")

        topic_path = config.root_dir / str(topic_rel)
        if not topic_path.is_file():
            raise PermanentStageError(f"Topic file not found: {topic_path}")
        topic = json.loads(topic_path.read_text(encoding="utf-8"))

        system_instruction = (
            "You write crisp, natural, high-retention spoken dialogue for a two-person "
            "English podcast on Dark Psychology and Self-Improvement.\n"
            "Speakers:\n"
            "- 'male_host': Liam, an insightful host who asks sharp everyday questions, "
            "challenges vague claims, and grounds ideas in real-world scenarios.\n"
            "- 'female_guest': Elena, an articulate behavioral psychology specialist who "
            "unpacks subtle psychological mechanisms and gives practical self-defense and "
            "self-mastery frameworks.\n"
            "CRITICAL SPOKEN RULES:\n"
            "- Write pure spoken English inside 'text' (NO stage directions like [laughs] or *pauses*).\n"
            "- Put tone/pacing cues only in 'delivery_note'.\n"
            "- Long-form dialogue MUST contain 24 to 30 substantial turns totaling 1,280 to 1,550 spoken words "
            "(8.5 to 10 minutes at 150 WPM).\n"
            "- Produce exactly 2 standalone YouTube Shorts scripts, each 4 to 6 crisp turns totaling "
            "105 to 135 words (~45 seconds each) with an immediate 3-second scroll-stopping hook."
        )

        base_prompt = (
            f"Create today's complete podcast production script package.\n\n"
            f"Topic Title: {topic['title']}\n"
            f"Hook Angle: {topic['hook_angle']}\n"
            f"Core Thesis: {topic['core_thesis']}\n"
            f"Psychological Concepts: {', '.join(topic.get('psychological_concepts', []))}\n"
            f"Self-Improvement Takeaways: {', '.join(topic.get('self_improvement_takeaways', []))}\n"
            f"Primary SEO Keyword: {topic.get('seo_primary_keyword', '')}\n"
            f"Short #1 Angle: {topic['shorts_angles'][0]}\n"
            f"Short #2 Angle: {topic['shorts_angles'][1]}\n\n"
            "Structure the long_form dialogue across these beats:\n"
            "1. cold_open (2 turns, ~90 words): vivid psychological scenario hook.\n"
            "2. intro (2 turns, ~110 words): introduce the episode question and stakes.\n"
            "3. deep_dive (10 turns, ~550 words): unpack 3 dark psychology mechanisms with real-life examples.\n"
            "4. case_study (6 turns, ~320 words): walk through workplace/relationship dynamics.\n"
            "5. practical_framework (6 turns, ~300 words): concrete self-improvement habits and boundaries.\n"
            "6. closing (2 turns, ~90 words): memorable takeaway and reflection prompt.\n\n"
            "Also generate high-CTR YouTube SEO metadata (title <= 90 chars, rich description with "
            "chapters and takeaways, 14 relevant tags, and thumbnail_concept tailored to two hosts in a dark acoustic studio)."
        )

        logger.log("INFO", self.stage_id, "Generating 8–10 min podcast + 2 Shorts scripts via Gemini.")
        generated = generate_structured_json(
            prompt=base_prompt,
            response_schema=_SCRIPT_RESPONSE_SCHEMA,
            system_instruction=system_instruction,
            timeout_seconds=150,
        )

        lf_raw = generated.get("long_form", {})
        lf_turns, lf_words, lf_seconds = _annotate_durations(lf_raw.get("dialogue") or [])

        # If first pass came in under target duration (< 1150 words), run one targeted expansion pass
        if lf_words < MIN_LONGFORM_WORDS:
            logger.log(
                "INFO",
                self.stage_id,
                f"Initial script had {lf_words} words (< {MIN_LONGFORM_WORDS}); expanding deep-dive turns to hit 8–10 min.",
            )
            expand_prompt = (
                f"The following script package for '{topic['title']}' currently has {lf_words} words in long_form.dialogue, "
                "which is shorter than our 8.5–10 minute target (1,300–1,500 spoken words).\n"
                "Expand the deep_dive, case_study, and practical_framework turns with richer real-world examples, "
                "sharper back-and-forth dialogue between male_host and female_guest, and concrete psychological steps "
                "so long_form.dialogue reaches 1,300–1,500 words while keeping both shorts crisp at ~115 words each.\n\n"
                f"Current JSON:\n{json.dumps(generated)}"
            )
            generated = generate_structured_json(
                prompt=expand_prompt,
                response_schema=_SCRIPT_RESPONSE_SCHEMA,
                system_instruction=system_instruction,
                timeout_seconds=150,
            )
            lf_raw = generated.get("long_form", {})
            lf_turns, lf_words, lf_seconds = _annotate_durations(lf_raw.get("dialogue") or [])

        if not lf_turns:
            raise PermanentStageError("Generated long-form dialogue is empty.")

        shorts_raw = generated.get("shorts") or []
        if len(shorts_raw) < 2:
            raise PermanentStageError(f"Expected 2 Shorts scripts, received {len(shorts_raw)}.")

        processed_shorts: list[dict[str, Any]] = []
        for idx, short_item in enumerate(shorts_raw[:2], start=1):
            s_turns, s_words, s_seconds = _annotate_durations(short_item.get("dialogue") or [])
            processed_shorts.append(
                {
                    "short_index": idx,
                    "title": str(short_item.get("title", f"{topic['title']} #Shorts")).strip(),
                    "description": str(short_item.get("description", "")).strip(),
                    "tags": [str(t).strip() for t in (short_item.get("tags") or []) if str(t).strip()][:15],
                    "hook_text": str(short_item.get("hook_text", "")).strip(),
                    "word_count": s_words,
                    "estimated_duration_seconds": s_seconds,
                    "dialogue": s_turns,
                }
            )

        seo_raw = lf_raw.get("seo") or {}
        thumb_raw = seo_raw.get("thumbnail_concept") or {}
        script_bundle: dict[str, Any] = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_hash": topic["topic_hash"],
            "topic_title": topic["title"],
            "long_form": {
                "word_count": lf_words,
                "estimated_duration_seconds": lf_seconds,
                "estimated_duration_minutes": round(lf_seconds / 60.0, 2),
                "seo": {
                    "title": str(seo_raw.get("title", topic["title"])).strip(),
                    "description": str(seo_raw.get("description", "")).strip(),
                    "tags": [str(t).strip() for t in (seo_raw.get("tags") or []) if str(t).strip()][:20],
                    "thumbnail_concept": {
                        "headline_text": str(thumb_raw.get("headline_text", "")).strip(),
                        "subtext": str(thumb_raw.get("subtext", "")).strip(),
                        "visual_direction": str(thumb_raw.get("visual_direction", "")).strip(),
                        "color_palette": str(thumb_raw.get("color_palette", "")).strip(),
                    },
                },
                "dialogue": lf_turns,
            },
            "shorts": processed_shorts,
        }

        run_dir = Path(ctx.run_dir)
        json_path = run_dir / "02_script.json"
        md_path = run_dir / "02_script_readable.md"
        json_path.write_text(json.dumps(script_bundle, indent=2) + "\n", encoding="utf-8")
        md_path.write_text(_render_readable_markdown(script_bundle), encoding="utf-8")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": topic["title"],
                "youtube_title": script_bundle["long_form"]["seo"]["title"],
                "topic_hash": topic["topic_hash"],
                "word_count": lf_words,
                "estimated_duration_seconds": lf_seconds,
                "shorts_count": len(processed_shorts),
                "status": "script_generated",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Generated {lf_words} words (~{lf_seconds // 60}m {lf_seconds % 60}s) + {len(processed_shorts)} Shorts.",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "script_file": str(json_path.relative_to(config.root_dir)),
                "readable_script_file": str(md_path.relative_to(config.root_dir)),
                "word_count": lf_words,
                "estimated_duration_seconds": lf_seconds,
                "shorts_count": len(processed_shorts),
            },
        )
