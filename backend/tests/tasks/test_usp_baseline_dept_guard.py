"""USP 入基线和选具体版本与产品访问权限一致。"""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.usp_access import (
    is_usp_baseline_ticket,
    is_usp_product_project,
)
from app.models.task import TaskPriority, TaskStatus, TaskStep, TaskType
from app.modules.admin.api.kb_scope import KB_DEPT_ID
from app.modules.tasks.api import task as task_mod
from app.modules.tasks.api.task import router, get_db
from app.modules.tasks.models.ticket import Ticket
from app.modules.tasks.schemas.ticket import TicketCreate
from app.modules.tasks.services import ticket_service as ticket_service_mod
from app.modules.tasks.services.ticket_service import TicketService

DEPT_USER = {
    "id": "u1", "username": "u1", "name": "本部门用户",
    "department_id": "old-dept", "department": "旧部门",
    "permissions": ["backend:tasks:operate"], "roles": {},
}
OTHER_USER = {
    "id": "u2", "username": "u2", "name": "外部门用户",
    "department_id": KB_DEPT_ID, "department": "规划研究院", "usp_product_visible": True,
    "permissions": ["backend:tasks:operate"], "roles": {},
}


def _draft(**over):
    data = dict(
        id=1001, title="跨楼层充电不生效", description="二楼不动",
        task_type=TaskType.BUG, priority=TaskPriority.MEDIUM,
        status=TaskStatus.DRAFT, created_by="u2", assigned_to=None,
        customer=None, team=None, project_name="USP产品", project_id="000",
        metadata_info={"quick_intake": True, "usp_version_pending": True},
        attachments=[], created_at=None, updated_at=None,
        expected_delivery_date=None, resolved_at=None, closed_at=None,
        deadline_at=None, curr_step_id=None, curr_step_name=None,
        curr_step_endtime=None, reply_count=0, view_count=0, comments=[],
    )
    data.update(over)
    return SimpleNamespace(**data)


@pytest.fixture(autouse=True)
def configure_reference_account(monkeypatch):
    monkeypatch.setattr(settings, 'USP_ORG_REFERENCE_USER_ID', 'anchor')


@contextmanager
def _make_client(user, *, override=None, status='active', username=None):
    app = FastAPI()
    app.include_router(router, prefix="/api/tasks")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE companies (id VARCHAR(64) PRIMARY KEY, status VARCHAR(16))"))
        connection.execute(text("CREATE TABLE departments (id VARCHAR(64) PRIMARY KEY, name VARCHAR(128), company_id VARCHAR(64), status VARCHAR(16))"))
        connection.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, username VARCHAR(64), status VARCHAR(16), company_id VARCHAR(64), department_id VARCHAR(64), usp_product_visible BOOLEAN)"))
        connection.execute(text("INSERT INTO companies VALUES ('company-a','approved'), ('company-b','approved')"))
        connection.execute(text("INSERT INTO departments VALUES ('migrated','规划研究院','company-a','approved'), ('same-name','规划研究院','company-b','approved')"))
        connection.execute(text("INSERT INTO users VALUES ('anchor','wechat_test','active','company-a','migrated',NULL), ('u1','u1','active','company-a','migrated',NULL), ('u2','u2','active','company-b','same-name',NULL)"))
        connection.execute(text("UPDATE users SET usp_product_visible=:override, status=:status, username=:username WHERE id=:id"),
                           {'override': override, 'status': status, 'username': username or user['username'], 'id': user['id']})
    async def override_db():
        with Session(engine) as session:
            db = MagicMock()
            db.execute = AsyncMock(side_effect=session.execute)
            db.scalar = AsyncMock(side_effect=session.scalar)
            db.commit = AsyncMock()
            db.refresh = AsyncMock()
            db.add = MagicMock()
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[task_mod.get_current_active_user_from_token] = lambda: user
    app.dependency_overrides[task_mod.raw_access_guard] = lambda: None
    try:
        with TestClient(app) as client:
            yield client
    finally:
        engine.dispose()


def test_usp_baseline_helpers():
    assert is_usp_product_project("USP产品")
    assert is_usp_product_project(None, "000")
    assert not is_usp_product_project("客户A", "1")
    assert is_usp_baseline_ticket("USP产品", "000", "requirement")
    assert is_usp_baseline_ticket("USP产品", "000", TaskType.FIX)
    assert not is_usp_baseline_ticket("USP产品", "000", "feature")
    assert not is_usp_baseline_ticket("USP产品", "000", "bug")
    assert not is_usp_baseline_ticket("客户A", "1", "requirement")


def test_non_dept_cannot_save_baseline_draft_types(monkeypatch):
    ticket = _draft(task_type=TaskType.BUG)
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    with _make_client(OTHER_USER) as client:
        for t in ("requirement", "fix"):
            resp = client.put("/api/tasks/1001/draft", json={"type": t})
            assert resp.status_code == 403, resp.text
            assert "产品访问权限" in resp.json()["detail"]
            assert ticket.task_type == TaskType.BUG  # 未被改
            assert "usp_version_pending" in ticket.metadata_info


