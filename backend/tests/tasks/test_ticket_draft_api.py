"""快速提单草稿 API（ORS-1332）：PUT /{id}/draft、POST /{id}/submit-draft。

隔离 MySQL：TicketService.get_ticket_by_id / 通知 / 操作日志 / WS 全部 mock。
"""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.task import TaskPriority, TaskStatus, TaskType
from app.modules.tasks.api import task as task_mod
from app.modules.tasks.api.task import router, get_db
from app.modules.tasks.services.ticket_service import TicketService

USER = {
    "id": "u1", "username": "u1", "name": "创建人",
    "department_id": "34555bff-3321-4628-9a21-31d3beb5a0d0",
    "department": "智能规划研究院",
    "permissions": ["backend:tasks:operate"], "roles": {},
}


def _draft(**over):
    data = dict(
        id=1001, title="跨楼层充电不生效", description="二楼不动",
        task_type=TaskType.BUG, priority=TaskPriority.MEDIUM,
        status=TaskStatus.DRAFT, created_by="u1", assigned_to=None,
        customer=None, team=None, project_name="USP产品", project_id="000",
        metadata_info={
            "quick_intake": True,
            "usp_version_pending": True,
            "steps_to_reproduce": "点编辑",
            "expected_result": "正常",
            "actual_result": "卡住",
            "severity": "一般", "frequency": "必现",
        },
        attachments=[], created_at=None, updated_at=None,
        expected_delivery_date=None,
        resolved_at=None, closed_at=None, deadline_at=None,
        curr_step_id=None, curr_step_name=None, curr_step_endtime=None,
        reply_count=0, view_count=0, comments=[],
    )
    data.update(over)
    return SimpleNamespace(**data)


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api/tasks")

    async def override_db():
        db = MagicMock()
        db.execute = AsyncMock()
        db.commit = AsyncMock()
        db.refresh = AsyncMock()
        db.add = MagicMock()
        yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[task_mod.get_current_active_user_from_token] = lambda: USER
    # 绕过路由级 raw_access_guard（它内部直接调用鉴权函数，override 不到）
    app.dependency_overrides[task_mod.raw_access_guard] = lambda: None
    # 本组只测获授权用户的草稿流程，产品权限正反例由 test_usp_baseline_dept_guard 覆盖。
    monkeypatch.setattr(task_mod, "can_submit_usp_baseline", AsyncMock(return_value=True))
    monkeypatch.setattr(task_mod, "ws_broadcast_task_updated", AsyncMock())
    monkeypatch.setattr(task_mod.OperationLogService, "log", AsyncMock())
    monkeypatch.setattr(task_mod.NotificationUtils, "send_ticket_create_notification", AsyncMock())
    # 本文件聚焦草稿字段/提交行为；USP 研发名单校验由 test_usp_baseline_dept_guard.py 覆盖。
    monkeypatch.setattr(task_mod, "can_submit_usp_ticket", AsyncMock(return_value=True))
    with TestClient(app) as c:
        yield c


def test_update_draft_fields_and_participants(client, monkeypatch):
    ticket = _draft()
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(task_mod, "to_user_id", lambda raw: raw)

    resp = client.put("/api/tasks/1001/draft", json={
        "title": "新标题",
        "priority": "高",
        "assigned_to": "u9",
        "participants": ["alice", "bob", "alice"],
        "steps_to_reproduce": "新步骤",
        "usp_version": {"id": "2.11.1", "semver": "2.11.1"},
        "usp_version_pending": False,
    })
    assert resp.status_code == 200, resp.text
    assert ticket.title == "新标题"
    assert ticket.priority == TaskPriority.HIGH
    assert ticket.assigned_to is None  # 草稿本身不写 assigned_to
    meta = ticket.metadata_info
    assert meta["draft_assigned_to"] == "u9"
    assert meta["steps_to_reproduce"] == "新步骤"
    assert meta["usp_version"] == {"id": "2.11.1", "semver": "2.11.1"}
    assert "usp_version_pending" not in meta


def test_update_draft_rejects_non_draft(client, monkeypatch):
    ticket = _draft(status=TaskStatus.NEW)
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    resp = client.put("/api/tasks/1001/draft", json={"title": "x"})
    assert resp.status_code == 400


def test_submit_draft_feature_requires_assignee(client, monkeypatch):
    ticket = _draft(task_type=TaskType.FEATURE, description="", metadata_info={
        "quick_intake": True, "draft_assigned_to": "",
    })
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    resp = client.post("/api/tasks/1001/submit-draft")
    assert resp.status_code == 400
    assert "需求" in resp.json()["detail"]


