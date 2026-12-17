import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.task import RelationType, Task, TaskRelation, TaskStatus, TaskType
from app.models.usp_feature import (
    UspFeature,
    UspFeatureCandidate,
    UspFeatureChange,
    UspFeatureChangeFeature,
    UspFeatureChangeSource,
    UspFeatureReview,
)
from app.models.usp_release_workbench import UspReleaseSourceItem
from app.modules.admin.api import usp_features
from app.modules.admin.services import usp_feature_catalog as store


TABLES = [
    Task.__table__,
    TaskRelation.__table__,
    UspFeature.__table__,
    UspFeatureChange.__table__,
    UspFeatureChangeFeature.__table__,
    UspFeatureChangeSource.__table__,
    UspFeatureReview.__table__,
    UspFeatureCandidate.__table__,
    UspReleaseSourceItem.__table__,
]


@pytest.fixture
def database():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for table in TABLES:
        table.create(engine, checkfirst=True)
    with Session(engine) as session:
        yield session, engine
    engine.dispose()


def add_task(session, task_id, *, task_type=TaskType.REQUIREMENT, status=TaskStatus.RESOLVED, title=None, metadata=None):
    session.add(Task(
        id=task_id, title=title or f"Task {task_id}", description="desc",
        task_type=task_type, status=status, metadata_info=metadata or {},
        created_by="alice", assigned_to="bob", customer="cus",
    ))
    session.commit()


def link_tasks(session, release_id, task_ids):
    for index, task_id in enumerate(task_ids, 1):
        session.add(TaskRelation(id=release_id * 100 + index, source_task_id=release_id, target_task_id=task_id, relation_type=RelationType.PREDECESSOR))
    session.commit()


def add_change(session, change_id, status, *, related=()):
    return store.add_change(session, {
        "change_id": change_id, "version_id": "2.11.1", "change_type": "修复", "feature_id": "FLOW-1",
        "summary": "恢复后同步状态", "review_note": "", "related_feature_ids": list(related),
    }, [{"source_type": "bug", "source_id": "2382", "original_status": status, "source_title": "状态回写"}])


def test_catalog_changes_sources_and_review(database):
    db, _engine = database
    store.save_feature(db, "FLOW-1", {"platform": "流程编排", "name": "状态回写", "scope": "任务状态", "implementation_evidence": "手册"}, create=True)
    store.save_feature(db, "FLOW-1", {"platform": "流程编排", "name": "状态同步", "scope": "任务状态"}, create=False)
    store.save_feature(db, "MAP-1", {"platform": "地图", "name": "地图预处理", "scope": "", "implementation_evidence": "手册"}, create=True)
    add_change(db, "change-1", "已修复", related=["MAP-1"])

    before = {item["feature_id"]: item for item in store.catalog(db)}
    assert before["FLOW-1"]["name"] == "状态同步"
    assert before["MAP-1"]["changes"][0]["role"] == "related"
    assert not before["FLOW-1"]["changes"][0]["confirmed"]
    assert before["FLOW-1"]["changes"][0]["can_approve"]
    assert before["FLOW-1"]["changes"][0]["sources"][0]["source_id"] == "2382"

    store.review_change(db, "change-1", "approved", "reviewer-1", "复核过来源")
    after = {item["feature_id"]: item for item in store.catalog(db)}
    change = after["FLOW-1"]["changes"][0]
    assert change["confirmed"]
    assert change["review"]["reviewer"] == "reviewer-1"
    assert after["FLOW-1"]["first_release_version"] is None
    with pytest.raises(HTTPException) as conflict:
        store.review_change(db, "change-1", "rejected", "reviewer-2", "")
    assert conflict.value.status_code == 409

    reuse = store.release_context(db, "2.11.1")
    assert {item["feature_id"] for item in reuse} == {"FLOW-1", "MAP-1"}
    assert all(not item["changes"] for item in reuse)
    assert all(item["changes"] for item in store.release_context(db, "2.11.2"))


