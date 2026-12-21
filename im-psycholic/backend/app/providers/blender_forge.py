"""Bridge to the local AntiGem Blender Forge extension.

Blender Forge (worker.js) is a real, dependency-free 3D generator and CPU
renderer. This module calls it through a small Node bridge and returns PNG
renders (transparent by default) that the pipeline composites into artwork.

Everything here is optional and fail-soft: if Node, the extension or the
render call fails, callers simply continue with their existing artwork.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Optional

from ..config import settings
from ..logging_setup import log

BRIDGE = Path(__file__).with_name("forge_bridge.js")
_SAFE_WORD = re.compile(r"[^A-Za-z0-9?! ]+")


def _worker() -> Path:
    return Path(settings.blender_forge_js)


def available() -> bool:
    return bool(settings.blender_forge_enabled
                and BRIDGE.exists() and _worker().exists())


def clean_word(word: str) -> str:
    value = _SAFE_WORD.sub("", str(word or "")).strip().upper()
    return value[:14] or "WHY"


async def _call(tool: str, args: dict, timeout: int = 180) -> Optional[dict]:
    if not available():
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "node", str(BRIDGE), str(_worker()), tool, json.dumps(args),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except Exception as e:  # noqa: BLE001
        log.warning("blender-forge call failed (%s): %s", tool, e)
        return None
    if proc.returncode != 0:
        log.warning("blender-forge %s exited %s: %s", tool, proc.returncode,
                    (stderr or b"")[:400].decode(errors="ignore"))
        return None
    try:
        return json.loads((stdout or b"{}").decode())
    except Exception as e:  # noqa: BLE001
        log.warning("blender-forge %s bad JSON: %s", tool, e)
        return None


async def health() -> dict:
    ok = available()
    detail = "extension detected" if ok else "not found"
    if ok:
        probe = await _call("blender_tools", {}, timeout=30)
        if probe and probe.get("success"):
            detail = "plugin loaded (blender_tools ok)"
        else:
            ok = False
            detail = "bridge present but probe failed"
    return {"provider": "blender_forge", "ok": ok, "detail": detail,
            "plugin_js": str(_worker())}


async def render_3d_word(word: str, *, out_path: str | Path,
                         size: int = 768, color: str = "#D4A017",
                         font: str = "bold", timeout: int = 180) -> Optional[str]:
    """Render a transparent 3D word PNG (gold, cinematic) via Blender Forge."""
    if not available():
        return None
    text = clean_word(word)
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", target.stem)[:40] or "forge"
    out_dir = f"~/blender-forge/ims-psycholic/{stem}"

    made = await _call("blender_text3d", {
        "text": text,
        "font": font,
        "color": color,
        "depth": 0.24,
        "out_dir": out_dir,
        "format": "glb",
        "preview": False,
        "blender_python": False,
        "export_downloads": False,
    }, timeout=timeout)
    if not made or not made.get("success") or not made.get("folder"):
        return None

    hero = await _call("blender_hero", {
        "model_path": made["folder"],
        "out_dir": out_dir + f"/hero-{int(size)}",
        "width": int(size),
        "height": int(size),
        "background": "transparent",
        "shadow": False,
        # Legacy text meshes read mirrored from the angled hero camera; the
        # front view keeps the word legible while retaining 3D shading.
        "views": ["front"],
        "grade": "cinematic",
        "bloom": True,
    }, timeout=timeout)
    if not hero or not hero.get("success"):
        return None

    files = hero.get("files") or {}
    src = files.get("hero_png") or next(
        (v for k, v in files.items() if str(k).endswith("_png")), None)
    if not src:
        return None
    src_path = Path(str(src)).expanduser()
    if not src_path.exists() or src_path.stat().st_size <= 0:
        return None
    shutil.copy2(src_path, target)
    log.info("blender-forge 3D word '%s' rendered: %s", text, target)
    return str(target)
