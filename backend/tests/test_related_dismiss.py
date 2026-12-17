"""「与我相关」已读/移除：relatedDismissed 过滤 + dismiss/restore 接口。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import mysql

from app.modules.tasks.api import task as task_mod
from app.modules.tasks.api.task import router, get_db
from app.modules.tasks.schemas.ticket import TicketFilter, TicketFilterRequest
from app.modules.tasks.services.ticket_service import TicketService

USER = {"id": "u1", "username": "u1", "name": "创建人", "permissions": [], "roles": {}}


async def _compile(req: TicketFilterRequest) -> str:
    query = await TicketService._build_filter_query(req, current_username="u1")
    return str(query.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_related_dismissed_filter_excludes_marked_tasks():
    req = TicketFilterRequest(filters=[TicketFilter(field="relatedDismissed", op="eq", value=False)])
    sql = await _compile(req)
    assert "task_related_dismissals" in sql
    assert "not in" in sql.lower()


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api/tasks")

    async def override_db():
        db = MagicMock()
        db.execute = AsyncMock(return_value=MagicMock(first=lambda: None))
        db.commit = AsyncMock()
        db.refresh = AsyncMock()
        db.add = MagicMock()
        yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[task_mod.get_current_active_user_from_token] = lambda: USER
    app.dependency_overrides[task_mod.raw_access_guard] = lambda: None
    monkeypatch.setattr(task_mod.TicketService, "get_ticket_by_id", AsyncMock(
        return_value=SimpleNamespace(id=1543, status=MagicMock(value="new"))))
    with TestClient(app) as c:
        yield c


def test_dismiss_related_task_adds_record(client):
    resp = client.post("/api/tasks/1543/related-dismiss")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"task_id": 1543, "dismissed": True}


def test_restore_related_task_deletes_record(client):
    resp = client.request("DELETE", "/api/tasks/1543/related-dismiss")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"task_id": 1543, "dismissed": False}