def test_dept_can_save_baseline_draft_types(monkeypatch):
    ticket = _draft(task_type=TaskType.BUG)
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    with _make_client(DEPT_USER) as client:
        resp = client.put("/api/tasks/1001/draft", json={"type": "requirement"})
        assert resp.status_code == 200, resp.text
        assert ticket.task_type == TaskType.REQUIREMENT


def test_non_dept_cannot_submit_baseline_draft(monkeypatch):
    ticket = _draft(task_type=TaskType.REQUIREMENT, description="希望支持夜间模式",
                    metadata_info={"quick_intake": True, "draft_assigned_to": "u9"})
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    with _make_client(OTHER_USER) as client:
        resp = client.post("/api/tasks/1001/submit-draft")
    assert resp.status_code == 403
    assert "产品访问权限" in resp.json()["detail"]
    assert ticket.status == TaskStatus.DRAFT


def test_non_dept_still_submits_normal_usp_draft(monkeypatch):
    ticket = _draft(task_type=TaskType.FEATURE, description="希望支持夜间模式",
                    metadata_info={"quick_intake": True, "draft_assigned_to": "u9"})
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(task_mod, "to_user_id", lambda raw: raw)
    monkeypatch.setattr(task_mod.NotificationUtils, "send_ticket_create_notification", AsyncMock())
    with _make_client(OTHER_USER) as client:
        resp = client.post("/api/tasks/1001/submit-draft")
    assert resp.status_code == 200, resp.text
    assert ticket.status == TaskStatus.NEW


def test_non_dept_cannot_create_usp_baseline_ticket():
    with _make_client(OTHER_USER) as client:
        resp = client.post("/api/tasks/", json={
            "title": "usptest", "description": "x", "ticket_type": "requirement",
            "project_name": "USP产品", "project_id": "000",
        })
    assert resp.status_code == 403
    assert "产品访问权限" in resp.json()["detail"]


def test_create_usp_ticket_with_concrete_version_requires_product_access(monkeypatch):
    create = AsyncMock(side_effect=RuntimeError('should not create an unauthorized ticket'))
    monkeypatch.setattr(TicketService, 'create_ticket', create)
    with _make_client(OTHER_USER) as client:
        resp = client.post('/api/tasks/', json={
            'title': 'usptest', 'description': 'x', 'ticket_type': 'bug', 'project_id': '000',
            'metadata_info': {'usp_version': {'id': '2.11.1', 'semver': '2.11.1'}},
        })
    assert resp.status_code == 403, resp.text
    assert '版本待定' in resp.json()['detail']
    create.assert_not_awaited()


def test_non_dept_cannot_convert_usp_ticket_to_baseline(monkeypatch):
    ticket = SimpleNamespace(
        id=1001, title="t", description="d", task_type=TaskType.BUG,
        status=TaskStatus.NEW, created_by="u2", assigned_to="u2",
        project_name="USP产品", project_id="000", metadata_info={},
    )
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(task_mod, "get_ticket_roles", AsyncMock(return_value=SimpleNamespace(
        is_related=True, is_creator=True, is_assignee=True, can_close=True)))
    with _make_client(OTHER_USER) as client:
        resp = client.put("/api/tasks/1001", json={"ticket_type": "fix"})
    assert resp.status_code == 403
    assert "产品访问权限" in resp.json()["detail"]


def test_non_dept_cannot_set_or_submit_concrete_usp_version(monkeypatch):
    """没有产品访问权限时，草稿保存和提交不能挂具体 USP 版本。"""
    ticket = _draft(task_type=TaskType.FEATURE, description="希望支持夜间模式",
                    metadata_info={"quick_intake": True, "usp_version_pending": True,
                                   "draft_assigned_to": "u9"})
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    with _make_client(OTHER_USER) as client:
        resp = client.put("/api/tasks/1001/draft", json={
            "usp_version": {"id": "2.11.1", "semver": "2.11.1"},
            "usp_version_pending": False,
        })
        assert resp.status_code == 403, resp.text
        assert "版本待定" in resp.json()["detail"]
        assert "usp_version" not in ticket.metadata_info
        assert ticket.metadata_info["usp_version_pending"] is True

        # 历史遗留的具体版本草稿在正式提交时同样拦截
        ticket.metadata_info = {
            "quick_intake": True, "draft_assigned_to": "u9",
            "usp_version": {"id": "2.11.1", "semver": "2.11.1"},
        }
        resp2 = client.post("/api/tasks/1001/submit-draft")
        assert resp2.status_code == 403, resp2.text
        assert ticket.status == TaskStatus.DRAFT