def test_submit_draft_with_assignee_keeps_new_and_notifies(client, monkeypatch):
    ticket = _draft(task_type=TaskType.FEATURE, description="希望支持夜间模式", metadata_info={
        "quick_intake": True, "draft_assigned_to": "u9",
    })
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(task_mod, "to_user_id", lambda raw: raw)
    notify = AsyncMock()
    monkeypatch.setattr(task_mod.NotificationUtils, "send_ticket_create_notification", notify)

    resp = client.post("/api/tasks/1001/submit-draft")
    assert resp.status_code == 200, resp.text
    # 与 AI 直提口径一致：已指派也保持 NEW，首次响应后才变处理中
    assert ticket.status == TaskStatus.NEW
    assert ticket.assigned_to == "u9"
    assert "draft_assigned_to" not in ticket.metadata_info
    notify.assert_awaited_once()


def test_submit_draft_bug_without_assignee_goes_new(client, monkeypatch):
    ticket = _draft()
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    publish = AsyncMock()
    monkeypatch.setattr(
        "app.modules.tasks.services.ticket_service._publish_new_ticket_to_assigner",
        publish,
    )
    resp = client.post("/api/tasks/1001/submit-draft")
    assert resp.status_code == 200, resp.text
    assert ticket.status == TaskStatus.NEW
    assert ticket.assigned_to is None
    publish.assert_awaited_once_with(1001)


def test_submit_draft_bug_requires_reproduce_fields(client, monkeypatch):
    ticket = _draft(metadata_info={"quick_intake": True})
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    resp = client.post("/api/tasks/1001/submit-draft")
    assert resp.status_code == 400


def test_update_draft_accepts_fix_requirement_and_cleans_other_type_fields(client, monkeypatch):
    ticket = _draft()
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(task_mod, "to_user_id", lambda raw: raw)

    # Bug → 需求：bug 专属字段清掉，quick/版本元数据保留
    resp = client.put("/api/tasks/1001/draft", json={
        "type": "feature", "description": "希望支持夜间模式",
        "assigned_to": "u9",
    })
    assert resp.status_code == 200, resp.text
    assert ticket.task_type == TaskType.FEATURE
    meta = ticket.metadata_info
    for k in ("steps_to_reproduce", "expected_result", "actual_result", "severity", "frequency"):
        assert k not in meta
    assert meta["quick_intake"] is True
    assert meta["usp_version_pending"] is True

    # 需求 → 入基线 requirement；再切回 fix 也要被接受
    resp = client.put("/api/tasks/1001/draft", json={"type": "requirement"})
    assert resp.status_code == 200, resp.text
    assert ticket.task_type == TaskType.REQUIREMENT
    resp = client.put("/api/tasks/1001/draft", json={"type": "fix"})
    assert resp.status_code == 200, resp.text
    assert ticket.task_type == TaskType.FIX


def test_update_draft_expected_delivery_date_set_and_clear(client, monkeypatch):
    ticket = _draft(task_type=TaskType.FEATURE, description="d", metadata_info={
        "quick_intake": True, "usp_version_pending": True, "draft_assigned_to": "u9",
    })
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(task_mod, "to_user_id", lambda raw: raw)

    resp = client.put("/api/tasks/1001/draft", json={"expected_delivery_date": "2026-12-31"})
    assert resp.status_code == 200, resp.text
    assert ticket.expected_delivery_date == datetime(2026, 12, 31, 0, 0)

    resp = client.put("/api/tasks/1001/draft", json={"expected_delivery_date": ""})
    assert resp.status_code == 200, resp.text
    assert ticket.expected_delivery_date is None


def test_submit_draft_preserves_quick_metadata_and_heals_usp_flag(client, monkeypatch):
    ticket = _draft(
        task_type=TaskType.FEATURE, description="希望支持夜间模式",
        metadata_info={
            "usp_version": {"id": "usp_v2111", "semver": "v2.11.1"},
            "draft_assigned_to": "u9",
            "steps_to_reproduce": "旧 bug 残留",
        },
    )
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(task_mod, "to_user_id", lambda raw: raw)
    monkeypatch.setattr(task_mod.NotificationUtils, "send_ticket_create_notification", AsyncMock())

    resp = client.post("/api/tasks/1001/submit-draft")
    assert resp.status_code == 200, resp.text
    meta = ticket.metadata_info
    # 历史草稿缺 quick_intake 时，USP产品 + 版本元数据自动补回，详情页仍走专属视图
    assert meta["quick_intake"] is True
    assert meta["usp_version"] == {"id": "usp_v2111", "semver": "v2.11.1"}
    assert ticket.status == TaskStatus.NEW


def test_submit_draft_requirement_requires_description_and_assignee(client, monkeypatch):
    ticket = _draft(
        task_type=TaskType.REQUIREMENT, description="",
        metadata_info={"quick_intake": True, "usp_version_pending": True,
                       "draft_assigned_to": "u9"},
    )
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    resp = client.post("/api/tasks/1001/submit-draft")
    assert resp.status_code == 400
    assert "需求" in resp.json()["detail"]
