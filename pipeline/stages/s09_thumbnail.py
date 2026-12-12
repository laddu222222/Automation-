from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


def _resolve_bold_font() -> str:
    candidates = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    )
    for c in candidates:
        if Path(c).is_file():
            return c
    return ""


def _wrap_headline(text: str, max_chars_per_line: int = 16) -> tuple[str, str]:
    words = " ".join(text.upper().split()).split()
    if not words:
        return "DARK PSYCHOLOGY", ""
    line1: list[str] = []
    line2: list[str] = []
    for w in words:
        candidate = " ".join(line1 + [w])
        if len(candidate) <= max_chars_per_line or not line1:
            line1.append(w)
        else:
            line2.append(w)
    return " ".join(line1), " ".join(line2[:4])


def _escape_drawtext(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace(":", "\\:")
        .replace("%", "\\%")
    )


class ThumbnailStage(PipelineStage):
    stage_id = "09_thumbnail"
    order = 9
    name = "Thumbnail Generation"
    milestone = "M08"
    description = (
        "Builds a 1280x720 high-contrast YouTube thumbnail from the locked studio "
        "reference with bold Dark Psychology typography under the 2 MB YouTube limit."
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
            raise PermanentStageError("ffmpeg and ffprobe are required for thumbnail generation.")

        studio_img = config.assets_dir / "studio.jpg"
        if not studio_img.is_file():
            raise PermanentStageError(f"Locked studio reference missing: {studio_img}")

        script_rel = state.get_stage_outputs("02_script_generation").get("script_file")
        if not script_rel:
            raise PermanentStageError("Stage 02 script output missing from checkpoint state.")

        script_data = json.loads((config.root_dir / str(script_rel)).read_text(encoding="utf-8"))
        concept = script_data["long_form"]["seo"]["thumbnail_concept"]

        headline_raw = str(concept.get("headline_text", "DARK PSYCHOLOGY")).strip()
        subtext_raw = str(concept.get("subtext", "THE HIDDEN TRUTH")).strip().upper()
        line1, line2 = _wrap_headline(headline_raw)

        run_dir = Path(ctx.run_dir)
        out_dir = run_dir / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        thumb_path = out_dir / "thumbnail.jpg"

        font_path = _resolve_bold_font()
        font_opt = f"fontfile='{font_path}':" if font_path else "font='DejaVu Sans':"

        filters = [
            "scale=1280:720:force_original_aspect_ratio=increase:flags=lanczos",
            "crop=1280:720",
            "eq=contrast=1.08:saturation=1.08",
            "drawbox=x=0:y=0:w=iw:h=210:color=black@0.68:t=fill",
            "drawbox=x=0:y=ih-88:w=iw:h=88:color=black@0.76:t=fill",
            f"drawtext={font_opt}text='{_escape_drawtext(line1)}':fontcolor=#F59E0B:fontsize=82:borderw=5:bordercolor=black:x=(w-text_w)/2:y=28",
        ]
        if line2:
            filters.append(
                f"drawtext={font_opt}text='{_escape_drawtext(line2)}':fontcolor=white:fontsize=68:borderw=5:bordercolor=black:x=(w-text_w)/2:y=118"
            )
        if subtext_raw:
            filters.append(
                f"drawtext={font_opt}text='{_escape_drawtext(subtext_raw[:44])}':fontcolor=white:fontsize=34:borderw=3:bordercolor=black:x=(w-text_w)/2:y=h-62"
            )

        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(studio_img),
                "-vf",
                ",".join(filters),
                "-q:v",
                "2",
                str(thumb_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise PermanentStageError(
                f"ffmpeg thumbnail render failed: {proc.stderr[-300:]}"
            )

        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=width,height",
                "-of",
                "json",
                str(thumb_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        dims = json.loads(probe.stdout)["streams"][0]
        width = int(dims["width"])
        height = int(dims["height"])
        size_bytes = thumb_path.stat().st_size
        if width != 1280 or height != 720 or size_bytes >= 2 * 1024 * 1024:
            raise PermanentStageError(
                f"Thumbnail failed YouTube constraints: {width}x{height}, {size_bytes} bytes."
            )

        manifest = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": script_data["topic_title"],
            "thumbnail_file": str(thumb_path.relative_to(config.root_dir)),
            "resolution": f"{width}x{height}",
            "size_bytes": size_bytes,
            "headline_text": headline_raw,
            "subtext": subtext_raw,
            "source_asset": "assets/characters/studio.jpg",
        }
        manifest_path = run_dir / "09_thumbnail_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": script_data["topic_title"],
                "thumbnail_file": manifest["thumbnail_file"],
                "status": "thumbnail_generated",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Generated 1280x720 YouTube thumbnail ({size_bytes} bytes) with headline '{headline_raw}'.",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "thumbnail_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "thumbnail_file": manifest["thumbnail_file"],
                "resolution": "1280x720",
                "size_bytes": size_bytes,
            },
        )
