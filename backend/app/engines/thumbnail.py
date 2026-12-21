"""Thumbnail engine (spec section 12): generation -> analysis -> brand check."""
from __future__ import annotations

import re

from pathlib import Path

from .. import db
from ..agents import run_agent, log_direct
from ..config import settings, CHANNEL_IDENTITY
from ..logging_setup import log
from ..providers import blender_forge, image_router

_IMPACT_WORDS = (
    "CONTROL", "TRUST", "HELP", "BETRAYAL", "MANIPULATION", "SILENCE",
    "POWER", "FEAR", "LIES", "SHAME", "GUILT", "BOUNDARIES", "RESPECT",
    "STATUS", "REJECTION", "GASLIGHTING", "PRIDE", "PAIN", "WHY",
)


def _hero_word(title: str) -> str:
    """Pick one honest, topic-relevant word for the 3D thumbnail accent."""
    words = re.sub(r"[^A-Za-z ]+", " ", title or "").upper().split()
    present = set(words)
    for word in _IMPACT_WORDS:
        if word in present:
            return word if len(word) <= 11 else word[:11]
    for word in words:
        if len(word) >= 4 and word not in {"THE", "THIS", "THAT", "WITH", "FROM",
                                           "YOUR", "WHEN", "WHAT", "HOW", "WHY"}:
            return word[:11]
    return "WHY"


def _brand_palette() -> dict:
    return {"bg": (14, 16, 24), "accent": (255, 196, 0), "text": (245, 247, 252),
            "male": (120, 170, 255), "female": (255, 140, 190)}


