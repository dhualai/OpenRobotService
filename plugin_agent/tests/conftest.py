from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin_agent.agent.config import skill_version  # noqa: E402
from plugin_agent.agent.workspace import Workspace  # noqa: E402

DEFAULT_CONFIG = {
    "usp_base_url": "http://127.0.0.1:8080",
    "usp_token": "",
    "http_timeout_seconds": 10,
    "poll_interval_seconds": 5,
    "source_storage_ids": ["storage-01"],
    "target_storage_ids": ["storage-02", "storage-03", "storage-04"],
}
DEFAULT_SCHEMA = {
    "type": "object",
    "properties": {
        "usp_base_url": {"type": "string"},
        "usp_token": {"type": "string"},
        "http_timeout_seconds": {"type": "number"},
        "poll_interval_seconds": {"type": "number"},
        "source_storage_ids": {"type": "array", "items": {"type": "string"}},
        "target_storage_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["usp_base_url"],
}

VALID_TRIGGER_CODE = '''"""最小正确实现：FULL 起点→EMPTY 终点，查在途任务去重。"""
from __future__ import annotations
from usp_client import UspClient

ACTIVE = {"CREATED", "SCHEDULING", "PROCESSING", "PAUSED"}


def _storages(client, state):
    data = client.request("POST", "/storagePlatform/storage/queryStorage", json_body={
        "page": 1, "size": 100,
        "filters": {"field": "occupyState", "op": "eq", "value": state},
    })
    return data or []


def _active(client):
    busy_sources, pairs = set(), set()
    data = client.request("GET", "/api/tasks", params={"page": 1, "size": 100}) or []
    for task in data:
        if task.get("status") not in ACTIVE:
            continue
        nodes = task.get("taskNodeList") or []
        pick = next((n.get("storageLocationId") for n in nodes if n.get("action") == "pick"), None)
        drop = next((n.get("storageLocationId") for n in nodes if n.get("action") == "drop"), None)
        if pick:
            busy_sources.add(pick)
        if pick and drop:
            pairs.add((pick, drop))
    return busy_sources, pairs


class Plugin:
    def __init__(self, config, client):
        self.sources = list(config.get("source_storage_ids") or [])
        self.targets = list(config.get("target_storage_ids") or [])
        self.client = client

    def run_once(self):
        full = {s["id"] for s in _storages(self.client, "FULL")}
        empty = {s["id"] for s in _storages(self.client, "EMPTY")}
        sources = [s for s in self.sources if s in full]
        targets = [t for t in self.targets if t in empty]
        if not sources or not targets:
            return {"created": 0}
        busy_sources, pairs = _active(self.client)
        for src in sources:
            if src in busy_sources:
                continue
            for dst in targets:
                if (src, dst) in pairs:
                    continue
                data = self.client.request("POST", "/api/wcs/task", json_body={
                    "name": "auto-transfer", "priority": 0,
                    "taskNodeList": [
                        {"storageLocationId": src, "action": "pick"},
                        {"storageLocationId": dst, "action": "drop"},
                    ],
                })
                return {"created": 1, "task_id": (data or {}).get("id")}
        return {"created": 0}


def run_once(config):
    client = UspClient(config["usp_base_url"], token=(config.get("usp_token") or None),
                       timeout=float(config.get("http_timeout_seconds", 10)))
    return Plugin(config, client).run_once()
'''

VALID_TRIGGER_TEST = '''import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_manifest_basic():
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["id"] == ROOT.name
    assert manifest["type"] == "service"


def test_run_once_callable():
    import plugin
    assert callable(plugin.run_once)
'''


VALID_FLOW_TRIGGER_CODE = '''"""最小编排版实现：flow.storage.query + flow.task.query + flow.task.create。"""
from __future__ import annotations
from usp_client import UspClient

ACTIVE = {"CREATED", "SCHEDULING"}


class Plugin:
    def __init__(self, config, client):
        self.sources = list(config.get("source_storage_ids") or [])
        self.targets = list(config.get("target_storage_ids") or [])
        self.biz_prefix = str(config.get("biz_id_prefix") or "TOS")
        self.client = client

    def _storages(self, state):
        data = self.client.request("POST", "/storagePlatform/storage/queryStorage", json_body={
            "page": 1, "size": 100,
            "filters": {"field": "occupyState", "op": "eq", "value": state},
        })
        return data or []

    def _active_pairs(self):
        data = self.client.request("GET", "/TaskFlow/usp/tasks", params={
            "page": 1, "size": 100, "status": "SCHEDULING",
        })
        busy_sources, pairs = set(), set()
        for task in (data or []):
            if task.get("status") not in ACTIVE:
                continue
            nodes = task.get("taskNodeList") or []
            pick = next((n.get("storageLocationId") for n in nodes if n.get("action") == "pick"), None)
            drop = next((n.get("storageLocationId") for n in nodes if n.get("action") == "drop"), None)
            if pick:
                busy_sources.add(pick)
            if pick and drop:
                pairs.add((pick, drop))
        return busy_sources, pairs

    def run_once(self):
        full = {s["id"] for s in self._storages("FULL")}
        empty = {s["id"] for s in self._storages("EMPTY")}
        sources = [s for s in self.sources if s in full]
        targets = [t for t in self.targets if t in empty]
        if not sources or not targets:
            return {"created": 0}
        busy_sources, pairs = self._active_pairs()
        for src in sources:
            if src in busy_sources:
                continue
            for dst in targets:
                if (src, dst) in pairs:
                    continue
                data = self.client.request("POST", "/TaskFlow/usp/task", json_body={
                    "id": f"{self.biz_prefix}-{src}-{dst}",
                    "name": "auto-transfer",
                    "priority": 0,
                    "taskNodeList": [
                        {"storageLocationId": src, "action": "pick"},
                        {"storageLocationId": dst, "action": "drop"},
                    ],
                })
                return {"created": 1, "task_id": (data or {}).get("id"),
                        "source_task_id": (data or {}).get("sourceTaskId")}
        return {"created": 0}


def run_once(config):
    client = UspClient(config["usp_base_url"], token=(config.get("usp_token") or None),
                       timeout=float(config.get("http_timeout_seconds", 10)))
    return Plugin(config, client).run_once()
'''

VALID_FLOW_TRIGGER_TEST = '''import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_manifest_basic():
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["id"] == ROOT.name
    assert manifest["usp_compat"]["usp_version"] == "2.11.2"
    assert manifest["usp_compat"]["min_usp_version"]
    assert manifest["usp_compat"]["catalog_version"] == "3.0"


def test_run_once_callable():
    import plugin
    assert callable(plugin.run_once)
'''

FLOW_COMPAT = {"usp_version": "2.11.2", "min_usp_version": "2.11.2", "catalog_version": "3.0"}
FLOW_INTERFACES = [
    {"id": "flow.storage.query", "method": "POST", "path": "/storagePlatform/storage/queryStorage", "usage": "查库位空满"},
    {"id": "flow.task.query", "method": "GET", "path": "/TaskFlow/usp/tasks", "usage": "查在途任务"},
    {"id": "flow.task.create", "method": "POST", "path": "/TaskFlow/usp/task", "usage": "创建任务"},
]


@pytest.fixture
def make_plugin(tmp_path):
    def _make(*, plugin_id="demo-plugin", plugin_code=None, config=None,
              manifest_override=None, test_code=None, config_override=None):
        root = tmp_path / plugin_id
        ws = Workspace(root)
        ws.scaffold(
            plugin_id=plugin_id, name="测试插件", description="用于校验器测试",
            plugin_type="service", skill_version=skill_version(), model="test-model",
            usp_version="2.11.2", catalog_version="3.0",
        )
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        manifest["interfaces"] = [
            {"id": "storage.query", "method": "POST",
             "path": "/storagePlatform/storage/queryStorage", "usage": "测试"},
        ]
        manifest["config_schema"] = DEFAULT_SCHEMA
        if manifest_override:
            manifest.update(manifest_override)
        (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        cfg = dict(DEFAULT_CONFIG)
        if config:
            cfg = config
        if config_override:
            cfg.update(config_override)
        (root / "config.example.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        if plugin_code is not None:
            (root / "plugin.py").write_text(plugin_code, encoding="utf-8")
        if test_code is not None:
            (root / "tests" / "test_plugin.py").write_text(test_code, encoding="utf-8")
        return root

    return _make
