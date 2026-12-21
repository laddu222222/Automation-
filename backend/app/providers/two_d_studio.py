"""Bridge to the local AntiGem 2D Video Editing Studio extension.

The 2D Studio is a full Python editing/rendering engine (PIL + numpy + ffmpeg).
It is used here for what it does best and what our main pipeline does not do:
branded vertical kinetic title cards for Shorts.

The integration is intentionally narrow and fail-soft: build a tiny project
folder with EDIT.json + silent audio, render a 9:16 intro/cover, and return the
real files. Any failure leaves the existing Short untouched.
"""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

from ..config import settings
from ..logging_setup import log

STYLE_NAMES = ("kinetic", "documentary", "noir", "box", "doodle", "arcade")


def _root() -> Path:
    return Path(settings.two_d_studio_dir)


def _renderer() -> Path:
    return _root() / "core" / "engine" / "render.py"


def available() -> bool:
    return bool(settings.two_d_studio_enabled
                and (_root() / "studio.py").exists()
                and _renderer().exists())


def clean_text(value: str, limit: int = 52) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit].strip()


async def _run(cmd: list[str], cwd: Path, timeout: int = 240) -> subprocess.CompletedProcess:
    return await asyncio.to_thread(
        subprocess.run, cmd, cwd=str(cwd), capture_output=True, text=True,
        timeout=timeout)


async def health() -> dict:
    ok = available()
    detail = "extension detected" if ok else "not found"
    styles: list[str] = []
    if ok:
        try:
            proc = await _run([sys.executable, str(_root() / "studio.py"), "styles"],
                              cwd=_root(), timeout=45)
            text = (proc.stdout or "") + (proc.stderr or "")
            styles = [s for s in STYLE_NAMES if re.search(rf"\b{s}\b", text)]
            if proc.returncode == 0 and styles:
                detail = f"engine ready ({len(styles)} styles)"
            else:
                ok = False
                detail = "engine present but styles probe failed"
        except Exception as e:  # noqa: BLE001
            ok = False
            detail = f"probe failed: {e}"
    return {"provider": "2d_video_editing_studio", "ok": ok, "detail": detail,
            "styles": styles, "root": str(_root())}


async def render_intro(text: str, *, out_dir: str | Path, kicker: str = "I'M PSYCHOLIC",
                       style: str = "kinetic", duration: float = 1.6,
                       bg_image: Optional[str] = None,
                       timeout: int = 240) -> Optional[dict]:
    """Render a 9:16 kinetic intro card + cover still. Returns real file paths."""
    if not available():
        return None
    title = clean_text(text)
    if not title:
        return None
    style = style if style in STYLE_NAMES else "kinetic"
    project = Path(out_dir)
    project.mkdir(parents=True, exist_ok=True)
    duration = max(1.2, min(3.0, float(duration)))

    bg = "dark"
    if bg_image:
        candidate = Path(bg_image).expanduser()
        if candidate.exists():
            bg = str(candidate.resolve())

    spec = {
        "style": style,
        "aspect": "9:16",
        "fps": 30,
        "captions": "off",
        "audio": "silence.wav",
        "scenes": [{
            "at": 0,
            "until": duration,
            "bg": bg,
            "layout": "hero",
            "camera": "push_in",
            "items": [
                {"type": "kicker", "text": kicker},
                {"type": "title", "text": title, "at": 0.12},
                {"type": "keyword", "text": "DARK PSYCHOLOGY", "at": max(0.7, duration - 0.7)},
            ],
        }],
    }
    (project / "EDIT.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")

    try:
        await _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                    "-t", f"{duration:.3f}", "silence.wav"],
                   cwd=project, timeout=60)
        proc = await _run([sys.executable, str(_renderer()), "video",
                           "--edit", "EDIT.json", "--1080p", "--fps", "30",
                           "--out", "intro.mp4"], cwd=project, timeout=timeout)
        intro = project / "intro.mp4"
        if proc.returncode != 0 or not intro.exists() or intro.stat().st_size <= 0:
            log.warning("2d-studio intro render failed: %s",
                        ((proc.stderr or "") + (proc.stdout or ""))[-400:])
            return None

        still = await _run([sys.executable, str(_renderer()), "still", f"{duration - 0.35:.2f}",
                            "--edit", "EDIT.json", "--1080p"], cwd=project, timeout=120)
        cover = project / f"_stills/t{duration - 0.35:07.2f}.png"
        if still.returncode != 0 or not cover.exists():
            cover = None
    except Exception as e:  # noqa: BLE001
        log.warning("2d-studio intro failed: %s", e)
        return None

    log.info("2d-studio intro rendered: %s (cover=%s)", intro, cover)
    return {"video": str(intro), "cover": str(cover) if cover else None,
            "style": style, "duration": duration}
