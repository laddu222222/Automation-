"""End-to-end pipeline test: topic -> script -> voice -> video -> thumbnail
-> SEO -> gates -> Shorts extraction.

AI providers are stubbed (no keys in CI), but ALL media work is REAL:
ffmpeg renders scenes, assembles segments, burns subtitles and extracts
vertical Shorts exactly as production does.
"""
import asyncio
from pathlib import Path

import pytest

from app import db
from app.config import settings
from app.orchestrator import (h_script, h_audio, h_video, h_thumb, h_seo,
                              h_gates, h_shorts)

# ---------------------------------------------------------------- stubs

SEGMENTS = [
    {"speaker": "male", "text": "Welcome back to the show today we are exploring "
                                "why kind people often attract manipulators in life.",
     "emotion": "curious"},
    {"speaker": "female", "text": "Great question the answer lies in a psychological "
                                  "pattern called low boundaries which abusers can sense.",
     "emotion": "thoughtful"},
    {"speaker": "male", "text": "So what is the first sign someone should watch for "
                                "when a new person enters their life?",
     "emotion": "curious"},
    {"speaker": "female", "text": "Watch for love bombing early excessive praise and "
                                  "attention that feels rushed is a classic warning sign.",
     "emotion": "serious"},
    {"speaker": "male", "text": "And how does someone break that pattern for good "
                                "in their daily habits and choices?",
     "emotion": "curious"},
    {"speaker": "female", "text": "By practising calm boundaries you answer slowly and "
                                  "you decide your own pace which removes the hook entirely.",
     "emotion": "warm"},
    {"speaker": "male", "text": "Let us talk about the silent treatment does that count "
                                "as real manipulation in relationships?",
     "emotion": "curious"},
    {"speaker": "female", "text": "Absolutely it creates anxiety and self doubt which "
                                  "keeps the target chasing approval from the other person.",
     "emotion": "serious"},
    {"speaker": "male", "text": "What is one practical exercise a viewer can try "
                                "starting tonight to rebuild their confidence?",
     "emotion": "curious"},
    {"speaker": "female", "text": "Write down three decisions you postponed waiting "
                                  "for permission then make one of them yourself today.",
     "emotion": "warm"},
]

SCENES = [
    {"id": 0, "visual": "stickman host at podcast desk, warm key light", "camera": "push in"},
    {"id": 1, "visual": "stickman guest explaining, cool rim light", "camera": "slow pan"},
    {"id": 2, "visual": "two stickmen in studio wide shot", "camera": "static"},
]

STAGE_RESPONSES = {
    "script_draft": {"working_title": "Why Kind People Attract Manipulators",
                     "segments": SEGMENTS},
    "script_story": {"segments": SEGMENTS},
    "script_hook": {"variants": ["Hook A", "Hook B"],
                    "selected": "Why do kind people keep attracting manipulators?"},
    "script_scenes": {"scenes": SCENES, "assignments": [0, 0, 1, 1, 2, 2, 0, 1, 2, 0]},
    "script_qc": {"pass": True, "issues": []},
    "voice_pronunciation": {"replacements": []},
    "audio_qc": {"pass": True, "issues": []},
    "video_continuity": {"fixes": []},
    "video_emotion": {"cues": []},
    "video_grade": {"contrast": 1.05, "saturation": 1.1, "brightness": 0.0},
    "video_final_qc": {"pass": True, "issues": []},
    "thumbnail_concepts": {"concepts": [
        {"concept": "stickman holding a mask, dramatic light",
         "text_overlay": "KIND ≠ WEAK", "layout": "left"}]},
    "thumbnail_rank": {"order": [0], "scores": [92]},
    "thumbnail_brand": {"pass": True, "issues": []},
    "seo_titles": {"titles": ["Why Kind People Attract Manipulators (Psychology)"],
                   "selected": "Why Kind People Attract Manipulators (Psychology)"},
    "seo_description": {"description": "In this episode we break down the psychology "
                                       "of manipulation and how to protect yourself."},
    "seo_tags": {"tags": ["dark psychology", "self improvement", "manipulation"]},
    "seo_hashtags": {"hashtags": ["#psychology", "#selfimprovement"]},
    "seo_validate": {"pass": True,
                     "title": "Why Kind People Attract Manipulators (Psychology)",
                     "description": "In this episode we break down the psychology "
                                    "of manipulation and how to protect yourself.",
                     "tags": ["dark psychology", "self improvement", "manipulation"],
                     "hashtags": ["#psychology", "#selfimprovement"], "issues": []},
    "policy_review": {"copyright": "pass", "reused_content": "pass",
                      "guidelines": "pass", "advertiser": "pass", "issues": []},
    "publishing_quality": {"approved": True,
                           "checks": {"package": "pass", "metadata": "pass",
                                      "media": "pass", "disclosure": "pass"},
                           "issues": []},
    "shorts_select": {"moments": [{"start": 2.0, "end": 26.0,
                                   "reason": "powerful warning sign"}]},
}


