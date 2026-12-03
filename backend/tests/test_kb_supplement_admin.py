"""知识补充单管理员操作（1203）：撤回 / 改期。

被测（app/modules/admin/api/kb_supplement.py）：
  - POST /{qid}/revoke    工单关闭、知识点回 open、清空接单人/奖励
  - POST /{qid}/deadline  修改在途工单截止时间（未来 180 天内）
  - GET  /{qid}           详情返回 ticket_deadline_at

一律不连真库：conftest 已把 app.core.database 换成 MagicMock；这里 override get_db 与鉴权。
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.kb_supplement import KbSupplementQuestion
from app.modules.admin.api import kb_supplement as ks
from app.modules.tasks.models.ticket import TicketStatus

OPERATOR = {"id": "u-hu", "username": "hujn", "name": "胡健楠", "permissions": [], "roles": {}}
OTHER = {"id": "u-bob", "username": "bob", "name": "Bob", "permissions": [], "roles": {}}


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Res:
    def __init__(self, rows=None):
        self._rows = list(rows or [])

    def scalars(self):
        return _Scalars(self._rows)

    def all(self):
        return self._rows

    def scalar(self):
        return None


def _q(**over):
    data = dict(
        id="q1", week_date="20261203", env="prod", title="测试知识点",
        description="", qtype="其他", hit_count=1, status="ticketed",
        ticket_id=5, ticket_no=1, assignee_id="u-x", assignee_name="X",
        review_comment=None, reward_cents=500, pushed_at=None, updated_at=None,
    )
    data.update(over)
    return SimpleNamespace(**data)


def _ticket(**over):
    data = dict(id=5, status=TicketStatus.NEW, assigned_to=None,
                deadline_at=datetime(2026, 12, 10, 10, 0, 0))
    data.update(over)
    return SimpleNamespace(**data)


@pytest.fixture
def db():
    mock = MagicMock()
    mock.commit = AsyncMock()
    mock.execute = AsyncMock(return_value=_Res())
    mock.get = AsyncMock(return_value=None)
    return mock


@pytest.fixture
def make_client(db):
    clients = []

    def _make(user):
        app = FastAPI()
        app.include_router(ks.kb_supplement_router, prefix="/api/admin")

        async def override_db():
            yield db

        app.dependency_overrides[ks.get_db] = override_db
        app.dependency_overrides[ks.get_current_active_user_from_token] = lambda: user
        clients.append(TestClient(app))
        return clients[-1]

    yield _make
    for c in clients:
        c.close()


def test_revoke_operator(make_client, db):
    q = _q()
    db.get.return_value = q
    body = make_client(OPERATOR).post(
        "/api/admin/kb/supplement-questions/q1/revoke").json()
    assert body["code"] == 0
    assert q.status == "open"
    assert q.ticket_id is None and q.ticket_no is None
    assert q.assignee_id is None and q.assignee_name is None
    assert q.reward_cents == 0
    db.commit.assert_awaited()


def test_revoke_requires_operator(make_client):
    resp = make_client(OTHER).post("/api/admin/kb/supplement-questions/q1/revoke")
    assert resp.status_code == 403


def test_revoke_rejects_reviewing(make_client, db):
    db.get.return_value = _q(status="reviewing")
    resp = make_client(OPERATOR).post("/api/admin/kb/supplement-questions/q1/revoke")
    assert resp.status_code == 400


def test_revoke_without_ticket(make_client, db):
    db.get.return_value = _q(ticket_id=None, ticket_no=None)
    resp = make_client(OPERATOR).post("/api/admin/kb/supplement-questions/q1/revoke")
    assert resp.status_code == 400


def test_deadline_update(make_client, db):
    q, t = _q(), _ticket()

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    future = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
    body = make_client(OPERATOR).post(
        "/api/admin/kb/supplement-questions/q1/deadline",
        json={"deadline_at": future},
    ).json()
    assert body["code"] == 0
    assert t.deadline_at is not None
    db.commit.assert_awaited()


def test_deadline_rejects_past(make_client, db):
    db.get.return_value = _q()
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    resp = make_client(OPERATOR).post(
        "/api/admin/kb/supplement-questions/q1/deadline",
        json={"deadline_at": past},
    )
    assert resp.status_code == 400


def test_deadline_without_ticket(make_client, db):
    db.get.return_value = _q(ticket_id=None)
    payload = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    resp = make_client(OPERATOR).post(
        "/api/admin/kb/supplement-questions/q1/deadline",
        json={"deadline_at": payload},
    )
    assert resp.status_code == 400


def test_detail_returns_ticket_deadline(make_client, db):
    q, t = _q(), _ticket(deadline_at=datetime(2026, 12, 20, 8, 0, 0))

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    body = make_client(OPERATOR).get("/api/admin/kb/supplement-questions/q1").json()
    assert body["data"]["ticket_deadline_at"] == "2026-12-20T08:00:00"
