import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.modules.admin.api import usp_features
from app.modules.admin.services import usp_feature_catalog as store


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    path = tmp_path / "local-catalog.sqlite"
    monkeypatch.setattr(store, "PILOT_PATH", path)
    monkeypatch.setattr(store.settings, "APP_ENV", "dev")
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE features(feature_id TEXT PRIMARY KEY, platform TEXT, name TEXT, scope TEXT,
                first_release_version TEXT, UNIQUE(platform, name));
            CREATE TABLE feature_changes(change_id TEXT PRIMARY KEY, version_id TEXT, change_type TEXT,
                summary TEXT, review_note TEXT, approved_by TEXT);
            CREATE TABLE change_features(change_id TEXT REFERENCES feature_changes,
                feature_id TEXT REFERENCES features, role TEXT, PRIMARY KEY(change_id, feature_id));
            CREATE TABLE change_sources(change_id TEXT REFERENCES feature_changes, source_type TEXT,
                source_id TEXT, original_status TEXT, archive_file TEXT, PRIMARY KEY(change_id, source_type, source_id));
            CREATE VIEW release_memory AS SELECT change_id FROM feature_changes WHERE approved_by IS NOT NULL
                AND EXISTS (SELECT 1 FROM change_sources s WHERE s.change_id=feature_changes.change_id)
                AND NOT EXISTS (SELECT 1 FROM change_sources s WHERE s.change_id=feature_changes.change_id
                                AND s.original_status NOT IN ('已修复', '已发布'));
        """)
    store.save_feature("FLOW-1", {"platform": "流程编排", "name": "状态回写", "scope": "任务状态"}, create=True)


def add_change(change_id, status, *, related=()):
    store.add_change({
        "change_id": change_id, "version_id": "2.11.1", "change_type": "修复", "feature_id": "FLOW-1",
        "summary": "恢复后同步状态", "review_note": "", "related_feature_ids": list(related),
    }, [("bug", "2382", status, "历史 Release")])


def test_local_changes_keep_sources_and_review(pilot):
    store.save_feature("FLOW-1", {"platform": "流程编排", "name": "状态同步", "scope": "任务状态"}, create=False)
    store.save_feature("MAP-1", {"platform": "地图", "name": "地图预处理", "scope": ""}, create=True)
    add_change("change-1", "已修复", related=["MAP-1"])
    before = {item["feature_id"]: item for item in store.catalog()}
    assert before["FLOW-1"]["name"] == "状态同步"
    assert before["MAP-1"]["changes"][0]["role"] == "related"
    assert not before["FLOW-1"]["changes"][0]["confirmed"]

    store.review_change("change-1", "approved", "reviewer-1", "复核过来源")
    after = {item["feature_id"]: item for item in store.catalog()}
    change = after["FLOW-1"]["changes"][0]
    assert change["confirmed"]
    assert change["sources"][0]["source_id"] == "2382"
    assert change["review"]["reviewer"] == "reviewer-1"
    with pytest.raises(HTTPException) as conflict:
        store.review_change("change-1", "rejected", "reviewer-2", "")
    assert conflict.value.status_code == 409


@pytest.mark.parametrize("status", ["计划中", "待处理", "开发中", "测试中", "测试通过"])
def test_unfinished_sources_cannot_be_approved(pilot, status):
    add_change("change-2", status)
    with pytest.raises(HTTPException) as blocked:
        store.review_change("change-2", "approved", "reviewer-1", "")
    assert blocked.value.status_code == 422
    store.review_change("change-2", "rejected", "reviewer-1", "等待发布证据")
    change = store.catalog()[0]["changes"][0]
    assert not change["confirmed"]
    assert not change["can_approve"]
    assert change["review"]["decision"] == "rejected"


def test_feature_api_permission_and_persistence(pilot):
    app = FastAPI()
    app.include_router(usp_features.router)
    actor = {"id": "reviewer-1", "permissions": []}
    app.dependency_overrides[usp_features.require_usp_access] = lambda: actor
    row = SimpleNamespace(source_type="bug", source_id="2382", source_status="已修复", source_file="Release")
    app.dependency_overrides[usp_features.get_db] = lambda: SimpleNamespace(scalars=lambda _: iter([row]))
    client = TestClient(app)
    url = "/usp/features"
    feature = {"feature_id": "MAP-1", "platform": "地图", "name": "预处理", "scope": ""}
    assert client.get(url).json()["can_edit"] is False
    assert client.post(url, json=feature).status_code == 403
    actor["permissions"] = ["*"]
    assert client.get(url).json()["items"] == []
    assert client.post(url, json=feature).status_code == 422
    feature["implementation_evidence"] = "已验收，见 v2.11.1"
    assert client.post(url, json=feature).status_code == 201
    assert client.patch(url + "/FLOW-1", json={
        "platform": "流程编排", "name": "状态回写", "implementation_evidence": "手册 §11.3",
    }).status_code == 200
    change = client.post(url + "/changes", json={
        "feature_id": "MAP-1", "related_feature_ids": ["FLOW-1"], "version_id": "2.11.1",
        "change_type": "修复", "summary": "修复进度展示", "source_ids": [12],
    })
    assert change.status_code == 201
    change_id = change.json()["change_id"]
    actor["permissions"] = []
    assert all(not item["changes"] for item in client.get(url).json()["items"])
    endpoint = f"{url}/changes/{change_id}/review"
    assert client.post(endpoint, json={"decision": "approved"}).status_code == 403
    actor["permissions"] = ["*"]
    assert client.post(endpoint, json={"decision": "approved"}).status_code == 200
    actor["permissions"] = []
    result = client.get(url).json()
    assert all(item["changes"][0]["confirmed"] for item in result["items"])