async def fake_generate_json(prompt, **kw):
    stage = kw.get("stage", "")
    if stage in STAGE_RESPONSES:
        return STAGE_RESPONSES[stage]
    return {"pass": True, "issues": []}


async def fake_generate_text(prompt, **kw):
    return str(await fake_generate_json(prompt, **kw))


async def fake_synth(text, role, out_path, **kw):
    """Real audio file sized to the spoken text (like real TTS would be)."""
    from app.media import ffmpeg as ff
    words = max(3, len(text.split()))
    dur = words / 2.5
    ff.run(["-f", "lavfi", "-i", f"sine=frequency={'330' if role == 'male' else '550'}"
                                 f":duration={dur:.2f}",
            "-c:a", "libmp3lame", "-q:a", "6", out_path])
    return out_path


async def fake_clip(prompt, duration, out_dir, stem="clip", **kw):
    """Real 1s mp4 rendered by ffmpeg (what the local provider does)."""
    from app.media import ffmpeg as ff
    from PIL import Image, ImageDraw
    out_path = Path(out_dir) / f"{stem}.mp4"
    img_path = str(out_path) + ".png"
    img = Image.new("RGB", (640, 360), (18, 20, 30))
    d = ImageDraw.Draw(img)
    d.ellipse([260, 60, 380, 180], fill=(230, 235, 245))
    img.save(img_path)
    ff.animate_still(img_path, str(out_path), duration=1)
    return out_path, "local-stub"


async def fake_image(prompt, out_path, **kw):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1280, 720), (14, 16, 24))
    d = ImageDraw.Draw(img)
    d.ellipse([700, 150, 1100, 550], fill=(240, 242, 248))
    img.save(out_path)
    return out_path


@pytest.fixture()
def stub_providers(monkeypatch):
    from app.providers import gemini, elevenlabs, video_base
    monkeypatch.setattr(gemini, "generate_json", fake_generate_json)
    monkeypatch.setattr(gemini, "generate_text", fake_generate_text)
    monkeypatch.setattr(gemini, "generate_image", fake_image)
    monkeypatch.setattr(elevenlabs, "synthesize", fake_synth)
    monkeypatch.setattr(video_base, "generate_clip", fake_clip)


def _make_topic() -> int:
    import uuid
    from app.engines.research import topic_uid
    title = "Why Kind People Attract Manipulators"
    angle = "psychology deep dive"
    return db.execute(
        """INSERT INTO topics(topic_uid, title, angle, niche, sources, score_detail,
               total_score, confidence, status, video_length_recommendation,
               created_at, updated_at)
           VALUES (?, ?, ?, 'Dark Psychology', '[]', '{}', 87, 0.9,
                   'queued', 20, ?, ?)""",
        (topic_uid(title, angle) + "-" + uuid.uuid4().hex[:8],
         title, angle, db.now(), db.now()))


