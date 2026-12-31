from conftest import (
    FLOW_COMPAT,
    FLOW_INTERFACES,
    VALID_FLOW_TRIGGER_CODE,
    VALID_FLOW_TRIGGER_TEST,
)

from plugin_agent.agent.catalog import Catalog
from plugin_agent.agent.mock_usp import MockUspServer
from plugin_agent.agent.smoke import run_smoke


def test_smoke_passes_for_flow_plugin(make_plugin):
    root = make_plugin(
        plugin_id="flow-trigger",
        plugin_code=VALID_FLOW_TRIGGER_CODE,
        test_code=VALID_FLOW_TRIGGER_TEST,
        manifest_override={"interfaces": FLOW_INTERFACES, "usp_compat": FLOW_COMPAT},
    )
    report = run_smoke(root, cycles=2)
    assert report["ok"] is True, report
    assert len(report["tasks_created"]) == 1
    task = report["tasks_created"][0]
    assert task["nodes"] == [
        {"storageLocationId": "storage-01", "action": "pick"},
        {"storageLocationId": "storage-02", "action": "drop"},
    ]
    assert any("/TaskFlow/usp/task" in line for line in report["requests_summary"])


def test_smoke_flow_uses_versioned_manifest_validation(make_plugin):
    from plugin_agent.agent.validator import validate_plugin

    root = make_plugin(
        plugin_id="flow-trigger-v",
        plugin_code=VALID_FLOW_TRIGGER_CODE,
        test_code=VALID_FLOW_TRIGGER_TEST,
        manifest_override={"interfaces": FLOW_INTERFACES, "usp_compat": FLOW_COMPAT},
    )
    report = validate_plugin(root, catalog=Catalog(version="2.11.2"))
    assert report["ok"] is True, report["errors"]


def test_mock_flow_endpoints_and_idempotency():
    import httpx

    cat = Catalog()
    with MockUspServer(scenario="full_empty_trigger", catalog=cat) as mock:
        payload = {
            "id": "BIZ-1",
            "name": "t",
            "priority": 3,
            "taskNodeList": [
                {"storageLocationId": "storage-01", "action": "pick", "postcondition": True},
                {"storageLocationId": "storage-02", "action": "drop"},
            ],
        }
        r = httpx.post(f"{mock.base_url}/TaskFlow/usp/task", json=payload).json()
        assert r["code"] == 0
        assert r["data"]["sourceTaskId"] == "BIZ-1"
        tid = r["data"]["id"]
        rp = r["data"]["releasePoints"]
        assert len(rp) == 1 and rp[0]["kind"] == "postcondition"

        # 业务单号 id 幂等：重复创建返回已有任务
        r2 = httpx.post(f"{mock.base_url}/TaskFlow/usp/task", json=payload).json()
        assert r2["code"] == 0 and r2["data"]["id"] == tid
        assert len(mock.tasks) == 1

        # 查询过滤 sourceTaskId
        q = httpx.get(f"{mock.base_url}/TaskFlow/usp/tasks", params={"sourceTaskId": "BIZ-1"}).json()
        assert q["code"] == 0 and len(q["data"]) == 1
        assert q["data"][0]["id"] == tid

        # 放行：正确 kind 成功、错误 kind 返回 110413
        rel = httpx.post(f"{mock.base_url}/TaskFlow/usp/task/release", json={
            "taskId": tid, "releasePointId": rp[0]["id"], "kind": "postcondition",
        }).json()
        assert rel["code"] == 0 and rel["data"]["ok"] is True
        bad = httpx.post(f"{mock.base_url}/TaskFlow/usp/task/release", json={
            "taskId": tid, "releasePointId": rp[0]["id"], "kind": "precondition",
        }).json()
        assert bad["code"] == 110413

        # 取消批量：非数字返回 110402；正常取消后任务状态 CANCELLED
        bad_cancel = httpx.post(f"{mock.base_url}/TaskFlow/usp/task/cancel/batch", json=["abc"]).json()
        assert bad_cancel["code"] == 110402
        ok_cancel = httpx.post(f"{mock.base_url}/TaskFlow/usp/task/cancel/batch", json=[tid]).json()
        assert ok_cancel["code"] == 0 and ok_cancel["data"] is True
        q2 = httpx.get(f"{mock.base_url}/TaskFlow/usp/tasks", params={"taskId": tid}).json()
        assert q2["data"][0]["status"] == "CANCELLED"

        # 重置库区扫描标志
        rs = httpx.post(f"{mock.base_url}/TaskFlow/areaTemplateBindings/resetScan", json={"areaId": "AREA_1"}).json()
        assert rs["code"] == 0 and rs["data"]["updatedCount"] == 0

        # 编排版机器人查询：精简字段 + 字符串 paused
        rb = httpx.get(f"{mock.base_url}/TaskFlow/usp/robots", params={"connectionState": "ONLINE"}).json()
        assert rb["code"] == 0 and rb["data"][0]["paused"] == "false"
        assert "battery" not in rb["data"][0]

        # 未登记路径仍 404
        assert httpx.get(f"{mock.base_url}/TaskFlow/usp/nope").status_code == 404
