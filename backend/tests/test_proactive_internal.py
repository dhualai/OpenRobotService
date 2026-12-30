"""真实路由与内存 SQLite；不启动外部服务。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from app.core.config import settings
from app.models.task import Task, TaskComment, TaskStatus
from app.models.task_agent_reply_origin import TaskAgentReplyOrigin
from app.modules.tasks.api import proactive as api
from app.modules.tasks.services import proactive

URL = "/api/tasks/7/internal/proactive"
KEY = {"X-API-Key": "local-test-key"}
pytestmark = pytest.mark.asyncio


def database():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        for table in (Task.__table__, TaskComment.__table__, TaskAgentReplyOrigin.__table__):
            ddl = str(CreateTable(table).compile(engine)).replace("BIGINT", "INTEGER")
            connection.exec_driver_sql(ddl)
    return engine


@pytest.fixture
def local(monkeypatch):
    engine = database()
    with Session(engine) as db:
        db.add(Task(id=7, title="测试", description="描述", created_by="甲", metadata_info={"ai_summary": "旧私密摘要"}))
        db.add_all([TaskComment(id=1, task_id=7, created_by="甲", content="公开"),
                    TaskComment(id=2, task_id=7, created_by="乙", content="私密", is_public=False)])
        db.commit()

    async def get_db():
        with Session(engine, expire_on_commit=False) as db:
            async def run_sync(fn, *args):
                return fn(db, *args)
            yield SimpleNamespace(run_sync=run_sync, commit=AsyncMock(side_effect=db.commit),
                                  scalar=AsyncMock(side_effect=db.scalar), get=AsyncMock(side_effect=db.get))

    app = FastAPI()
    app.include_router(api.router, prefix="/api/tasks")
    app.dependency_overrides[api.get_db] = get_db
    monkeypatch.setattr(settings, "HELPDESK_SYNC_API_KEY", KEY["X-API-Key"])
    broadcast = AsyncMock()
    monkeypatch.setattr(api, "ws_broadcast_comment", broadcast)
    yield app, engine, broadcast
    engine.dispose()


async def test_auth_public_scope_and_atomic_publish(local):
    app, engine, broadcast = local
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
        assert (await client.get(URL)).status_code == 401
        assert (await client.post(URL, json={"operation": "claim", "token": "a"})).status_code == 401
        client.headers.update(KEY)
        result = (await client.get(URL)).json()
        assert [r["content"] for r in result["comments"]] == ["公开"]
        assert "私密" not in str(result)
        claim = dict(operation="claim", token="a")
        assert (await client.post(URL, json=claim)).json()["ok"]
        assert not (await client.post(URL, json=claim)).json()["ok"]
        assert "claim_token" not in (await client.get(URL)).text
        body = dict(operation="publish", token="a", anchor=1, content="纠偏", action="reply")
        assert not (await client.post(URL, json={**body, "token": "wrong"})).json()["ok"]
        cid = (await client.post(URL, json=body)).json()["comment_id"]
        assert cid and not (await client.post(URL, json=body)).json()["ok"]
        broadcast.assert_awaited_once()
    with Session(engine) as db:
        assert db.get(TaskAgentReplyOrigin, cid).trigger == "proactive"
        assert db.get(TaskComment, cid).created_by == "U老师"
        meta = db.get(Task, 7).metadata_info
        assert meta["ai_proactive_reply_day_count"] == 1
        assert meta["ai_proactive_checked_comment_id"] == cid
        assert "ai_proactive_claim_token" not in meta


@pytest.mark.parametrize("case", ["new", "manual", "closed", "expired"])
async def test_publish_rechecks_after_generation(local, case):
    _, engine, broadcast = local
    with Session(engine) as db:
        def apply(op, **args):
            return proactive.change(db, 7, proactive.Change(operation=op, token="x", **args))["ok"]
        assert apply("claim")
        task = db.get(Task, 7)
        if case == "new":
            db.add(TaskComment(task_id=7, created_by="甲", content="补充"))
        elif case == "manual":
            task.metadata_info = {**task.metadata_info, "ai_participation_mode": "manual"}
        elif case == "expired":
            task.metadata_info = {**task.metadata_info, "ai_proactive_claim_epoch": 1}
        else:
            task.status = TaskStatus.CLOSED
        db.commit()
        assert not apply("publish", anchor=1, content="旧回复")
        assert apply("release")
        assert not db.query(TaskComment).filter_by(created_by="U老师").count()
        assert "ai_proactive_reply_day_count" not in task.metadata_info
    broadcast.assert_not_awaited()


async def test_queue_only_public_user_comments(monkeypatch):
    redis = MagicMock()
    client = redis.return_value.__aenter__.return_value
    client.lpush = AsyncMock()
    monkeypatch.setattr("redis.asyncio.Redis", redis)
    for public, author in [(False, "甲"), (True, "system"), (True, "U老师"), (True, "甲")]:
        await proactive.enqueue_comment(SimpleNamespace(task_id=7, id=3, is_public=public, created_by=author))
    client.lpush.assert_awaited_once_with(settings.PROACTIVE_WORKER_QUEUE, "7:3")
    client.lpush.side_effect = TimeoutError
    await proactive.enqueue_comment(SimpleNamespace(task_id=7, id=4, is_public=True, created_by="甲"))


async def test_finish_requeues_comment_arriving_while_claimed(local, monkeypatch):
    app, engine, _ = local
    enqueue = AsyncMock()
    monkeypatch.setattr(proactive, "enqueue_comment", enqueue)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local", headers=KEY) as client:
        claim = dict(operation="claim", token="a")
        assert (await client.post(URL, json=claim)).json()["ok"]
        with Session(engine) as db:
            db.add(TaskComment(task_id=7, created_by="乙", content="新证据"))
            db.commit()
        finish = dict(operation="finish", token="a", anchor=1, reason="skip")
        assert (await client.post(URL, json=finish)).json()["ok"]
        assert not (await client.post(URL, json=finish)).json()["ok"]
        enqueue.assert_awaited_once()
        assert enqueue.await_args.args[0].content == "新证据"
        assert not (await client.post(URL, json=claim)).json()["ok"]
        assert (await client.post(URL, json={**claim, "expected_checked": 1})).json()["ok"]


async def test_comment_service_emits_only_after_commit(monkeypatch):
    from app.modules.tasks.services.ticket_service import TicketService

    ticket = SimpleNamespace(reply_count=0)
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={}))
    monkeypatch.setattr(TicketService, "_attach_comment_meta", AsyncMock())
    db = SimpleNamespace(add=MagicMock(), commit=AsyncMock(), refresh=AsyncMock())
    data = SimpleNamespace(content="补充日志", is_public=True, attachments=[], reply_to=None)

    async def emit(comment):
        db.commit.assert_awaited_once()
        assert comment.content == "补充日志" and comment.task_id == 7

    enqueue = AsyncMock(side_effect=emit)
    monkeypatch.setattr(proactive, "enqueue_comment", enqueue)
    await TicketService.add_comment(db, 7, data, "甲", {})
    db.commit.side_effect = RuntimeError("rollback")
    with pytest.raises(RuntimeError):
        await TicketService.add_comment(db, 7, data, "甲", {})
    enqueue.assert_awaited_once()


async def test_progress_uses_internal_key_without_user_jwt(monkeypatch):
    from app.modules.tasks import tasks_router
    from app.modules.tasks.api.ws import manager
    app = FastAPI()
    app.include_router(tasks_router, prefix="/api")
    monkeypatch.setattr(settings, "HELPDESK_SYNC_API_KEY", KEY["X-API-Key"])
    emit = AsyncMock()
    monkeypatch.setattr(manager, "broadcast", emit)
    url = "/api/tasks/7/internal/broadcast-ai-progress"
    body = {"run_id": "run", "phase": "running", "todos": []}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
        assert (await client.post(url, json=body)).status_code == 401
        assert (await client.post(url, json=body, headers={"X-API-Key": "bad"})).status_code == 401
        assert (await client.post(url, json=body, headers=KEY)).status_code == 200
    emit.assert_awaited_once_with(7, {"type": "ai.progress", **body})
