from plugin_agent.agent.catalog import Catalog
from plugin_agent.agent.config import AGENT_ROOT
from plugin_agent.agent.smoke import run_smoke
from plugin_agent.agent.validator import validate_plugin

SAMPLE_CATALOG = Catalog(version="2.11.2")

EXAMPLE_DIRS = [
    AGENT_ROOT / "examples" / "tos-full-empty-trigger",
    AGENT_ROOT / "examples" / "tos-full-empty-trigger-orch",
]
DOOR_EXAMPLE = AGENT_ROOT / "examples" / "door-offline-monitor"


def test_examples_validate():
    for example_dir in EXAMPLE_DIRS:
        report = validate_plugin(example_dir, catalog=SAMPLE_CATALOG)
        assert report["ok"], f"{example_dir.name}: {report['errors']}"


def test_examples_smoke_pass():
    for example_dir in EXAMPLE_DIRS:
        report = run_smoke(example_dir, cycles=2, catalog=SAMPLE_CATALOG)
        assert report["ok"], f"{example_dir.name}: {[c for c in report['checks'] if not c['ok']]}"
        assert len(report["tasks_created"]) == 1
        task = report["tasks_created"][0]
        assert task["nodes"][0]["action"] == "pick" and task["nodes"][1]["action"] == "drop"


def test_door_example_validates_and_smokes_with_2114_catalog():
    report = validate_plugin(DOOR_EXAMPLE)
    assert report["ok"], report["errors"]
    assert report["catalog"]["usp_version"] == "2.11.4"
    smoke = run_smoke(DOOR_EXAMPLE, cycles=2)
    assert smoke["ok"], [c for c in smoke["checks"] if not c["ok"]]
    assert smoke["scenario_requested"] == "auto"
    assert smoke["scenario"] == "basic"
    assert any("GET /peripheralPlatform/door/queryDoors" in line for line in smoke["requests_summary"])
