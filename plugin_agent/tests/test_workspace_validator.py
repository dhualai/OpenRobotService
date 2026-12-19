import json

import pytest

from plugin_agent.agent.config import skill_version
from plugin_agent.agent.validator import validate_plugin
from plugin_agent.agent.workspace import Workspace


def test_scaffold_and_sandbox(tmp_path):
    root = tmp_path / "my-plugin"
    ws = Workspace(root)
    files = ws.scaffold(plugin_id="my-plugin", name="演示", description="一个演示插件",
                        plugin_type="service", skill_version=skill_version(), model="test-model")
    assert "manifest.json" in files and "plugin.py" in files and "tests/test_plugin.py" in files
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["id"] == "my-plugin"
    assert manifest["generated_by"]["skill_version"] == skill_version()
    assert manifest["generated_by"]["model"] == "test-model"
    assert "演示" in (root / "README.md").read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        ws.scaffold(plugin_id="my-plugin", name="x", description="x", plugin_type="service",
                    skill_version=skill_version(), model="m")

    with pytest.raises(ValueError):
        ws.write_file("../escape.txt", "x")
    with pytest.raises(ValueError):
        ws.read_file("../../etc/passwd")


def test_scaffold_rejects_bad_inputs(tmp_path):
    ws = Workspace(tmp_path / "p")
    with pytest.raises(ValueError):
        ws.scaffold(plugin_id="Bad ID!", name="x", description="x", plugin_type="service",
                    skill_version=skill_version(), model="m")
    with pytest.raises(ValueError):
        ws.scaffold(plugin_id="ok-id", name="x", description="x", plugin_type="ui",
                    skill_version=skill_version(), model="m")


def test_validator_passes_for_valid_plugin(make_plugin):
    root = make_plugin(plugin_id="ok-plugin")
    report = validate_plugin(root)
    assert report["ok"] is True, report["errors"]
    assert any(c["name"] == "pytest" and c["ok"] for c in report["checks"])


def test_validator_rejects_unknown_interface_literal(make_plugin):
    code = 'PATH = "/api/doesNotExist"\ndef run_once(config):\n    return {}\n'
    root = make_plugin(plugin_id="bad-path", plugin_code=code)
    report = validate_plugin(root, run_tests=False)
    assert report["ok"] is False
    assert any("不存在的路径" in e for e in report["errors"])


def test_validator_rejects_undeclared_interface(make_plugin):
    code = 'PATH = "/api/wcs/task"\ndef run_once(config):\n    return {}\n'
    root = make_plugin(plugin_id="undeclared", plugin_code=code)
    report = validate_plugin(root, run_tests=False)
    assert any("未声明" in e for e in report["errors"])


def test_validator_rejects_danger_without_ack(make_plugin):
    code = 'PATH = "/api/tasks/forceFinish"\ndef run_once(config):\n    return {}\n'
    root = make_plugin(plugin_id="danger-plugin", plugin_code=code, manifest_override={
        "interfaces": [{"id": "task.force_finish", "method": "POST", "path": "/api/tasks/forceFinish"}],
    })
    report = validate_plugin(root, run_tests=False)
    assert any("危险接口" in e for e in report["errors"])


def test_validator_rejects_config_key_missing_in_schema(make_plugin):
    root = make_plugin(plugin_id="cfg-schema", config_override={"extra_key": 1},
                       config={**{"usp_base_url": "http://x"}, "extra_key": 1})
    report = validate_plugin(root, run_tests=False)
    assert any("extra_key" in e and "config_schema" in e for e in report["errors"])


def test_validator_rejects_id_dir_mismatch(make_plugin):
    root = make_plugin(plugin_id="dir-name")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    manifest["id"] = "other-name"
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    report = validate_plugin(root, run_tests=False)
    assert any("目录名" in e for e in report["errors"])
