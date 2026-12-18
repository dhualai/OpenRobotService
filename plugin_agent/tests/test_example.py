from plugin_agent.agent.config import AGENT_ROOT
from plugin_agent.agent.smoke import run_smoke
from plugin_agent.agent.validator import validate_plugin

EXAMPLE_DIR = AGENT_ROOT / "examples" / "tos-full-empty-trigger"


def test_example_plugin_validates():
    report = validate_plugin(EXAMPLE_DIR)
    assert report["ok"], report["errors"]


def test_example_plugin_smoke_passes():
    report = run_smoke(EXAMPLE_DIR, cycles=2)
    assert report["ok"], [c for c in report["checks"] if not c["ok"]]
    assert len(report["tasks_created"]) == 1
    task = report["tasks_created"][0]
    assert task["nodes"][0]["action"] == "pick" and task["nodes"][1]["action"] == "drop"
