"""The fixed 50-agent contract (spec section 7) - enforced by tests."""
from app.agents import AGENTS, AGENT_BY_ID, registry

REQUIRED_FIELDS = {"id", "name", "category", "responsibility", "inputs", "outputs",
                   "tools", "model", "depends_on", "retries", "quality"}

EXPECTED_CATEGORIES = {
    "Channel Management": 5,
    "Content Research": 5,
    "Script Writing": 5,
    "Voice & Audio": 5,
    "Video Production": 8,
    "Thumbnail & Branding": 4,
    "YouTube SEO": 5,
    "Publishing": 5,
    "Growth & Analytics": 7,
    "Master Control": 1,
}


def test_exactly_50_agents():
    assert len(AGENTS) == 50


def test_ids_are_1_to_50_unique():
    ids = [a["id"] for a in AGENTS]
    assert sorted(ids) == list(range(1, 51))


def test_unique_names_no_duplicates():
    names = [a["name"] for a in AGENTS]
    assert len(set(names)) == 50


def test_category_counts_match_spec():
    counts = {}
    for a in AGENTS:
        counts[a["category"]] = counts.get(a["category"], 0) + 1
    assert counts == EXPECTED_CATEGORIES


def test_every_agent_has_required_fields():
    for a in AGENTS:
        missing = REQUIRED_FIELDS - set(a)
        assert not missing, f"agent {a['id']} ({a['name']}) missing {missing}"
        assert a["model"] in ("fast", "pro")
        assert a["retries"] >= 1
        assert len(a["responsibility"]) > 20
        assert len(a["quality"]) > 10


def test_dependencies_reference_existing_agents():
    for a in AGENTS:
        for dep in a["depends_on"]:
            assert dep in AGENT_BY_ID, f"agent {a['id']} depends on unknown {dep}"
            assert dep != a["id"], "agent cannot depend on itself"


def test_orchestrator_is_last_and_depends_on_none():
    mo = AGENT_BY_ID[50]
    assert mo["name"] == "Master Orchestrator"
    assert mo["category"] == "Master Control"
    assert mo["depends_on"] == []


def test_registry_returns_50():
    assert len(registry()) == 50


def test_no_new_agents_possible_silently():
    """Registry is a module-level constant list - count is checked at import."""
    assert isinstance(AGENTS, list) and AGENTS[-1]["id"] == 50