@pytest.mark.parametrize("status", ["计划中", "待处理", "开发中", "测试中", "测试通过"])
def test_unfinished_sources_cannot_be_approved(database, status):
    db, _engine = database
    store.save_feature(db, "FLOW-1", {"platform": "流程编排", "name": "状态回写", "scope": "", "implementation_evidence": "手册"}, create=True)
    add_change(db, "change-2", status)
    with pytest.raises(HTTPException) as blocked:
        store.review_change(db, "change-2", "approved", "reviewer-1", "")
    assert blocked.value.status_code == 422
    store.review_change(db, "change-2", "rejected", "reviewer-1", "等待发布证据")
    change = store.catalog(db)[0]["changes"][0]
    assert not change["confirmed"]
    assert not change["can_approve"]
    assert change["review"]["decision"] == "rejected"


def test_candidates_flow_from_version_ticket(database):
    db, _engine = database
    store.save_feature(db, "FLOW-1", {"platform": "流程编排", "name": "状态回写", "scope": "", "implementation_evidence": "手册"}, create=True)
    add_task(db, 900, task_type=TaskType.RELEASE, status=TaskStatus.IN_PROGRESS, metadata={"release_version": "v2.11.2"})
    add_task(db, 101, task_type=TaskType.REQUIREMENT, status=TaskStatus.RESOLVED, title="完成状态同步")
    add_task(db, 102, task_type=TaskType.BUG, status=TaskStatus.IN_PROGRESS, title="未完成修复")
    add_task(db, 103, task_type=TaskType.BUG, status=TaskStatus.CLOSED, title="回调响应码")
    link_tasks(db, 900, [101, 102, 103])

    result = store.sync_candidates(db, "2.11.2", commit=True)
    assert result == {"version_id": "2.11.2", "created": 2, "skipped": 0}
    assert store.sync_candidates(db, "2.11.2", commit=True)["created"] == 0
    pending = store.list_candidates(db, "2.11.2")["items"]
    assert {item["source_id"] for item in pending} == {"101", "103"}

    requirement = next(item for item in pending if item["source_id"] == "101")
    assigned = store.assign_candidate(db, requirement["id"], {
        "feature_id": "FLOW-1", "related_feature_ids": [], "change_type": "增强",
        "summary": "完成状态同步", "review_note": "",
    }, {"username": "maintainer"})
    assert assigned["feature_id"] == "FLOW-1"
    assert {item["source_id"] for item in store.list_candidates(db, "2.11.2")["items"] if item["status"] == "pending"} == {"103"}

    bug = next(item for item in store.list_candidates(db, "2.11.2")["items"] if item["source_id"] == "103")
    created = store.create_feature_from_candidate(db, bug["id"], {
        "feature_id": "FLW-9", "platform": "流程编排", "name": "回调响应码", "scope": "展示响应码",
        "implementation_evidence": "v2.11.2 验收", "summary": "新增回调响应码",
    }, {"username": "maintainer"})
    assert created["feature_id"] == "FLW-9"
    assert "FLW-9" not in {item["feature_id"] for item in store.catalog(db)}

    store.review_change(db, created["change_id"], "approved", "reviewer-1", "")
    catalog = {item["feature_id"]: item for item in store.catalog(db)}
    assert catalog["FLW-9"]["first_release_version"] == "2.11.2"
    change = catalog["FLW-9"]["changes"][0]
    assert change["change_type"] == "新增" and change["confirmed"]
    assert change["sources"][0]["source_id"] == "103"


def test_candidates_fall_back_to_release_source_items(database):
    db, _engine = database
    db.add(UspReleaseSourceItem(
        product="usp", version_id="2.11.1", source_type="bug", source_id="2382",
        source_title="修复进度展示", source_status="已修复", platform_name="地图平台",
    ))
    db.commit()
    assert store.sync_candidates(db, "2.11.1", commit=True)["created"] == 1
    item = store.list_candidates(db, "2.11.1")["items"][0]
    assert item["source_title"] == "修复进度展示"
    assert item["source_status"] == "已修复"


