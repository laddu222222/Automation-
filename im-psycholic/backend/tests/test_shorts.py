"""Shorts extraction math: timeline, moment clamping (20-30s rules)."""
import asyncio

from app.engines import shorts
from app.engines.seo import _strip_timestamps
from app.engines.shorts import _timeline, _parse_moments, MIN_LEN, MAX_LEN


def _script(n: int) -> dict:
    return {"segments": [{"text": f"line {i}", "speaker": "male"} for i in range(n)],
            "line_durations": [2.0] * n}


def test_timeline_accumulates_durations():
    tl = _timeline(_script(5))
    assert len(tl) == 5
    assert tl[0]["start"] == 0.0 and tl[0]["end"] == 2.0
    assert tl[4]["start"] == 8.0 and tl[4]["end"] == 10.0


def test_timeline_without_durations_uses_default():
    script = {"segments": [{"text": "a", "speaker": "male"},
                           {"text": "b", "speaker": "female"}]}
    tl = _timeline(script)
    assert tl[1]["start"] == 2.5  # default 2.5s per line


def test_parse_moments_clamps_to_max_length():
    moments = [{"start": 10, "end": 90, "reason": "too long"}]
    out = _parse_moments({"moments": moments}, [], total=300)
    assert out[0]["end"] - out[0]["start"] == MAX_LEN


def test_parse_moments_extends_short_moments():
    moments = [{"start": 10, "end": 15, "reason": "short"}]
    out = _parse_moments({"moments": moments}, [], total=300)
    assert out[0]["end"] - out[0]["start"] >= MIN_LEN


def test_parse_moments_rejects_out_of_range():
    moments = [{"start": -5, "end": 10}, {"start": 500, "end": 520},
               {"start": "x", "end": "y"}]
    out = _parse_moments({"moments": moments}, [], total=300)
    assert out == []


def test_parse_moments_handles_list_and_junk():
    assert _parse_moments("garbage", [], 100) == []
    assert _parse_moments([{"start": 1, "end": 26, "reason": "ok"}], [], 100)[0]["start"] == 1


def test_short_description_drops_timestamp_lines():
    text = "Great hook.\n\n0:00 Intro\n0:25 The trap\nMore context.\n\n3:10 outro"
    assert _strip_timestamps(text) == "Great hook.\n\nMore context."


def test_short_description_drops_bulleted_timestamps_and_empty_headings():
    text = (
        "Learn the secret.\n\nSummary:\nReal context here.\n\n"
        "Key Takeaways:\n- 0:00 The Trap\n- 0:05 Why It Fails\n- 0:25 Boundaries\n\n"
        "Disclosure: AI-assisted voice.\n\n#shorts #psychology")
    cleaned = _strip_timestamps(text)
    assert "0:00" not in cleaned and "0:25" not in cleaned
    assert "Key Takeaways:" not in cleaned
    assert "Summary:" in cleaned and "Disclosure:" in cleaned


def _probe(width=1080, height=1920, duration=25.0, audio=True):
    streams = [{"codec_type": "video", "width": width, "height": height}]
    if audio:
        streams.append({"codec_type": "audio"})
    return {"format": {"duration": str(duration)}, "streams": streams}


def test_measure_short_passes_real_vertical_clip(monkeypatch, tmp_path):
    srt = tmp_path / "c.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nhi\n")
    monkeypatch.setattr(shorts.ff, "probe_video", lambda p: _probe())
    monkeypatch.setattr(shorts.ff, "audio_stats", lambda p: {"mean_db": -18.0, "max_db": -2.0})
    qc = asyncio.run(shorts._measure_short(str(tmp_path / "v.mp4"), srt))
    assert qc["pass"] is True
    assert qc["measurements"]["height"] == 1920
    assert qc["measurements"]["audio_mean_db"] == -18.0


def test_measure_short_flags_horizontal_silent_and_empty_srt(monkeypatch, tmp_path):
    srt = tmp_path / "c.srt"
    srt.write_text("")
    monkeypatch.setattr(shorts.ff, "probe_video", lambda p: _probe(1920, 1080, 12.0))
    monkeypatch.setattr(shorts.ff, "audio_stats", lambda p: {"mean_db": -80.0, "max_db": -60.0})
    qc = asyncio.run(shorts._measure_short(str(tmp_path / "v.mp4"), srt))
    assert qc["pass"] is False
    joined = " ".join(qc["issues"])
    assert "not vertical" in joined and "silent" in joined
    assert "subtitle file" in joined and "15-60s" in joined