@pytest.mark.parametrize(('actor', 'override', 'status', 'username', 'expected'), [
    (OTHER_USER, True, 'active', None, 200),
    (DEPT_USER, False, 'active', None, 403),
    (DEPT_USER, True, 'inactive', None, 403),
    (OTHER_USER, None, 'active', 'admin', 200),
])
def test_draft_and_submit_use_persisted_product_access(monkeypatch, actor, override, status, username, expected):
    ticket = _draft(created_by=actor['id'], task_type=TaskType.FEATURE, description='希望支持夜间模式',
                    metadata_info={'quick_intake': True, 'draft_assigned_to': 'u9', 'usp_version_pending': True})
    monkeypatch.setattr(TicketService, 'get_ticket_by_id', AsyncMock(return_value=ticket))
    monkeypatch.setattr(task_mod, 'to_user_id', lambda raw: raw)
    monkeypatch.setattr(task_mod.NotificationUtils, 'send_ticket_create_notification', AsyncMock())
    version = {'id': '2.11.1', 'semver': '2.11.1'}
    with _make_client(actor, override=override, status=status, username=username) as client:
        saved = client.put('/api/tasks/1001/draft', json={'type': 'requirement', 'usp_version': version})
        assert saved.status_code == expected, saved.text
        if expected == 403:
            assert ticket.task_type == TaskType.FEATURE
            assert 'usp_version' not in ticket.metadata_info
            ticket.task_type = TaskType.REQUIREMENT
            ticket.metadata_info['usp_version'] = version
        else:
            assert ticket.task_type == TaskType.REQUIREMENT
            assert ticket.metadata_info['usp_version'] == version
        submitted = client.post('/api/tasks/1001/submit-draft')
        assert submitted.status_code == expected, submitted.text
        assert ticket.status == (TaskStatus.NEW if expected == 200 else TaskStatus.DRAFT)


class _StubResult:
    def __init__(self, value=None):
        self._value = value

    def unique(self):
        return self

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value


class _StubBegin:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        if self._db.in_transaction():
            raise InvalidRequestError("A transaction is already begun on this Session.")
        self._db._tx_active = True
        self._db.begin_calls += 1
        return self._db

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is None:
            await self._db.commit()
        else:
            await self._db.rollback()
        return False


class _AutobeginSession:
    """最小异步会话替身：查询触发 autobegin，已有事务时 begin() 抛 SQLAlchemy 原生错误。"""

    def __init__(self):
        self._tx_active = False
        self.begin_calls = 0
        self.commits = 0
        self.rollbacks = 0
        self._ticket = None

    def in_transaction(self):
        return self._tx_active

    def begin(self):
        return _StubBegin(self)

    async def execute(self, stmt, *args, **kwargs):
        self._tx_active = True
        desc = getattr(stmt, "column_descriptions", None) or []
        entity = desc[0].get("entity") if desc else None
        return _StubResult(self._ticket if entity is Ticket else None)

    async def flush(self):
        return None

    def add(self, obj):
        if isinstance(obj, Ticket):
            obj.id = 1001
            self._ticket = obj

    async def commit(self):
        self.commits += 1
        self._tx_active = False

    async def rollback(self):
        self.rollbacks += 1
        self._tx_active = False


def _patch_create_ticket_deps(monkeypatch):
    monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={"u1": "用户一", "u2": "处理人"}))
    monkeypatch.setattr(ticket_service_mod, "project_default_participants", lambda *a, **k: [])
    monkeypatch.setattr(ticket_service_mod, "fetch_default_participants_standalone", lambda *a, **k: {})
    monkeypatch.setattr(ticket_service_mod.NotificationUtils, "send_ticket_create_notification", AsyncMock())


def _usp_requirement_payload():
    return TicketCreate(
        title="去掉USP上的更多按钮",
        description="创建子任务事务回归",
        ticket_type=TaskType.REQUIREMENT,
        priority=TaskPriority.MEDIUM,
        assigned_to="u2",
        project_name="USP产品",
        project_id="000",
    )


@pytest.mark.asyncio
async def test_create_usp_requirement_ticket_after_permission_read(monkeypatch):
    """前置权限校验的只读查询触发 autobegin 后，创建 USP 需求单不应因重复 begin 失败。"""
    _patch_create_ticket_deps(monkeypatch)
    db = _AutobeginSession()
    await db.execute(select(TaskStep).limit(1))  # 模拟 can_submit_usp_baseline 的只读查询
    assert db.in_transaction()

    ticket = await TicketService.create_ticket(db, _usp_requirement_payload(), "u1", {})

    assert ticket.id == 1001
    assert db.begin_calls == 0
    assert db.commits == 1
    assert db.rollbacks == 0


@pytest.mark.asyncio
async def test_create_ticket_without_active_transaction_keeps_begin(monkeypatch):
    """会话尚无事务时仍走 db.begin() 原路径。"""
    _patch_create_ticket_deps(monkeypatch)
    db = _AutobeginSession()

    ticket = await TicketService.create_ticket(db, _usp_requirement_payload(), "u1", {})

    assert ticket.id == 1001
    assert db.begin_calls == 1
    assert db.commits == 1
    assert db.rollbacks == 0
