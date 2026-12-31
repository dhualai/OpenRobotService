from plugin_agent.agent.catalog import Catalog
from plugin_agent.agent.mock_usp import MockUspServer
from plugin_agent.agent.smoke import run_smoke
from conftest import VALID_TRIGGER_CODE, VALID_TRIGGER_TEST


def test_smoke_passes_for_valid_plugin(make_plugin):
    root = make_plugin(plugin_id="trigger-ok", plugin_code=VALID_TRIGGER_CODE, test_code=VALID_TRIGGER_TEST)
    report = run_smoke(root, cycles=2, scenario="full_empty_trigger")
    assert report["ok"] is True, report
    assert len(report["tasks_created"]) == 1
    t = report["tasks_created"][0]
    assert t["nodes"] == [
        {"storageLocationId": "storage-01", "action": "pick"},
        {"storageLocationId": "storage-02", "action": "drop"},
    ]
    names = {c["name"]: c["ok"] for c in report["checks"]}
    assert names["no_duplicate_active_tasks"] and names["exactly_one_task_created"] and names["valid_transfer_task"]


def test_smoke_detects_duplicate_tasks(make_plugin):
    code = VALID_TRIGGER_CODE.replace(
        '        busy_sources, pairs = _active(self.client)\n        for src in sources:\n            if src in busy_sources:\n                continue\n',
        '        busy_sources, pairs = set(), set()\n        for src in sources:\n'
    )
    assert code != VALID_TRIGGER_CODE
    root = make_plugin(plugin_id="trigger-dup", plugin_code=code, test_code=VALID_TRIGGER_TEST)
    report = run_smoke(root, cycles=2, scenario="full_empty_trigger")
    assert report["ok"] is False
    checks = {c["name"]: c for c in report["checks"]}
    assert checks["no_duplicate_active_tasks"]["ok"] is False
    assert checks["exactly_one_task_created"]["ok"] is False


def test_smoke_detects_undocumented_endpoint(make_plugin):
    code = VALID_TRIGGER_CODE.replace(
        '    def run_once(self):\n',
        '    def run_once(self):\n        self.client.request("GET", "/api/unknown")\n',
    )
    root = make_plugin(plugin_id="trigger-unknown", plugin_code=code, test_code=VALID_TRIGGER_TEST)
    report = run_smoke(root, cycles=1)
    assert report["ok"] is False
    checks = {c["name"]: c for c in report["checks"]}
    assert checks["documented_endpoints_only"]["ok"] is False


def test_mock_usp_implements_documented_contract():
    import httpx

    cat = Catalog()
    with MockUspServer(scenario="full_empty_trigger", catalog=cat) as mock:
        r = httpx.post(f"{mock.base_url}/storagePlatform/storage/queryStorage",
                       json={"filters": {"field": "occupyState", "op": "eq", "value": "FULL"}})
        body = r.json()
        assert body["code"] == "0"
        assert [s["id"] for s in body["data"]] == ["storage-01"]

        r = httpx.post(f"{mock.base_url}/storagePlatform/storage/queryStorage", json={})
        assert len(r.json()["data"]) == 4

        bad = httpx.post(f"{mock.base_url}/api/wcs/task", json={"taskNodeList": []}).json()
        assert bad["code"] != "0"

        ok = httpx.post(f"{mock.base_url}/api/wcs/task", json={
            "taskNodeList": [{"storageLocationId": "storage-01", "action": "pick"},
                             {"storageLocationId": "storage-02", "action": "drop"}],
        }).json()
        assert ok["code"] == "0" and ok["data"]["status"] == "SCHEDULING"

        tasks = httpx.get(f"{mock.base_url}/api/tasks", params={"status": "SCHEDULING"}).json()
        assert len(tasks["data"]) == 1

        nf = httpx.get(f"{mock.base_url}/api/nope")
        assert nf.status_code == 404
