import json

from plugin_agent.agent.agent import PluginDevAgent
from plugin_agent.agent.catalog import Catalog
from plugin_agent.agent.tools import TOOL_SPECS, RunState, Toolbox
from plugin_agent.agent.workspace import Workspace
from conftest import VALID_TRIGGER_CODE, VALID_TRIGGER_TEST


def _names():
    return {t["function"]["name"] for t in TOOL_SPECS}


def test_tool_specs_complete():
    expected = {
        "search_interfaces", "get_interface", "read_skill_reference", "scaffold_plugin",
        "list_files", "read_file", "write_file", "validate_plugin", "smoke_test",
        "verify_in_environment", "package_plugin", "finish",
    }
    assert _names() == expected


def test_toolbox_full_flow_and_finish_guard(tmp_path, monkeypatch):
    root = tmp_path / "flow-plugin"
    state = RunState(requirement="demo", workspace=Workspace(root), model="test-model")
    import plugin_agent.agent.tools as tools_mod
    monkeypatch.setattr(tools_mod, "verify_against_environment", lambda target_version: {
        "ok": True, "configured": True, "env_version": target_version, "target_version": target_version,
        "version_match": True, "checks": [{"name": "verification_env_version_match", "ok": True, "detail": "ok"}],
    })
    tb = Toolbox(state, catalog=Catalog(version="2.11.2"))

    r = json.loads(tb.dispatch("search_interfaces", {"query": "库位 空满 状态"}))
    assert r["ok"] and r["results"][0]["id"] in ("storage.query", "flow.storage.query")

    r = json.loads(tb.dispatch("get_interface", {"id": "task.create"}))
    assert r["ok"] and r["interface"]["path"] == "/api/wcs/task"

    r = json.loads(tb.dispatch("scaffold_plugin", {"plugin_id": "flow-plugin", "name": "流程测试", "description": "demo"}))
    assert r["ok"] and "manifest.json" in r["files"]

    # finish 必须被拒绝
    r = json.loads(tb.dispatch("finish", {"summary": "done"}))
    assert r["ok"] is False and "validate_plugin" in r["error"]

    # 写入正确实现（先走 read/write）
    r = json.loads(tb.dispatch("read_file", {"path": "manifest.json"}))
    assert r["ok"] and "__PLUGIN_ID__" not in r["content"]
    r = json.loads(tb.dispatch("write_file", {"path": "plugin.py", "content": VALID_TRIGGER_CODE}))
    assert r["ok"]
    r = json.loads(tb.dispatch("write_file", {"path": "tests/test_plugin.py", "content": VALID_TRIGGER_TEST}))
    assert r["ok"]

    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    manifest["interfaces"] = [
        {"id": "storage.query", "method": "POST", "path": "/storagePlatform/storage/queryStorage", "usage": "查库位"},
        {"id": "task.query", "method": "GET", "path": "/api/tasks", "usage": "在途任务去重"},
        {"id": "task.create", "method": "POST", "path": "/api/wcs/task", "usage": "创建任务"},
    ]
    manifest["config_schema"] = {
        "type": "object",
        "properties": {
            "usp_base_url": {"type": "string"}, "usp_token": {"type": "string"},
            "http_timeout_seconds": {"type": "number"}, "poll_interval_seconds": {"type": "number"},
            "source_storage_ids": {"type": "array", "items": {"type": "string"}},
            "target_storage_ids": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["usp_base_url"],
    }
    tb.dispatch("write_file", {"path": "manifest.json", "content": json.dumps(manifest, ensure_ascii=False, indent=2)})
    cfg = {
        "usp_base_url": "http://127.0.0.1:8080", "usp_token": "", "http_timeout_seconds": 10,
        "poll_interval_seconds": 5, "source_storage_ids": ["storage-01"],
        "target_storage_ids": ["storage-02", "storage-03", "storage-04"],
    }
    tb.dispatch("write_file", {"path": "config.example.json", "content": json.dumps(cfg, ensure_ascii=False, indent=2)})

    r = json.loads(tb.dispatch("validate_plugin", {}))
    assert r["ok"] is True, r

    # 写入 invalidates 校验
    tb.dispatch("write_file", {"path": "README.md", "content": "# demo\n"})
    r = json.loads(tb.dispatch("package_plugin", {}))
    assert r["ok"] is False and "validate_plugin" in r["error"]

    tb.dispatch("validate_plugin", {})
    r = json.loads(tb.dispatch("smoke_test", {"scenario": "full_empty_trigger", "cycles": 2}))
    assert r["ok"] is True, r

    # 未做验证环境验证前不能打包
    r = json.loads(tb.dispatch("package_plugin", {}))
    assert r["ok"] is False and "verify_in_environment" in r["error"]
    r = json.loads(tb.dispatch("verify_in_environment", {}))
    assert r["ok"] is True and r["version_match"] is True, r

    r = json.loads(tb.dispatch("package_plugin", {}))
    assert r["ok"] is True
    assert (root / "dist" / "flow-plugin-0.1.0.zip").is_file()
    assert (root / "dist" / "delivery_report.json").is_file()

    r = json.loads(tb.dispatch("finish", {"summary": "已完成"}))
    assert r["ok"] is True and state.finished is True


class _FinishOnlyLLM:
    model = "fake-model"

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": f"call_{self.calls}",
                "type": "function",
                "function": {"name": "finish", "arguments": json.dumps({"summary": "done"})},
            }],
        }


def test_agent_loop_refuses_premature_finish_and_uses_max_steps(tmp_path):
    agent = PluginDevAgent(llm=_FinishOnlyLLM(), max_steps=3, verbose=False, trace_dir=tmp_path / "runs")
    result = agent.run("做一个插件", tmp_path / "premature-plugin")
    assert result.ok is False
    assert result.finished is False
    assert result.steps == 3
    assert result.reason == "步数用尽仍未 finish"
    traces = list((tmp_path / "runs").glob("*.json"))
    assert len(traces) == 1
    data = json.loads(traces[0].read_text(encoding="utf-8"))
    assert data["steps"] == 3 and data["ok"] is False


class _TextOnlyLLM:
    model = "fake-model"

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        return {"role": "assistant", "content": "我先想想", "tool_calls": []}


def test_agent_loop_nudges_when_no_tool_calls(tmp_path):
    llm = _TextOnlyLLM()
    agent = PluginDevAgent(llm=llm, max_steps=2, verbose=False, trace_dir=tmp_path / "runs")
    result = agent.run("x", tmp_path / "nudge-plugin")
    assert result.ok is False
    assert llm.calls == 2