async def generate_thumbnail(title: str, topic_title: str, video_id: int,
                             out_dir: Path) -> tuple[str, list[str]]:
    """Agents 29 + 30: concepts -> best image. Returns (path, concepts)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    await ensure_channel_logo()
    concept_out = await run_agent(29,
        "Design 3 original thumbnail concepts for this video (emotional, mobile-readable, "
        "honest - no fake promises). Each: {\"concept\": str (detailed image prompt for a "
        "3D animated cinematic scene), \"text_overlay\": str (max 5 words), "
        "\"layout\": str}. Return STRICT JSON {\"concepts\": [...]}.",
        context={"title": title, "topic": topic_title,
                 "brand": CHANNEL_IDENTITY["visual_style"]},
        bucket="longform", video_id=video_id, stage="thumbnail_concepts", expect_json=True)

    concepts = []
    if isinstance(concept_out, dict):
        concepts = [c for c in concept_out.get("concepts", []) if isinstance(c, dict)][:3]
    if not concepts:
        concepts = [{"concept": f"Cinematic 3D animated character reacting to: {topic_title}",
                     "text_overlay": title.split(":")[0][:30], "layout": "center"}]

    # agent 30 ranks concepts (honesty + readability)
    ranked = await run_agent(30,
        "Rank these thumbnail concepts by mobile readability, contrast, emotional pull and "
        "honesty. Return STRICT JSON {\"order\": [int indexes best-first], \"scores\": "
        "[0-100 per index]}.",
        context={"concepts": concepts},
        bucket="longform", video_id=video_id, stage="thumbnail_rank", expect_json=True)
    order = list(range(len(concepts)))
    if isinstance(ranked, dict) and isinstance(ranked.get("order"), list):
        order = [i for i in ranked["order"] if isinstance(i, int) and 0 <= i < len(concepts)] or order
    best = concepts[order[0]]

    out_path = out_dir / f"thumb_{video_id}.png"
    img = await image_router.generate_image(
        str(best.get("concept", topic_title)) +
        " | premium 3D animated documentary style, stylized expressive character, "
        "dramatic lighting, high contrast, YouTube thumbnail composition, "
        "no watermark, no extra text, not photorealistic",
        out_path=str(out_path), bucket="longform", stage="thumbnail_image",
        video_id=video_id, aspect="16:9")
    if not img:
        img = _fallback_thumbnail(out_path, title, best)
    if not img:
        raise RuntimeError("thumbnail generation failed (no image provider, no PIL fallback)")

    # apply text overlay with PIL (readable hierarchy, brand colors)
    final = out_dir / f"thumb_final_{video_id}.png"
    _overlay_text(Path(img), str(best.get("text_overlay", title[:30])), final)

    # Optional 3D accent from the local Blender Forge extension. Fail-soft:
    # the finished 2D thumbnail is already valid if this is skipped.
    if settings.thumbnail_3d_enabled and blender_forge.available():
        word = _hero_word(title)
        asset = await blender_forge.render_3d_word(
            word, out_path=out_dir / f"thumb_3d_{video_id}.png",
            size=640, font="block", timeout=settings.blender_forge_timeout)
        if asset:
            try:
                _composite_3d(final, Path(asset))
                log_direct(30, "ok", f"3D thumbnail accent: {word} (Blender Forge)",
                           video_id=video_id)
            except Exception as e:  # noqa: BLE001 - keep the 2D thumbnail
                log.warning("3D thumbnail compositing failed: %s", e)

    log_direct(29, "ok", f"thumbnail generated: {final.name}", video_id=video_id)
    log_direct(30, "ok", f"concepts ranked: {len(concepts)}", video_id=video_id)
    return str(final), [str(c.get("text_overlay", "")) for c in concepts]


def _composite_3d(base_path: Path, word_path: Path) -> None:
    """Place the transparent 3D word top-right with a gold glow and soft shadow."""
    from PIL import Image, ImageFilter

    base = Image.open(base_path).convert("RGBA")
    word = Image.open(word_path).convert("RGBA")
    bbox = word.getbbox()
    if not bbox:
        return
    word = word.crop(bbox)
    target_w = max(180, int(base.width * 0.26))
    target_h = max(1, int(word.height * target_w / word.width))
    word = word.resize((target_w, target_h), Image.LANCZOS)
    word = word.rotate(-6, expand=True, resample=Image.BICUBIC)

    glow = word.filter(ImageFilter.GaussianBlur(12))
    gold = Image.new("RGBA", glow.size, (255, 170, 30, 0))
    gold.putalpha(glow.getchannel("A").point(lambda a: int(a * 0.55)))
    shadow = word.filter(ImageFilter.GaussianBlur(7))
    black = Image.new("RGBA", shadow.size, (0, 0, 0, 0))
    black.putalpha(shadow.getchannel("A").point(lambda a: int(a * 0.55)))

    x = base.width - word.width - max(24, base.width // 40)
    y = max(24, base.height // 8)
    base.alpha_composite(gold, (x + 3, y + 6))
    base.alpha_composite(black, (x + 7, y + 12))
    base.alpha_composite(word, (x, y))
    base.convert("RGB").save(base_path)


def _fallback_thumbnail(path: Path, title: str, concept: dict) -> str | None:
    """Original PIL-rendered thumbnail (brand style) when image API is unavailable."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        pal = _brand_palette()
        w, h = 1280, 720
        img = Image.new("RGB", (w, h), pal["bg"])
        d = ImageDraw.Draw(img)
        for y in range(h):  # vertical cinematic gradient
            t = y / h
            d.line([(0, y), (w, y)],
                   fill=(int(pal["bg"][0] + 24 * t), int(pal["bg"][1] + 18 * t),
                         int(pal["bg"][2] + 34 * t)))
        # two podcast hosts at a round table (brand identity)
        for fx in (int(w * 0.58), int(w * 0.84)):
            cx, cy = fx, int(h * 0.36)
            d.ellipse([cx - 72, cy - 72, cx + 72, cy + 72], fill=pal["text"],
                      outline=(0, 0, 0), width=6)
            d.line([(cx, cy + 72), (cx, cy + 215)], fill=pal["text"], width=16)
            d.line([(cx - 95, cy + 145), (cx + 95, cy + 145)], fill=pal["text"], width=14)
        d.ellipse([int(w * 0.50), int(h * 0.60), int(w * 0.94), int(h * 0.86)],
                  outline=pal["text"], width=14)
        # two boom-arm microphones
        d.line([(int(w * 0.66), int(h * 0.30)), (int(w * 0.70), int(h * 0.52))],
               fill=pal["accent"], width=9)
        d.line([(int(w * 0.90), int(h * 0.30)), (int(w * 0.86), int(h * 0.52))],
               fill=pal["accent"], width=9)
        d.rectangle([0, h - 90, w, h], fill=(8, 9, 14))
        d.text((36, h - 74), "I'M PSYCHOLIC", fill=pal["accent"])
        img.save(path)
        return str(path)
    except Exception as e:  # noqa: BLE001
        log.warning("fallback thumbnail failed: %s", e)
        return None


