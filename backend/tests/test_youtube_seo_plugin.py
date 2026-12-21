"""AntiGem youtube-automation SEO plugin wiring (mocked, no live network)."""
import asyncio

from app.engines import seo
from app.providers import youtube_seo_plugin


def test_plugin_enrichment_reaches_agents_and_audit(monkeypatch):
    captured = []

    async def fake_optimize(topic, **kw):
        return {
            "success": True,
            "surface_titles": [{"title": "Dark Psychology Signs That Reveal Hidden Control"}],
            "live_search_keywords": [{"keyword": "dark psychology signs"},
                                     {"keyword": "manipulation signs"}],
            "competitor_analysis": {"competitor_keywords": ["covert control"]},
            "hook_script_15s": {"format": "hook"},
        }

    async def fake_audit(*a, **kw):
        return {"success": True, "seo_score": 91,
                "tier": "90+ High-CTR & Search Optimized", "ready": True,
                "penalties": []}

    async def fake_run_agent(agent_id, prompt, *, context=None, **kw):
        captured.append({"agent_id": agent_id, "context": context, "prompt": prompt})
        if agent_id == 33:
            return {"titles": ["Dark Psychology Signs That Reveal Hidden Control"],
                    "selected": "Dark Psychology Signs That Reveal Hidden Control"}
        if agent_id == 34:
            return {"description": "Dark psychology signs explained.\n\n00:00 Intro\n02:00 Signs"}
        if agent_id == 35:
            return {"tags": ["dark psychology signs", "manipulation signs"]}
        if agent_id == 36:
            return {"hashtags": ["#darkpsychology", "#selfimprovement"]}
        return {"pass": True,
                "title": "Dark Psychology Signs That Reveal Hidden Control",
                "description": "Dark psychology signs explained.\n\n00:00 Intro\n02:00 Signs",
                "tags": ["dark psychology signs", "manipulation signs"],
                "hashtags": ["#darkpsychology", "#selfimprovement"], "issues": []}

    monkeypatch.setattr(youtube_seo_plugin, "available", lambda: True)
    monkeypatch.setattr(youtube_seo_plugin, "seo_optimize", fake_optimize)
    monkeypatch.setattr(youtube_seo_plugin, "audit", fake_audit)
    monkeypatch.setattr(seo, "run_agent", fake_run_agent)

    out = asyncio.run(seo.generate_metadata(
        "The Silent Discredit",
        {"segments": [{"text": "Dark psychology signs and covert control."}]},
        ["dark psychology signs"], video_id=1, kind="longform"))

    title_agent = next(c for c in captured if c["agent_id"] == 33)
    plugin_ctx = title_agent["context"]["plugin_seo"]
    assert plugin_ctx["suggested_titles"] == ["Dark Psychology Signs That Reveal Hidden Control"]
    assert "manipulation signs" in plugin_ctx["suggest_keywords"]
    assert "covert control" in plugin_ctx["competitor_keywords"]
    assert out["title"] == "Dark Psychology Signs That Reveal Hidden Control"
    assert out["plugin_seo_audit"]["score"] == 91
    assert out["plugin_seo_audit"]["ready"] is True
    # The gate needs a declaration plus a visible disclosure line.
    assert out["self_disclosed_ai"] is True
    assert out["synthetic_media"] is True
    assert out["made_for_kids"] is False
    assert "disclosure" in out["description"].lower()
