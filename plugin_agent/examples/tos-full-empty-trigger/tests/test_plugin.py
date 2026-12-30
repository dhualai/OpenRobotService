"""tos-full-empty-trigger 单元测试（不发起任何网络请求，全部用假 UspClient）。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import plugin  # noqa: E402


# --------------------------------------------------------------------- 假客户端
class FakeClient:
    """按 (method, path) 路由的假 UspClient，记录全部请求。"""

    def __init__(self, *, full_ids, empty_ids, active_tasks=None, create_id="task-new"):
        self.full_ids = list(full_ids)
        self.empty_ids = list(empty_ids)
        self.active_tasks = list(active_tasks or [])
        self.create_id = create_id
        self.calls = []

    def request(self, method, path, *, params=None, json_body=None):
        self.calls.append({"method": method, "path": path, "params": params, "json": json_body})
        if path == plugin.PATH_STORAGE_QUERY:
            state = ((json_body or {}).get("filters") or {}).get("value")
            ids = self.full_ids if state == plugin.OCCUPY_FULL else self.empty_ids
            return [
                {"id": sid, "occupyState": state, "pointId": f"p-{sid}", "mapId": "1"}
                for sid in ids
            ]
        if path == plugin.PATH_TASK_QUERY:
            status = (params or {}).get("status")
            selected = [t for t in self.active_tasks if t.get("status") == status]
            return selected
        if path == plugin.PATH_TASK_CREATE:
            return {"id": self.create_id, "name": (json_body or {}).get("name")}
        raise AssertionError(f"未登记的接口调用: {method} {path}")

    # 辅助
    def created_requests(self):
        return [c for c in self.calls if c["path"] == plugin.PATH_TASK_CREATE]


def make_config(**overrides):
    config = {
        "usp_base_url": "http://mock-usp",
        "usp_token": "",
        "http_timeout_seconds": 5,
        "poll_interval_seconds": 1,
        "source_storage_ids": ["storage-01", "storage-02"],
        "destination_storage_ids": ["storage-03", "storage-04"],
        "max_tasks_per_cycle": 1,
        "task_priority": 0,
        "task_name_prefix": "TOS-TRANSFER",
        "storage_query_page_size": 100,
        "active_task_page_size": 100,
        "active_task_statuses": ["CREATED", "SCHEDULING", "PROCESSING", "PAUSED"],
        "allow_multiple_tasks_per_destination": False,
        "notification_url": "",
    }
    config.update(overrides)
    return config


def active_task(task_id="t-1", pick="storage-01", drop="storage-03", status="SCHEDULING"):
    return {
        "id": task_id,
        "status": status,
        "taskNodeList": [
            {"id": "1", "action": "pick", "storageLocationId": pick, "status": "FINISHED"},
            {"id": "2", "action": "drop", "storageLocationId": drop, "status": "SCHEDULING"},
        ],
    }


# ------------------------------------------------------------------------ 用例
def test_manifest_basic():
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["id"] == "tos-full-empty-trigger"
    assert manifest["version"]
    assert manifest["type"] == "service"
    assert manifest["entry"] == "plugin:run_once"
    assert manifest["usp_compat"]["usp_version"] == "2.11.2"
    assert manifest["usp_compat"]["min_usp_version"] == "2.11.2"
    assert manifest["usp_compat"]["catalog_version"] == "3.0"
    ids = {item["id"] for item in manifest["interfaces"]}
    assert {"storage.query", "task.query", "task.create"} <= ids
    assert manifest["acknowledged_danger"] is False


def test_run_once_callable():
    import plugin as mod
    assert callable(mod.run_once)


def test_full_source_and_empty_destination_creates_one_task():
    """任一起点 FULL + 至少一个终点 EMPTY → 创建 1 条 pick(FULL)→drop(EMPTY) 任务。"""
    client = FakeClient(full_ids=["storage-01"], empty_ids=["storage-03", "storage-04"])
    summary = plugin.Plugin(make_config(), client).run_once()

    assert summary["created"] == 1
    assert summary["full_sources"] == ["storage-01"]
    assert summary["empty_destinations"] == ["storage-03", "storage-04"]

    created = client.created_requests()
    assert len(created) == 1
    body = created[0]["json"]
    nodes = body["taskNodeList"]
    assert [n["action"] for n in nodes] == ["pick", "drop"]
    assert nodes[0]["storageLocationId"] == "storage-01"
    assert nodes[1]["storageLocationId"] == "storage-03"
    # 默认不设置前置/后置等待确认，避免任务被卡住
    assert all(n["precondition"] is False and n["postcondition"] is False for n in nodes)


def test_idempotent_when_source_has_active_task():
    """同一源库位已有在途任务 → 本轮跳过该源库位，不重复下单。"""
    client = FakeClient(
        full_ids=["storage-01"],
        empty_ids=["storage-03"],
        active_tasks=[active_task(pick="storage-01", drop="storage-03", status="SCHEDULING")],
    )
    summary = plugin.Plugin(make_config(), client).run_once()

    assert summary["created"] == 0
    assert summary["task_ids"] == []
    assert summary["busy_sources"] == ["storage-01"]
    assert client.created_requests() == []


def test_second_source_used_when_first_source_busy():
    """起点 1 在途 → 允许用另一个有货起点 2 下单。"""
    client = FakeClient(
        full_ids=["storage-01", "storage-02"],
        empty_ids=["storage-03", "storage-04"],
        active_tasks=[active_task(pick="storage-01", drop="storage-03", status="PROCESSING")],
    )
    summary = plugin.Plugin(make_config(), client).run_once()

    assert summary["created"] == 1
    pair = summary["pairs"][0]
    assert pair["from"] == "storage-02"
    # storage-03 已被在途任务预定，应改用 storage-04
    assert pair["to"] == "storage-04"


def test_no_empty_destination_no_task():
    client = FakeClient(full_ids=["storage-01"], empty_ids=[])
    summary = plugin.Plugin(make_config(), client).run_once()
    assert summary["created"] == 0
    assert client.created_requests() == []


def test_no_full_source_no_task():
    client = FakeClient(full_ids=[], empty_ids=["storage-03"])
    summary = plugin.Plugin(make_config(), client).run_once()
    assert summary["created"] == 0
    assert client.created_requests() == []


def test_full_storage_outside_configured_sources_ignored():
    """FULL 库位不在配置的起点列表里 → 不触发搬运。"""
    client = FakeClient(full_ids=["storage-99"], empty_ids=["storage-03"])
    summary = plugin.Plugin(make_config(), client).run_once()
    assert summary["created"] == 0
    assert client.created_requests() == []


def test_empty_storage_outside_configured_destinations_ignored():
    client = FakeClient(full_ids=["storage-01"], empty_ids=["storage-99"])
    summary = plugin.Plugin(make_config(), client).run_once()
    assert summary["created"] == 0
    assert client.created_requests() == []


def test_max_tasks_per_cycle_respected():
    client = FakeClient(
        full_ids=["storage-01", "storage-02"], empty_ids=["storage-03", "storage-04"]
    )
    summary = plugin.Plugin(make_config(max_tasks_per_cycle=1), client).run_once()
    assert summary["created"] == 1
    assert len(client.created_requests()) == 1

    client2 = FakeClient(
        full_ids=["storage-01", "storage-02"], empty_ids=["storage-03", "storage-04"]
    )
    summary2 = plugin.Plugin(make_config(max_tasks_per_cycle=2), client2).run_once()
    assert summary2["created"] == 2
    assert [p["from"] for p in summary2["pairs"]] == ["storage-01", "storage-02"]
    assert [p["to"] for p in summary2["pairs"]] == ["storage-03", "storage-04"]


def test_destination_reusable_when_allowed():
    client = FakeClient(
        full_ids=["storage-01", "storage-02"],
        empty_ids=["storage-03"],
        active_tasks=[active_task(pick="storage-09", drop="storage-03", status="SCHEDULING")],
    )
    summary = plugin.Plugin(
        make_config(max_tasks_per_cycle=2, allow_multiple_tasks_per_destination=True), client
    ).run_once()
    assert summary["created"] == 1
    assert summary["pairs"][0] == {
        "from": "storage-01",
        "to": "storage-03",
        "task_id": "task-new",
    }


def test_notification_url_passed_when_configured():
    client = FakeClient(full_ids=["storage-01"], empty_ids=["storage-03"])
    plugin.Plugin(make_config(notification_url="http://cb/task"), client).run_once()
    body = client.created_requests()[0]["json"]
    assert body["notificationUrl"] == "http://cb/task"


def test_storage_query_uses_documented_filter_shape():
    """storage.query 的 filters 按接口目录请求示例结构（带 field）。"""
    client = FakeClient(full_ids=["storage-01"], empty_ids=["storage-03"])
    plugin.Plugin(make_config(), client).run_once()
    queries = [c for c in client.calls if c["path"] == plugin.PATH_STORAGE_QUERY]
    assert len(queries) == 2
    values = sorted(q["json"]["filters"]["value"] for q in queries)
    assert values == ["EMPTY", "FULL"]
    assert all(q["json"]["filters"]["field"] == "occupyState" for q in queries)


def test_in_flight_task_statuses_queried():
    client = FakeClient(full_ids=["storage-01"], empty_ids=["storage-03"])
    plugin.Plugin(make_config(), client).run_once()
    statuses = sorted(
        c["params"]["status"] for c in client.calls if c["path"] == plugin.PATH_TASK_QUERY
    )
    assert statuses == ["CREATED", "PAUSED", "PROCESSING", "SCHEDULING"]


def test_task_creation_failure_does_not_raise():
    class FailingCreateClient(FakeClient):
        def request(self, method, path, *, params=None, json_body=None):
            if path == plugin.PATH_TASK_CREATE:
                self.calls.append({"method": method, "path": path, "params": params, "json": json_body})
                from usp_client import ApiError

                raise ApiError(method, path, message="库位不存在")
            return super().request(method, path, params=params, json_body=json_body)

    client = FailingCreateClient(full_ids=["storage-01"], empty_ids=["storage-03"])
    summary = plugin.Plugin(make_config(), client).run_once()
    assert summary["created"] == 0
    assert summary.get("errors")


def test_two_cycles_same_state_create_only_one_task():
    """模拟冒烟：库位状态不变、创建的任务一直在途 → 两轮只创建 1 条任务。"""
    client = FakeClient(full_ids=["storage-01"], empty_ids=["storage-03"])
    cfg = make_config()

    first = plugin.Plugin(cfg, client).run_once()
    assert first["created"] == 1
    # 模拟 Mock：创建后的任务状态固定为 SCHEDULING，一直存在于 USP 中
    client.active_tasks = [active_task(task_id="task-new", pick="storage-01", drop="storage-03")]

    second = plugin.Plugin(cfg, client).run_once()
    assert second["created"] == 0
    assert len(client.created_requests()) == 1
