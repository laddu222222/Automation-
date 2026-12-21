"""Local AntiGem render plugins: Blender Forge (3D) and 2D Video Editing Studio.

Everything is mocked here - no Node, no FFmpeg, no live network. The tests
cover the real wiring contracts: sanitised prompts, safe output copying,
project-file shape, and fail-soft behaviour.
"""
import asyncio
from pathlib import Path

from app.engines import thumbnail
from app.providers import blender_forge, two_d_studio


# --------------------------------------------------------------- Blender Forge

def test_clean_word_is_safe_and_bounded():
    assert blender_forge.clean_word("  discredit!! ") == "DISCREDIT!!"
    assert blender_forge.clean_word("a" * 40) == "A" * 14
    assert blender_forge.clean_word("") == "WHY"


def test_render_3d_word_copies_real_png(monkeypatch, tmp_path):
    src = tmp_path / "hero_png" / "hero.png"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"\x89PNG\r\n\x1a\n3d")

    async def fake_call(tool, args, timeout=180):
        if tool == "blender_text3d":
            return {"success": True, "folder": "~/blender-forge/word"}
        assert tool == "blender_hero"
        assert args["background"] == "transparent"
        assert args["shadow"] is False
        return {"success": True, "files": {"hero_png": str(src)}}

    monkeypatch.setattr(blender_forge, "available", lambda: True)
    monkeypatch.setattr(blender_forge, "_call", fake_call)

    out = tmp_path / "accent.png"
    got = asyncio.run(blender_forge.render_3d_word("trust", out_path=out, size=256))
    assert got == str(out)
    assert out.read_bytes() == src.read_bytes()


def test_render_3d_word_fails_soft(monkeypatch, tmp_path):
    async def boom(tool, args, timeout=180):
        return None

    monkeypatch.setattr(blender_forge, "available", lambda: True)
    monkeypatch.setattr(blender_forge, "_call", boom)
    assert asyncio.run(blender_forge.render_3d_word(
        "help", out_path=tmp_path / "x.png")) is None
    assert not (tmp_path / "x.png").exists()


def test_thumbnail_hero_word_prefers_topic_impact_word():
    assert thumbnail._hero_word(
        "The Silent Discredit: How Subtle Help Undermines You") == "HELP"
    assert thumbnail._hero_word("Gaslighting Tactics Explained") == "GASLIGHTING"
    assert thumbnail._hero_word("") == "WHY"


def test_composite_3d_preserves_base_dimensions(tmp_path):
    from PIL import Image

    base = tmp_path / "thumb.png"
    Image.new("RGB", (1280, 720), (20, 24, 32)).save(base)
    word = tmp_path / "word.png"
    Image.new("RGBA", (200, 120), (212, 160, 23, 255)).save(word)

    thumbnail._composite_3d(base, word)
    out = Image.open(base)
    assert out.size == (1280, 720)
    assert out.format in {"PNG", None}


# ------------------------------------------------------- 2D Video Edit Studio

def test_clean_text_collapses_whitespace():
    assert two_d_studio.clean_text("  How   subtle\nhelp  hurts ") == \
        "How subtle help hurts"


def test_render_intro_writes_valid_project(monkeypatch, tmp_path):
    calls = []

    async def fake_run(cmd, cwd, timeout=240):
        calls.append([str(c) for c in cmd])
        import subprocess
        action = cmd[2] if len(cmd) > 2 else ""
        if action == "video":
            (Path(cwd) / "intro.mp4").write_bytes(b"mp4")
        elif action == "still":
            stills = Path(cwd) / "_stills"
            stills.mkdir(exist_ok=True)
            (stills / "t0001.45.png").write_bytes(b"png")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(two_d_studio, "available", lambda: True)
    monkeypatch.setattr(two_d_studio, "_run", fake_run)

    out = asyncio.run(two_d_studio.render_intro(
        "Why subtle help can undermine you", out_dir=tmp_path / "proj",
        style="noir", duration=1.8))

    assert out is not None
    assert Path(out["video"]).exists()
    assert Path(out["cover"]).exists()
    assert out["style"] == "noir"
    spec = (tmp_path / "proj" / "EDIT.json").read_text()
    assert '"aspect": "9:16"' in spec
    assert '"style": "noir"' in spec
    assert any("silence.wav" in c for c in calls[0])


def test_render_intro_fails_soft_when_disabled(monkeypatch, tmp_path):
    monkeypatch.setattr(two_d_studio, "available", lambda: False)
    assert asyncio.run(two_d_studio.render_intro(
        "text", out_dir=tmp_path / "p")) is None
