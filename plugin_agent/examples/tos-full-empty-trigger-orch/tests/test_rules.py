"""业务规则单测：空满触发、幂等去重、业务单号 vs USP 任务 ID。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import plugin  # noqa: E402
import rules  # noqa: E402

DEFINED_PATHS = {
    (plugin.PATH_STORAGE_QUERY, "POST"),
    (plugin.PATH_TASK_QUERY, "GET"),
    (plugin.PATH_TASK_CREATE, "POST"),
}


def base_config(**overrides):
    config = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
    config.update(overrides)
    return config


class FakeClient:
    """按接口目录行为模拟 USP（含创建任务的 id 幂等语义）。"""

    def __init__(self, storages, tasks=None):
        self.storages = dict(storages)
        self.tasks = list(tasks or [])
        self.calls = []

    def request(self, method, path, *, params=None, json_body=None):
        self.calls.append((method.upper(), path, params, json_body))
        if path == plugin.PATH_STORAGE_QUERY:
            return [
                {"businessId": key, "occupyState": value}
                for key, value in self.storages.items()
            ]
        if path == plugin.PATH_TASK_QUERY:
            return list(self.tasks)
        if path == plugin.PATH_TASK_CREATE:
            order_id = json_body.get("id")
            for task in self.tasks:
                if (task.get("sourceTaskId") == order_id
                        and task.get("status") in rules.IN_FLIGHT_STATUSES):
                    return task
            created = {
                "id": "12345",
                "sourceTaskId": order_id,
                "status": "SCHEDULING",
                "taskNodeList": [
                    {
                        "id": 1001 + idx,
                        "storageLocationId": node["storageLocationId"],
                        "action": node["action"],
                    }
                    for idx, node in enumerate(json_body.get("taskNodeList") or [])
                ],
            }
            self.tasks.append(created)
            return created
        raise AssertionError(f"调用了未登记接口: {method} {path}")


def test_order_id_is_deterministic():
    config = base_config(order_id_prefix="TOS-TR")
    first = rules.build_order_id(config, "storage-01", "storage-02")
    second = rules.build_order_id(config, "storage-01", "storage-02")
    assert first == second == "TOS-TR-storage-01-storage-02"


def test_creates_pick_drop_task_then_is_idempotent():
    client = FakeClient({"storage-01": "FULL", "storage-02": "EMPTY",
                         "storage-03": "EMPTY", "storage-04": "EMPTY"})
    config = base_config()
    first = plugin.Plugin(config, client).run_once()
    second = plugin.Plugin(config, client).run_once()

    assert first["created"] == 1
    assert second["created"] == 0
    assert len(client.tasks) == 1
    task = client.tasks[0]
    assert task["sourceTaskId"] == "TOS-TRANSFER-storage-01-storage-02"
    nodes = task["taskNodeList"]
    assert nodes[0]["action"] == "pick" and nodes[0]["storageLocationId"] == "storage-01"
    assert nodes[1]["action"] == "drop" and nodes[1]["storageLocationId"] == "storage-02"
    # 摘要里区分上游业务单号与 USP 任务 ID
    record = first["created_tasks"][0]
    assert record["order_id"] == "TOS-TRANSFER-storage-01-storage-02"
    assert record["source_task_id"] == "TOS-TRANSFER-storage-01-storage-02"
    assert record["usp_task_id"] == "12345"


def test_creates_one_task_per_cycle_by_default():
    client = FakeClient({"storage-01": "FULL", "storage-04": "FULL",
                         "storage-02": "EMPTY", "storage-03": "EMPTY"})
    config = base_config(max_tasks_per_cycle=1)
    summary = plugin.Plugin(config, client).run_once()
    assert summary["created"] == 1
    assert len(client.tasks) == 1


def test_two_full_sources_create_two_tasks_when_allowed():
    client = FakeClient({"storage-01": "FULL", "storage-04": "FULL",
                         "storage-02": "EMPTY", "storage-03": "EMPTY"})
    config = base_config(max_tasks_per_cycle=2)
    summary = plugin.Plugin(config, client).run_once()
    assert summary["created"] == 2
    assert len(client.tasks) == 2
    assert {t["sourceTaskId"] for t in client.tasks} == {
        "TOS-TRANSFER-storage-01-storage-02",
        "TOS-TRANSFER-storage-04-storage-03",
    }


def test_no_task_when_no_full_storage():
    client = FakeClient({"storage-01": "EMPTY", "storage-02": "EMPTY",
                         "storage-03": "EMPTY", "storage-04": "EMPTY"})
    summary = plugin.Plugin(base_config(), client).run_once()
    assert summary["created"] == 0
    assert not any(call[1] == plugin.PATH_TASK_CREATE for call in client.calls)


def test_no_task_when_no_empty_target():
    client = FakeClient({"storage-01": "FULL", "storage-02": "FULL",
                         "storage-03": "RESERVED", "storage-04": "FULL"})
    summary = plugin.Plugin(base_config(), client).run_once()
    assert summary["created"] == 0
    assert not any(call[1] == plugin.PATH_TASK_CREATE for call in client.calls)


def test_skips_source_occupied_by_in_flight_task():
    client = FakeClient(
        {"storage-01": "FULL", "storage-02": "EMPTY", "storage-03": "EMPTY", "storage-04": "EMPTY"},
        tasks=[{
            "id": "999", "sourceTaskId": "OTHER-1", "status": "SCHEDULING",
            "taskNodeList": [
                {"id": 1, "storageLocationId": "storage-01", "action": "pick"},
                {"id": 2, "storageLocationId": "storage-04", "action": "drop"},
            ],
        }],
    )
    summary = plugin.Plugin(base_config(), client).run_once()
    assert summary["created"] == 0
    assert len(client.tasks) == 1


def test_skips_target_occupied_by_in_flight_task():
    client = FakeClient(
        {"storage-01": "FULL", "storage-02": "EMPTY", "storage-03": "EMPTY", "storage-04": "EMPTY"},
        tasks=[{
            "id": "999", "sourceTaskId": "OTHER-1", "status": "CREATED",
            "taskNodeList": [
                {"id": 1, "storageLocationId": "storage-09", "action": "pick"},
                {"id": 2, "storageLocationId": "storage-02", "action": "drop"},
            ],
        }],
    )
    summary = plugin.Plugin(base_config(), client).run_once()
    assert summary["created"] == 1
    assert summary["created_tasks"][0]["drop_storage"] == "storage-03"


def test_skips_when_source_task_id_already_in_flight():
    client = FakeClient(
        {"storage-01": "FULL", "storage-02": "EMPTY", "storage-03": "EMPTY", "storage-04": "EMPTY"},
        tasks=[{"id": "999", "sourceTaskId": "TOS-TRANSFER-storage-01-storage-02",
                "status": "SCHEDULING", "taskNodeList": []}],
    )
    summary = plugin.Plugin(base_config(), client).run_once()
    assert summary["created"] == 0


def test_finished_task_does_not_block_new_order():
    client = FakeClient(
        {"storage-01": "FULL", "storage-02": "EMPTY", "storage-03": "EMPTY", "storage-04": "EMPTY"},
        tasks=[{
            "id": "999", "sourceTaskId": "TOS-TRANSFER-storage-01-storage-02",
            "status": "FINISHED",
            "taskNodeList": [
                {"id": 1, "storageLocationId": "storage-01", "action": "pick"},
                {"id": 2, "storageLocationId": "storage-02", "action": "drop"},
            ],
        }],
    )
    summary = plugin.Plugin(base_config(), client).run_once()
    assert summary["created"] == 1


def test_only_registered_interfaces_called():
    client = FakeClient({"storage-01": "FULL", "storage-02": "EMPTY",
                         "storage-03": "EMPTY", "storage-04": "EMPTY"})
    plugin.Plugin(base_config(), client).run_once()
    for method, path, _params, _body in client.calls:
        assert (path, method) in DEFINED_PATHS


def test_missing_storage_config_returns_error_summary():
    client = FakeClient({"storage-01": "FULL", "storage-02": "EMPTY"})
    summary = plugin.Plugin(base_config(start_storages=[], end_storages=[]), client).run_once()
    assert summary["created"] == 0
    assert summary["errors"]