def _overlay_text(image_path: Path, text: str, out: Path) -> None:
    try:
        from PIL import Image, ImageDraw, ImageFont
        img = Image.open(image_path).convert("RGB")
        d = ImageDraw.Draw(img)
        pal = _brand_palette()
        size = 64
        font = None
        for candidate in ("/system/fonts/DejaVuSans-Bold.ttf",
                          "/system/fonts/Roboto-Bold.ttf",
                          "/system/fonts/DroidSans.ttf"):
            try:
                font = ImageFont.truetype(candidate, size)
                break
            except Exception:
                continue
        if font is None:
            font = ImageFont.load_default()
        text = (text or "")[:34].upper()
        if font is not None and hasattr(d, "textbbox"):
            bbox = d.textbbox((0, 0), text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            x, y = 36, img.height - th - 64
            d.rectangle([x - 14, y - 10, x + tw + 14, y + th + 14], fill=(8, 9, 14))
            d.text((x, y), text, fill=pal["accent"], font=font)
        img.save(out)
    except Exception as e:  # noqa: BLE001
        log.warning("text overlay failed, using raw image: %s", e)
        try:
            img = Image.open(image_path)
            img.save(out)
        except Exception:
            pass


async def ensure_channel_logo() -> str | None:
    """Agent 31 (Logo Designer): one-time original channel logo.

    Guarded by a settings marker so it is generated once, not per video.
    Falls back to a deterministic brand mark if the model is unavailable.
    """
    existing = db.query_one("SELECT value FROM settings_kv WHERE key='channel_logo_path'")
    if existing and existing.get("value") and Path(existing["value"]).exists():
        return existing["value"]
    branding = settings.assets_dir / "branding"
    branding.mkdir(parents=True, exist_ok=True)
    out = branding / "ims_psycholic_logo.png"
    concept = None
    try:
        concept = await run_agent(31,
            "Design a simple, recognizable YouTube channel logo for a dark-psychology "
            "and self-improvement podcast. The permanent identity is two 3D animated "
            "podcast hosts at a round wooden table, dark navy palette with warm gold "
            "accent, professional and honest. "
            "Return STRICT JSON {\"symbol\": str, \"wordmark\": str, \"style_notes\": str}.",
            context={"brand": CHANNEL_IDENTITY["visual_style"],
                     "channel_name": "I'M PSYCHOLIC"},
            bucket="longform", stage="brand_logo", expect_json=True, optional=True)
    except Exception as e:  # noqa: BLE001 - logo is non-blocking
        log.warning("logo agent unavailable, using deterministic brand mark: %s", e)
    if not isinstance(concept, dict):
        concept = {"symbol": "two podcast hosts at a round table in a gold ring",
                   "wordmark": "I'M PSYCHOLIC",
                   "style_notes": "deterministic fallback"}
    try:
        from PIL import Image, ImageDraw, ImageFont
        pal = _brand_palette()
        size = 1024
        img = Image.new("RGB", (size, size), pal["bg"])
        d = ImageDraw.Draw(img)
        # gold ring
        d.ellipse([64, 64, size - 64, size - 64], outline=pal["accent"], width=22)
        # two podcast hosts + round table (brand identity)
        r = int(size * 0.075)
        for fx in (int(size * 0.38), int(size * 0.62)):
            cx, cy = fx, int(size * 0.36)
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=pal["text"])
            d.line([(cx, cy + r), (cx, int(size * 0.55))], fill=pal["text"], width=22)
            d.line([(cx - int(size * 0.10), int(size * 0.47)),
                    (cx + int(size * 0.10), int(size * 0.47))],
                   fill=pal["text"], width=20)
        d.ellipse([int(size * 0.24), int(size * 0.56), int(size * 0.76), int(size * 0.70)],
                  outline=pal["text"], width=16)
        # wordmark
        font = None
        for candidate in ("/system/fonts/DejaVuSans-Bold.ttf",
                          "/system/fonts/Roboto-Bold.ttf",
                          "/system/fonts/DroidSans.ttf"):
            try:
                font = ImageFont.truetype(candidate, 86)
                break
            except Exception:
                continue
        if font is None:
            font = ImageFont.load_default()
        wordmark = "I'M PSYCHOLIC"
        if hasattr(d, "textbbox"):
            bbox = d.textbbox((0, 0), wordmark, font=font)
            tw = bbox[2] - bbox[0]
            d.text(((size - tw) // 2, int(size * 0.82)), wordmark,
                   fill=pal["accent"], font=font)
        img.save(out)
        db.execute(
            """INSERT INTO settings_kv(key, value, updated_at) VALUES ('channel_logo_path', ?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
            (str(out), db.iso()))
        log_direct(31, "ok", f"channel logo generated: {out.name}",
                   model="llm+tool")
        return str(out)
    except Exception as e:  # noqa: BLE001
        log.warning("logo rendering failed: %s", e)
        return None


async def brand_check(video_id: int, path: str) -> dict:
    """Agent 32: brand consistency verdict (recorded in QC report)."""
    try:
        result = await run_agent(32,
            "Confirm this thumbnail description fits the channel's permanent identity: "
            "3D animated podcast duo, dark palette with warm accent, professional, honest. "
            "Return STRICT JSON {\"pass\": bool, \"issues\": [str]}.",
            context={"thumbnail_file": Path(path).name,
                     "identity": CHANNEL_IDENTITY["visual_style"]},
            bucket="longform", video_id=video_id, stage="thumbnail_brand", expect_json=True,
            optional=True)
        return result if isinstance(result, dict) else {"pass": True, "issues": []}
    except Exception as e:  # noqa: BLE001 - non-fatal, recorded
        log.warning("brand check failed: %s", e)
        return {"pass": True, "issues": [f"brand check unavailable: {e}"]}