def test_feature_api_permission_and_persistence(database):
    db, engine = database

    def database_session():
        with Session(engine) as session:
            yield session

    app = FastAPI()
    app.include_router(usp_features.router)
    actor = {"id": "reviewer-1", "username": "reviewer-1", "permissions": []}
    app.dependency_overrides[usp_features.require_usp_access] = lambda: actor
    app.dependency_overrides[usp_features.get_db] = database_session
    client = TestClient(app)
    url = "/usp/features"

    feature = {"feature_id": "MAP-1", "platform": "地图", "name": "预处理", "scope": ""}
    assert client.get(url).json()["can_edit"] is False
    assert client.post(url, json=feature).status_code == 403

    actor["permissions"] = ["*"]
    assert client.post(url, json=feature).status_code == 422
    feature["implementation_evidence"] = "已验收，见 v2.11.1"
    assert client.post(url, json=feature).status_code == 201
    assert client.post(url, json={
        "feature_id": "FLOW-1", "platform": "流程编排", "name": "状态回写", "scope": "",
        "implementation_evidence": "手册 §11.3",
    }).status_code == 201
    assert client.patch(url + "/FLOW-1", json={
        "platform": "流程编排", "name": "状态回写", "scope": "任务状态", "implementation_evidence": "手册 §11.3",
    }).status_code == 200

    with Session(engine) as session:
        session.add(UspReleaseSourceItem(
            product="usp", version_id="2.11.1", source_type="bug", source_id="2382",
            source_title="修复进度展示", source_status="已修复", platform_name="地图平台",
        ))
        session.commit()
    sources = client.get(url + "/sources", params={"version_id": "2.11.1"}).json()["items"]
    assert sources[0]["id"] == "bug:2382"
    change = client.post(url + "/changes", json={
        "feature_id": "MAP-1", "related_feature_ids": ["FLOW-1"], "version_id": "2.11.1",
        "change_type": "修复", "summary": "修复进度展示", "source_ids": ["bug:2382"],
    })
    assert change.status_code == 201
    change_id = change.json()["change_id"]
    assert client.post(url + "/changes", json={
        "feature_id": "MAP-1", "version_id": "2.11.1", "change_type": "修复",
        "summary": "无来源", "source_ids": ["bug:9999"],
    }).status_code == 422

    actor["permissions"] = []
    assert all(not item["changes"] for item in client.get(url).json()["items"])
    endpoint = f"{url}/changes/{change_id}/review"
    assert client.post(endpoint, json={"decision": "approved"}).status_code == 403
    actor["permissions"] = ["*"]
    assert client.post(endpoint, json={"decision": "approved"}).status_code == 200
    actor["permissions"] = []
    result = client.get(url).json()
    assert all(item["changes"][0]["confirmed"] for item in result["items"] if item["changes"])


def test_candidate_api_sync_and_actions(database):
    db, engine = database
    store.save_feature(db, "FLOW-1", {"platform": "流程编排", "name": "状态回写", "scope": "", "implementation_evidence": "手册"}, create=True)
    add_task(db, 900, task_type=TaskType.RELEASE, status=TaskStatus.IN_PROGRESS, metadata={"release_version": "2.11.2"})
    add_task(db, 101, task_type=TaskType.REQUIREMENT, status=TaskStatus.RESOLVED, title="完成状态同步")
    link_tasks(db, 900, [101])

    def database_session():
        with Session(engine) as session:
            yield session

    app = FastAPI()
    app.include_router(usp_features.router)
    actor = {"id": "editor", "username": "editor", "permissions": ["frontend:kb:write"]}
    app.dependency_overrides[usp_features.require_usp_access] = lambda: actor
    app.dependency_overrides[usp_features.get_db] = database_session
    client = TestClient(app)

    synced = client.post("/usp/features/candidates/sync", json={"version_id": "2.11.2"})
    assert synced.status_code == 200 and synced.json()["created"] == 1
    listed = client.get("/usp/features/candidates", params={"version_id": "2.11.2"}).json()
    candidate = listed["items"][0]
    assert candidate["status"] == "pending" and candidate["source_title"] == "完成状态同步"
    assigned = client.post(f"/usp/features/candidates/{candidate['id']}/assign", json={
        "feature_id": "FLOW-1", "change_type": "增强", "summary": "完成状态同步",
    })
    assert assigned.status_code == 200 and assigned.json()["change_id"]
    assert client.post(f"/usp/features/candidates/{candidate['id']}/ignore", json={}).status_code == 409
