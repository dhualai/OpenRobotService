"""新建工单通知内部接口：知识补充单显示专属号 kb-n（1203 生产修复）。

背景：自动派单的补充单建单时没有受理人、不发新建通知；派到人后由 AI 派单服务
回调 POST /api/tasks/ticket-create-notification 补发。该路径原先未带 number_label，
接单人收到的是内部 ticket_id（1303/1305），而手动指定接单人的单子是 kb-n。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.tasks.api import task as task_api
from app.modules.tasks.services.ticket_service import TicketService


def _ticket(**over):
    data = dict(
        id=1305,
        title="补充知识：测试知识点",
        project_name="",
        created_by="c1",
        assigned_to="u1",
        deadline_at=None,
        metadata_info={"ticket_kind": "kb_supplement", "kb_no": 5,
                       "supplement_question_id": "q1"},
    )
    data.update(over)
    return SimpleNamespace(**data)


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(task_api.router, prefix="/api/tasks")

    async def override_db():
        yield MagicMock()

    app.dependency_overrides[task_api.get_db] = override_db
    app.dependency_overrides[task_api.verify_sync_api_key] = lambda: "test-key"
    c = TestClient(app)
    yield c
    c.close()


def _post(client, ticket):
    with patch.object(TicketService, "get_ticket_by_id", new=AsyncMock(return_value=ticket)), \
         patch.object(TicketService, "_get_user_map", new=AsyncMock(return_value={})), \
         patch.object(task_api.NotificationUtils, "send_ticket_create_notification",
                      new=AsyncMock(return_value={"code": 200})) as send:
        resp = client.post("/api/tasks/ticket-create-notification", json={"task_id": 1305})
    assert resp.status_code == 200, resp.text
    return send


def test_supplement_ticket_uses_kb_number(client):
    send = _post(client, _ticket())
    kwargs = send.await_args.kwargs
    assert kwargs["number_label"] == "kb-5"
    assert kwargs["project_name"] == "知识补充"
    # 链接仍指向真实工单 id（不需要改）
    assert kwargs["ticket_id"] == 1305


def test_normal_ticket_keeps_plain_number(client):
    send = _post(client, _ticket(metadata_info=None, project_name="某项目"))
    kwargs = send.await_args.kwargs
    assert kwargs["number_label"] is None
    assert kwargs["project_name"] == "某项目"


def test_string_metadata_is_supported(client):
    send = _post(client, _ticket(metadata_info='{"ticket_kind": "kb_supplement", "kb_no": 7}'))
    assert send.await_args.kwargs["number_label"] == "kb-7"
