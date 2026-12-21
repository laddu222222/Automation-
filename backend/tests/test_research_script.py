"""Topic scoring (100-point rubric), dedupe, decisions."""
from app.engines.research import (SCORING_RUBRIC, clamp_score, compute_total,
                                  decision_for, topic_uid)
from app.engines.script import estimate_seconds, _clean_segments, _parse_scenes


def test_rubric_sums_to_100():
    assert sum(SCORING_RUBRIC.values()) == 100


def test_clamp_score_caps_at_rubric_max():
    assert clamp_score(150, 25) == 25
    assert clamp_score(-5, 25) == 0
    assert clamp_score("abc", 25) == 0
    assert clamp_score(12.6, 25) == 13


def test_compute_total_exact():
    detail = {k: cap for k, cap in SCORING_RUBRIC.items()}
    assert compute_total(detail) == 100
    assert compute_total({}) == 0
    # over-scoring one factor cannot exceed its cap
    detail2 = dict(detail)
    detail2["audience_interest"] = 999
    assert compute_total(detail2) == 100


def test_decision_thresholds_match_spec():
    assert decision_for(85) == "eligible"
    assert decision_for(80) == "eligible"
    assert decision_for(79) == "reserve"
    assert decision_for(70) == "reserve"
    assert decision_for(69) == "reject"


def test_topic_uid_is_stable_and_case_insensitive():
    a = topic_uid("The Dark Side of Kindness", "deep dive")
    b = topic_uid("  the dark side of kindness ", "DEEP DIVE")
    c = topic_uid("The Dark Side of Kindness", "other angle")
    assert a == b
    assert a != c  # different angle = different topic


def test_duplicate_titles_collapse():
    assert topic_uid("Gaslighting") == topic_uid("Gaslighting")


def test_clean_segments_normalizes_speakers():
    segs = _clean_segments([
        {"speaker": "Female Guest", "text": "  Answer here. "},
        {"speaker": "host", "text": "Question?"},
        {"speaker": "male", "text": ""},
        {"not": "a dict"},
    ])
    assert len(segs) == 2
    assert segs[0]["speaker"] == "female"
    assert segs[1]["speaker"] == "male"
    assert segs[0]["text"] == "Answer here."


def test_estimate_seconds_matches_word_count():
    script = {"segments": [{"text": "one two three four five"}]}
    # 5 words / 2.5 wps = 2 seconds
    assert estimate_seconds(script) == 2


def test_parse_scenes_fallback_when_model_returns_junk():
    scenes, assignments = _parse_scenes(None, 40)
    assert len(scenes) >= 1
    assert len(assignments) == 40
    valid_ids = {s["id"] for s in scenes}
    assert all(a in valid_ids for a in assignments)


def test_parse_scenes_respects_model_output():
    out = {"scenes": [{"id": 0, "visual": "a", "camera": "push", "broll": "b"},
                      {"id": 1, "visual": "c", "camera": "pull", "broll": "d"}],
           "assignments": [0, 0, 1]}
    scenes, assignments = _parse_scenes(out, 3)
    assert len(scenes) == 2
    assert assignments == [0, 0, 1]
