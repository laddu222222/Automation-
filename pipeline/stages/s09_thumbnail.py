from __future__ import annotations

import json
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL import Image, ImageDraw, ImageFont

from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage

_THUMB_WIDTH = 1280
_THUMB_HEIGHT = 720
_CANVAS_BG = (15, 23, 42)        # #0F172A
_AMBER_HEX = (245, 158, 11)      # #F59E0B
_WHITE_HEX = (255, 255, 255)     # #FFFFFF
_RED_ACCENT = (239, 68, 68)      # #EF4444
_OUTLINE_DARK = (10, 10, 12)     # #0A0A0C


def _resolve_bold_font() -> str:
    candidates = (
        "/usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    )
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return ""


def _load_font(size: int) -> "ImageFont.FreeTypeFont | ImageFont.ImageFont":
    from PIL import ImageFont

    font_path = _resolve_bold_font()
    if font_path:
        try:
            return ImageFont.truetype(font_path, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _wrap_headline(text: str, max_words_per_line: int = 3) -> tuple[str, str]:
    words = " ".join(text.upper().split()).split()
    if not words:
        return "DARK PSYCHOLOGY", "SECRET TRUTH"
    mid = min(len(words), max_words_per_line)
    line1 = " ".join(words[:mid])
    line2 = " ".join(words[mid : mid + 4])
    return line1, line2


def _run_ffmpeg_logged(cmd: list[str], logger: PipelineLogger | None = None) -> None:
    """Run any FFmpeg command while printing full command and stderr on failure."""
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (
            f"[09_thumbnail] FFmpeg failed (returncode={proc.returncode})\n"
            f"Command: {shlex.join(cmd)}\n"
            f"Stderr:\n{proc.stderr.strip()}"
        )
        print(detail, file=sys.stderr, flush=True)
        if logger is not None:
            logger.log("WARNING", "09_thumbnail", detail)
        raise RuntimeError(detail)


def _find_studio_plate(
    ctx: EpisodeRunContext,
    config: PipelineConfig,
    state: CheckpointStateStore,
) -> Path | None:
    run_dir = Path(ctx.run_dir)
    img_rel = state.get_stage_outputs("04_image_generation").get("image_manifest_file")
    if img_rel:
        img_manifest_path = config.root_dir / str(img_rel)
        if img_manifest_path.is_file():
            try:
                img_manifest = json.loads(img_manifest_path.read_text(encoding="utf-8"))
                plates = img_manifest.get("plates_16x9") or {}
                if isinstance(plates, dict):
                    two_shot = plates.get("two_shot_wide")
                    if isinstance(two_shot, dict) and two_shot.get("frame_file"):
                        p = config.root_dir / str(two_shot["frame_file"])
                        if p.is_file():
                            return p
                lf_scenes = img_manifest.get("long_form_scenes") or []
                for item in lf_scenes:
                    if isinstance(item, dict) and item.get("frame_file"):
                        p = config.root_dir / str(item["frame_file"])
                        if p.is_file():
                            return p
            except Exception:
                pass

    frames_16x9 = run_dir / "frames" / "16x9"
    if frames_16x9.is_dir():
        for name in ("two_shot_wide.jpg", "two_shot_wide.png"):
            candidate = frames_16x9 / name
            if candidate.is_file():
                return candidate
        for candidate in sorted(frames_16x9.glob("*.jpg")):
            if candidate.is_file():
                return candidate

    studio_img = config.assets_dir / "studio.jpg"
    if studio_img.is_file():
        return studio_img
    return None


def _draw_outlined_centered_text(
    draw: "ImageDraw.ImageDraw",
    center_x: int,
    y: int,
    text: str,
    font: "ImageFont.FreeTypeFont | ImageFont.ImageFont",
    fill: tuple[int, int, int],
    stroke_width: int = 6,
) -> None:
    draw.text(
        (center_x + 3, y + 3),
        text,
        font=font,
        fill=_OUTLINE_DARK,
        anchor="ma",
        stroke_width=stroke_width,
        stroke_fill=_OUTLINE_DARK,
    )
    draw.text(
        (center_x, y),
        text,
        font=font,
        fill=fill,
        anchor="ma",
        stroke_width=stroke_width,
        stroke_fill=_OUTLINE_DARK,
    )


def _save_jpeg_under_limit(img: "Image.Image", out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for quality in (92, 85, 78, 70):
        img.convert("RGB").save(out_path, format="JPEG", quality=quality, optimize=True)
        size_bytes = out_path.stat().st_size
        if size_bytes < 2 * 1024 * 1024:
            return size_bytes
    return out_path.stat().st_size


def _render_thumbnail_pillow(
    plate_path: Path | None,
    thumb_path: Path,
    headline_raw: str,
    subtext_raw: str,
) -> tuple[int, int, int, str]:
    from PIL import Image, ImageDraw, ImageEnhance, ImageOps

    if plate_path is not None and plate_path.is_file():
        with Image.open(plate_path) as raw_img:
            base = ImageOps.fit(
                raw_img.convert("RGB"),
                (_THUMB_WIDTH, _THUMB_HEIGHT),
                method=Image.Resampling.LANCZOS,
            )
        base = ImageEnhance.Contrast(base).enhance(1.18)
        base = ImageEnhance.Color(base).enhance(1.15)
        base = ImageEnhance.Brightness(base).enhance(0.92)
        source_used = str(plate_path)
    else:
        base = Image.new("RGB", (_THUMB_WIDTH, _THUMB_HEIGHT), _CANVAS_BG)
        source_used = "#0F172A_canvas"

    overlay = Image.new("RGBA", (_THUMB_WIDTH, _THUMB_HEIGHT), (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay)

    ov_draw.rectangle([(0, 0), (_THUMB_WIDTH, 240)], fill=(10, 12, 18, 185))
    ov_draw.rectangle([(0, _THUMB_HEIGHT - 96), (_THUMB_WIDTH, _THUMB_HEIGHT)], fill=(10, 12, 18, 205))
    ov_draw.rectangle([(0, 0), (_THUMB_WIDTH - 1, 6)], fill=(245, 158, 11, 220))
    ov_draw.rectangle([(0, _THUMB_HEIGHT - 6), (_THUMB_WIDTH - 1, _THUMB_HEIGHT - 1)], fill=(239, 68, 68, 220))

    composed = Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(composed)

    line1, line2 = _wrap_headline(headline_raw, max_words_per_line=3)
    font_l1 = _load_font(84)
    font_l2 = _load_font(70)
    font_sub = _load_font(36)

    if draw.textlength(line1, font=font_l1) > _THUMB_WIDTH - 120:
        font_l1 = _load_font(66)
    if line2 and draw.textlength(line2, font=font_l2) > _THUMB_WIDTH - 120:
        font_l2 = _load_font(56)

    _draw_outlined_centered_text(
        draw,
        _THUMB_WIDTH // 2,
        28,
        line1,
        font_l1,
        _AMBER_HEX,
        stroke_width=6,
    )
    if line2:
        _draw_outlined_centered_text(
            draw,
            _THUMB_WIDTH // 2,
            126,
            line2,
            font_l2,
            _WHITE_HEX,
            stroke_width=6,
        )
    if subtext_raw:
        sub_clipped = subtext_raw[:48].strip()
        _draw_outlined_centered_text(
            draw,
            _THUMB_WIDTH // 2,
            _THUMB_HEIGHT - 68,
            sub_clipped,
            font_sub,
            _RED_ACCENT,
            stroke_width=4,
        )

    size_bytes = _save_jpeg_under_limit(composed, thumb_path)
    return _THUMB_WIDTH, _THUMB_HEIGHT, size_bytes, source_used


def _render_safe_fallback_thumbnail(
    plate_path: Path | None,
    thumb_path: Path,
    headline_raw: str,
    logger: PipelineLogger | None = None,
) -> tuple[int, int, int]:
    """Guaranteed fallback so Stage 09 never crashes after Stage 08 succeeds."""
    try:
        from PIL import Image, ImageDraw

        canvas = Image.new("RGB", (_THUMB_WIDTH, _THUMB_HEIGHT), _CANVAS_BG)
        draw = ImageDraw.Draw(canvas)
        font = _load_font(68)
        wrapped = textwrap.wrap(headline_raw.upper() or "DARK PSYCHOLOGY", width=22)[:3]
        line_h = 84
        start_y = (_THUMB_HEIGHT - len(wrapped) * line_h) // 2
        for idx, line in enumerate(wrapped):
            _draw_outlined_centered_text(
                draw,
                _THUMB_WIDTH // 2,
                start_y + idx * line_h,
                line,
                font,
                _AMBER_HEX if idx == 0 else _WHITE_HEX,
                stroke_width=5,
            )
        size_bytes = _save_jpeg_under_limit(canvas, thumb_path)
        return _THUMB_WIDTH, _THUMB_HEIGHT, size_bytes
    except Exception:
        thumb_path.parent.mkdir(parents=True, exist_ok=True)
        if plate_path is not None and plate_path.is_file():
            try:
                _run_ffmpeg_logged(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(plate_path),
                        "-vf",
                        "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720",
                        "-frames:v",
                        "1",
                        "-q:v",
                        "2",
                        str(thumb_path),
                    ],
                    logger=logger,
                )
                return _THUMB_WIDTH, _THUMB_HEIGHT, thumb_path.stat().st_size
            except Exception:
                pass
        _run_ffmpeg_logged(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=#0F172A:s=1280x720:d=1",
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(thumb_path),
            ],
            logger=logger,
        )
        return _THUMB_WIDTH, _THUMB_HEIGHT, thumb_path.stat().st_size


class ThumbnailStage(PipelineStage):
    stage_id = "09_thumbnail"
    order = 9
    name = "High-CTR Viral Thumbnail Generation"
    milestone = "M08"
    description = (
        "Builds a 1280x720 high-contrast viral YouTube thumbnail with dark moody aesthetic, "
        "glowing amber/red rim lighting, and bold 3-to-4 word Montserrat/DejaVu Bold typography via Pillow."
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

        script_rel = state.get_stage_outputs("02_script_generation").get("script_file")
        if not script_rel:
            raise PermanentStageError("Stage 02 script output missing from checkpoint state.")

        script_data = json.loads((config.root_dir / str(script_rel)).read_text(encoding="utf-8"))
        concept: dict[str, Any] = script_data.get("long_form", {}).get("seo", {}).get("thumbnail_concept") or {}

        headline_raw = str(concept.get("headline_text") or script_data.get("topic_title") or "DARK PSYCHOLOGY TRUTH").strip()
        subtext_raw = str(concept.get("subtext") or "THE HIDDEN MANIPULATION").strip().upper()

        run_dir = Path(ctx.run_dir)
        out_dir = run_dir / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        thumb_path = out_dir / "thumbnail.jpg"

        plate_path = _find_studio_plate(ctx, config, state)
        fallback_used = False
        source_asset = "assets/characters/studio.jpg"

        try:
            width, height, size_bytes, resolved_source = _render_thumbnail_pillow(
                plate_path=plate_path,
                thumb_path=thumb_path,
                headline_raw=headline_raw,
                subtext_raw=subtext_raw,
            )
            if plate_path is not None and plate_path.is_file():
                try:
                    source_asset = str(plate_path.relative_to(config.root_dir))
                except ValueError:
                    source_asset = resolved_source
            else:
                source_asset = resolved_source
        except Exception as exc:
            fallback_used = True
            err_msg = f"[09_thumbnail] Primary Pillow thumbnail render failed ({exc}); using safe fallback."
            print(err_msg, file=sys.stderr, flush=True)
            logger.log("WARNING", self.stage_id, err_msg)
            width, height, size_bytes = _render_safe_fallback_thumbnail(
                plate_path=plate_path,
                thumb_path=thumb_path,
                headline_raw=headline_raw,
                logger=logger,
            )
            source_asset = "#0F172A_safe_fallback"

        manifest = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": script_data["topic_title"],
            "thumbnail_file": str(thumb_path.relative_to(config.root_dir)),
            "resolution": f"{width}x{height}",
            "size_bytes": size_bytes,
            "headline_text": headline_raw,
            "subtext": subtext_raw,
            "source_asset": source_asset,
            "renderer": "pillow_pil" if not fallback_used else "safe_fallback",
            "fallback_used": fallback_used,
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
                "status": "high_ctr_thumbnail_generated",
            }
        )

        logger.log(
            "INFO",
            self.stage_id,
            f"Generated {width}x{height} high-CTR thumbnail ({size_bytes} bytes, fallback={fallback_used}) with headline '{headline_raw}'.",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "thumbnail_manifest_file": str(manifest_path.relative_to(config.root_dir)),
                "thumbnail_file": manifest["thumbnail_file"],
                "resolution": f"{width}x{height}",
                "size_bytes": size_bytes,
                "renderer": manifest["renderer"],
            },
        )
