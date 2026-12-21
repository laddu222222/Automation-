"""ffmpeg rendering paths: animation, extraction, vertical, subtitles."""
from pathlib import Path

import pytest

from app.media import ffmpeg as ff


def _has_ffmpeg() -> bool:
    import shutil
    return shutil.which("ffmpeg") is not None


needs_ffmpeg = pytest.mark.skipif(not _has_ffmpeg(), reason="ffmpeg not installed")


def _make_still(path: Path) -> Path:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (640, 360), (20, 24, 34))
    d = ImageDraw.Draw(img)
    d.ellipse([240, 60, 400, 220], fill=(235, 238, 245))
    d.line([(320, 220), (320, 320)], fill=(235, 238, 245), width=6)
    img.save(path)
    return path


@needs_ffmpeg
def test_animate_still_produces_real_mp4(tmp_path):
    still = _make_still(tmp_path / "still.png")
    out = tmp_path / "clip.mp4"
    ff.animate_still(str(still), str(out), duration=2)
    assert out.exists() and out.stat().st_size > 10_000
    dur = ff.probe_duration(str(out))
    assert 1.5 <= dur <= 3.0


@needs_ffmpeg
def test_extract_and_vertical_and_probe(tmp_path):
    still = _make_still(tmp_path / "still.png")
    src = tmp_path / "src.mp4"
    ff.animate_still(str(still), str(src), duration=4)

    seg = tmp_path / "seg.mp4"
    ff.extract_segment(str(src), 1.0, 2.0, str(seg))
    assert 1.5 <= ff.probe_duration(str(seg)) <= 2.6

    vert = tmp_path / "vert.mp4"
    ff.to_vertical(str(seg), str(vert))
    info = ff.probe_video(str(vert))
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert v["width"] == 1080 and v["height"] == 1920


@needs_ffmpeg
def test_srt_generation_and_burn(tmp_path):
    still = _make_still(tmp_path / "still.png")
    src = tmp_path / "src.mp4"
    ff.animate_still(str(still), str(src), duration=3)

    srt = tmp_path / "subs.srt"
    ff.generate_srt([{"start": 0.0, "end": 1.5, "text": "First line"},
                     {"start": 1.5, "end": 3.0, "text": "Second line"}], str(srt))
    content = Path(srt).read_text()
    assert "00:00:00,000 --> 00:00:01,500" in content
    assert "First line" in content

    out = tmp_path / "burned.mp4"
    ff.burn_subtitles(str(src), str(srt), str(out))
    assert out.exists() and out.stat().st_size > 10_000


@needs_ffmpeg
def test_assemble_segments_matches_audio_length(tmp_path):
    still = _make_still(tmp_path / "still.png")
    clip = tmp_path / "clip.mp4"
    ff.animate_still(str(still), str(clip), duration=2)

    # a 3-second tone as the "voice line" (clip must loop to cover it)
    voice = tmp_path / "voice.mp3"
    ff.run(["-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:a", "libmp3lame", "-q:a", "4", str(voice)])

    out = tmp_path / "assembled.mp4"
    ff.assemble_segments([str(clip)], [str(voice)], str(out))
    dur = ff.probe_duration(str(out))
    assert dur >= 2.9  # speech never cut short


@needs_ffmpeg
def test_concat_clips(tmp_path):
    still = _make_still(tmp_path / "still.png")
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    ff.animate_still(str(still), str(a), duration=1)
    ff.animate_still(str(still), str(b), duration=1)
    out = tmp_path / "cat.mp4"
    ff.concat_clips([str(a), str(b)], str(out))
    assert ff.probe_duration(str(out)) >= 1.8


def test_ffmpeg_error_is_recorded_not_silent():
    with pytest.raises(ff.FFmpegError):
        ff.run(["-i", "/definitely/missing/file.mp4", "out.mp4"])
