from plugin_agent.agent.config import AGENT_ROOT
from plugin_agent.agent.smoke import run_smoke
from plugin_agent.agent.validator import validate_plugin

EXAMPLE_DIRS = [
    AGENT_ROOT / "examples" / "tos-full-empty-trigger",
    AGENT_ROOT / "examples" / "tos-full-empty-trigger-orch",
]


def test_examples_validate():
    for example_dir in EXAMPLE_DIRS:
        report = validate_plugin(example_dir)
        assert report["ok"], f"{example_dir.name}: {report['errors']}"


def test_examples_smoke_pass():
    for example_dir in EXAMPLE_DIRS:
        report = run_smoke(example_dir, cycles=2)
        assert report["ok"], f"{example_dir.name}: {[c for c in report['checks'] if not c['ok']]}"
        assert len(report["tasks_created"]) == 1
        task = report["tasks_created"][0]
        assert task["nodes"][0]["action"] == "pick" and task["nodes"][1]["action"] == "drop"