def test_full_pipeline_topic_to_shorts(stub_providers, tmp_path):
    topic_id = _make_topic()
    topic = db.query_one("SELECT * FROM topics WHERE id=?", (topic_id,))

    # stage 1: script
    video_id = db.execute(
        """INSERT INTO videos(kind, topic_id, status, stage, title, created_at, updated_at)
           VALUES ('longform', ?, 'pending', 'script', ?, ?, ?)""",
        (topic_id, topic["title"], db.now(), db.now()))
    asyncio.run(h_script({"video_id": video_id, "topic_id": topic_id}, {}))
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    assert v["status"] == "script_ready"
    script = db.jload(v["script"])
    assert len(script["segments"]) == 10

    # stage 2: audio (real TTS files synthesized with real ffmpeg)
    asyncio.run(h_audio({"video_id": video_id}, {}))
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    script = db.jload(v["script"])
    assert len(script["line_durations"]) == 10
    audio_dir = settings.storage_dir / "audio" / str(video_id)
    assert len(list(audio_dir.glob("line_*.mp3"))) == 10

    # stage 3: video (real scene renders + assembly + burned subtitles)
    asyncio.run(h_video({"video_id": video_id}, {}))
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    assert v["stage"] == "thumbnail"
    assert Path(v["file_path"]).exists()
    from app.media import ffmpeg as ff
    dur = ff.probe_duration(v["file_path"])
    assert dur >= settings.min_longform_seconds
    info = ff.probe_video(v["file_path"])
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    assert any(s["codec_type"] == "video" for s in info["streams"])
    qc = db.jload(v["qc_report"])
    assert qc["pass"] is True

    # stage 4: thumbnail (real PNG via stub image + PIL overlay)
    asyncio.run(h_thumb({"video_id": video_id}, {}))
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    assert Path(v["thumbnail_path"]).exists()

    # stage 5: SEO metadata
    asyncio.run(h_seo({"video_id": video_id}, {}))
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    meta = db.jload(v["metadata"])
    assert meta["title"].startswith("Why Kind People")
    assert meta["description"]
    assert "#psychology" in meta["hashtags"]

    # stage 6: final gates -> Ready to Publish
    result = asyncio.run(h_gates({"video_id": video_id}, {}))
    assert result.get("approved") is True
    v = db.query_one("SELECT * FROM videos WHERE id=?", (video_id,))
    assert v["status"] == "ready_to_publish"

    # stage 7: Shorts extracted exclusively from this long-form video
    res = asyncio.run(h_shorts({"video_id": video_id}, {}))
    shorts = res["shorts"]
    assert 1 <= len(shorts) <= settings.daily_shorts_max
    for s in shorts:
        sv = db.query_one("SELECT * FROM videos WHERE id=?", (s["id"],))
        assert sv["kind"] == "short"
        assert sv["parent_video_id"] == video_id          # derived, not independent
        assert Path(sv["file_path"]).exists()
        # vertical 9:16
        info = ff.probe_video(sv["file_path"])
        vstream = next(x for x in info["streams"] if x["codec_type"] == "video")
        assert (vstream["width"], vstream["height"]) == (1080, 1920)
        assert sv["status"] in ("ready_to_publish", "failed")
        smeta = db.jload(sv["metadata"])
        assert smeta["title"] and smeta["description"]
        assert "#shorts" in [h.lower() for h in smeta["hashtags"]]

    # duplicate prevention: uid is derived deterministically from title+angle
    from app.engines.research import topic_uid
    assert topic["topic_uid"].startswith(topic_uid(topic["title"], topic["angle"]))


def test_pipeline_restart_resumes_not_duplicates(stub_providers):
    """A stage re-run after 'crash' reuses completed artifacts (no waste)."""
    topic_id = _make_topic()
    topic = db.query_one("SELECT * FROM topics WHERE id=?", (topic_id,))
    video_id = db.execute(
        """INSERT INTO videos(kind, topic_id, status, stage, title, created_at, updated_at)
           VALUES ('longform', ?, 'pending', 'script', ?, ?, ?)""",
        (topic_id, topic["title"], db.now(), db.now()))
    asyncio.run(h_script({"video_id": video_id, "topic_id": topic_id}, {}))
    asyncio.run(h_audio({"video_id": video_id}, {}))
    audio_dir = settings.storage_dir / "audio" / str(video_id)
    before = {p.name: p.stat().st_mtime for p in audio_dir.glob("line_*.mp3")}
    # second run: cached line files are reused (no wasted ElevenLabs quota)
    asyncio.run(h_audio({"video_id": video_id}, {}))
    after = {p.name: p.stat().st_mtime for p in audio_dir.glob("line_*.mp3")}
    assert before == after
