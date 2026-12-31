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
        for table in (Task.__table__, TaskComment.__table__, proactive.TaskAgentState.__table__, TaskAgentReplyOrigin.__table__,
                      proactive.TaskProactivePending.__table__):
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
    client.zadd = AsyncMock()
    monkeypatch.setattr("redis.asyncio.Redis", redis)
    for public, author in [(False, "甲"), (True, "system"), (True, "U老师"), (True, "甲")]:
        await proactive.enqueue_comment(SimpleNamespace(task_id=7, id=3, is_public=public, created_by=author))
    client.zadd.assert_awaited_once()
    key, events = client.zadd.await_args.args
    assert key == settings.PROACTIVE_WORKER_QUEUE + ":scheduled" and list(events) == ["7"]
    client.zadd.side_effect = TimeoutError
    await proactive.enqueue_comment(SimpleNamespace(task_id=7, id=4, is_public=True, created_by="甲"))


async def test_finish_requeues_comment_arriving_while_claimed(local, monkeypatch):
    app, engine, _ = local
    monkeypatch.setattr(proactive, "QUIET_SECONDS", 0)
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
        assert (await client.get(URL)).json()["pending_ids"] == [enqueue.await_args.args[0].id]
        assert not (await client.post(URL, json=claim)).json()["ok"]
        assert (await client.post(URL, json={**claim, "expected_checked": 1})).json()["ok"]


async def test_comment_service_emits_only_after_commit(monkeypatch):
    from app.modules.tasks.services.ticket_service import TicketService

    ticket = SimpleNamespace(reply_count=0)
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={}))
    monkeypatch.setattr(TicketService, "_attach_comment_meta", AsyncMock())
    db = SimpleNamespace(add=MagicMock(), commit=AsyncMock(), refresh=AsyncMock(), run_sync=AsyncMock(),
                         execute=AsyncMock())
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


@pytest.mark.parametrize("kind", ["edit", "delete", "attachment", "description"])
async def test_publish_detects_same_latest_id_change(local, kind):
    _, engine, _ = local
    with Session(engine) as db:
        db.add(TaskComment(id=3, task_id=7, created_by="乙", content="收到", reply_to=1))
        db.commit()
        def change(op, **kw):
            result = proactive.change(db, 7, proactive.Change(operation=op, token="abc", **kw))
            db.commit()
            return result["ok"]
        assert change("claim")
        if kind == "edit":
            db.get(TaskComment, 3).content = "@U老师 改查 B"
        elif kind == "delete":
            db.delete(db.get(TaskComment, 1))
        elif kind == "description":
            db.get(Task, 7).description = "改查 B"
        else:
            db.get(TaskComment, 1).attachments = ["logs/latest.log"]
        db.commit()
        assert not change("publish", anchor=3, content="旧结论")
        assert db.query(TaskAgentReplyOrigin).count() == 0
        assert change("release")


async def test_durable_coalescing_rollback_and_recovery_after_consumer_exit(local, monkeypatch):
    app, engine, broadcast = local
    now = [1000]
    monkeypatch.setattr(proactive, "time", SimpleNamespace(time=lambda: now[0]))
    with Session(engine) as db:
        def record(text, **extra):
            comment = TaskComment(task_id=7, created_by="甲", content=text, is_public=True, **extra)
            db.add(comment)
            proactive.record_change(db, comment)
            return comment.id

        record("回滚")
        db.rollback()
        assert not db.get(proactive.TaskProactivePending, 7)
        first = record("看附件", reply_to=2)
        db.commit()
        now[0] += 6
        second = record("", attachments=["logs/new.log"], reply_to=first)
        db.commit()
        now[0] += 5
        assert not proactive.due_tasks(db)
        data = proactive.snapshot(db, 7)
        assert data["pending_ids"] == [first, second]
        assert data["comments"][-1]["reply_to"] == first and data["comments"][-2]["reply_to"] is None
        now[0] += 5
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
        url = "/api/tasks/internal/proactive/due"
        assert (await client.get(url)).status_code == 401
        client.headers.update(KEY)
        assert (await client.get(url)).json() == [7]
        assert (await client.get(url + "?after=7")).json() == []
        claim = dict(operation="claim", token="abandoned", revision=data["revision"])
        assert (await client.post(URL, json=claim)).json()["ok"]
        assert not (await client.post(URL, json=claim)).json()["ok"]
        assert (await client.get(url)).json() == []  # 长时间取证期间不重复补投
        now[0] += proactive.CLAIM_TTL + 1
        assert (await client.get(url)).json() == [7]
        assert (await client.post(URL, json={**claim, "token": "new"})).json()["ok"]
        body = dict(operation="publish", anchor=second, content="已核对日志", action="reply")
        assert not (await client.post(URL, json={**body, "token": "abandoned"})).json()["ok"]
        assert (await client.post(URL, json={**body, "token": "new"})).json()["ok"]
        assert (await client.get(url)).json() == []
        broadcast.assert_awaited_once()


async def test_retry_backoff_exhaustion_and_restart_after_edit(local, monkeypatch):
    _, engine, broadcast = local
    now = [1000]
    monkeypatch.setattr(proactive, "time", SimpleNamespace(time=lambda: now[0]))
    with Session(engine) as db:
        def apply(op, **kwargs):
            result = proactive.change(db, 7, proactive.Change(operation=op, token="a", **kwargs))
            db.commit()
            return result
        for delay in (*proactive.RETRY_DELAYS, None):
            assert apply("claim")["ok"]
            result = apply("retry", anchor=1, reason="llm_error")
            assert result["ok"]
            if delay:
                assert result["retry_at"] == now[0] + delay
                assert not proactive.due_tasks(db) and not apply("claim")["ok"]
                assert not db.get(Task, 7).metadata_info.get("ai_proactive_checked_comment_id")
                now[0] += delay
                assert proactive.due_tasks(db) == [7]
        assert not result["retry_at"] and not proactive.due_tasks(db)
        meta = db.get(Task, 7).metadata_info
        assert meta["ai_proactive_last_decision"]["action"] == "failed"
        assert meta["ai_proactive_checked_comment_id"] == 1
        assert not meta.get("ai_proactive_reply_day_count")
        broadcast.assert_not_awaited()
        old = proactive.snapshot(db, 7)["revision"]
        comment = db.get(TaskComment, 1)
        comment.content = "新的任务号 B"
        proactive.record_change(db, comment)
        db.commit()
        now[0] += proactive.QUIET_SECONDS
        assert not apply("checkpoint", revision=old, expected_checked=1, anchor=1)["ok"]
        assert not apply("claim", revision=old, expected_checked=1)["ok"]
        assert apply("claim", revision=proactive.snapshot(db, 7)["revision"], expected_checked=1)["ok"]
        assert apply("publish", anchor=1, content="新结论", action="reply")["ok"]
        assert not proactive.due_tasks(db)


async def test_midflight_edit_survives_old_finish(local, monkeypatch):
    app, engine, _ = local
    monkeypatch.setattr(proactive, "QUIET_SECONDS", 0)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local", headers=KEY) as client:
        assert (await client.post(URL, json=dict(operation="claim", token="old"))).json()["ok"]
        with Session(engine) as db:
            row = db.get(TaskComment, 1)
            row.content = "更正任务号"
            proactive.record_change(db, row)
            db.commit()
        finish = dict(operation="finish", token="old", anchor=1)
        assert not (await client.post(URL, json=finish)).json()["ok"]
        assert (await client.get(URL)).json()["pending_ids"] == [1]
        assert (await client.post(URL, json=dict(operation="claim", token="new"))).json()["ok"]


async def test_service_attachment_only_edit_and_delete_keep_correct_pending_ids(local, monkeypatch):
    from app.modules.tasks.services.ticket_service import TicketService
    from app.modules.tasks.schemas.ticket import TicketCommentCreate, TicketCommentUpdate

    _, engine, _ = local
    with Session(engine, expire_on_commit=False) as db:
        async def run_sync(fn, *args):
            return fn(db, *args)

        adapter = SimpleNamespace(run_sync=run_sync, add=db.add, commit=AsyncMock(side_effect=db.commit),
                                  execute=AsyncMock(side_effect=db.execute), refresh=AsyncMock(side_effect=db.refresh),
                                  delete=AsyncMock(side_effect=db.delete))
        monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=db.get(Task, 7)))
        monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={}))
        monkeypatch.setattr(TicketService, "_attach_comment_meta", AsyncMock())
        monkeypatch.setattr(proactive, "enqueue_comment", AsyncMock())
        files = [{"filename": "a.log", "path": "logs/a.log"}]
        row = await TicketService.add_comment(adapter, 7, TicketCommentCreate(content="", attachments=files), "甲", {})
        assert proactive.snapshot(db, 7)["pending_ids"] == [row.id]
        await TicketService.update_comment(adapter, row.id, TicketCommentUpdate(content="新日志"), {})
        assert row.attachments == files
        await TicketService.update_comment(adapter, row.id, TicketCommentUpdate(attachments=["logs/b.log"]), {})
        assert row.content == "新日志" and row.attachments == ["logs/b.log"]
        await TicketService.delete_comment(adapter, row.id)
        assert not proactive.snapshot(db, 7)["pending_ids"]


async def test_optional_pending_table_bootstrap_and_failure_isolation(monkeypatch):
    from sqlalchemy import inspect
    from sqlalchemy.exc import OperationalError
    from app.models.task_proactive_pending import create_service_tables

    engine = create_engine("sqlite://")
    table = proactive.TaskProactivePending.__table__
    required = [Task.__table__, TaskComment.__table__]
    with monkeypatch.context() as m:
        m.setattr(table, "create", MagicMock(side_effect=OperationalError("DDL", {}, RuntimeError())))
        create_service_tables(engine, required + [table])
        assert inspect(engine).has_table("task_comments")
        assert not inspect(engine).has_table(table.name)
    for _ in range(2):
        create_service_tables(engine, required + [table])
    assert {c["name"] for c in inspect(engine).get_columns(table.name)} == set(table.columns.keys())
    assert any(idx["column_names"] == ["ready_at"] for idx in inspect(engine).get_indexes(table.name))
    engine.dispose()


@pytest.mark.parametrize("fault", ["missing", "write"])
async def test_comment_survives_outbox_failure_and_recovers_once(local, monkeypatch, fault):
    from sqlalchemy import event
    from app.modules.tasks.services.ticket_service import TicketService
    from app.modules.tasks.schemas.ticket import TicketCommentCreate, TicketCommentUpdate

    _, engine, _ = local
    table = proactive.TaskProactivePending.__table__
    now = [1000]
    monkeypatch.setattr(proactive, "time", SimpleNamespace(time=lambda: now[0]))
    def deny_write(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO task_proactive_pending"):
            from sqlalchemy.exc import OperationalError
            raise OperationalError("insert pending", {}, RuntimeError())

    if fault == "missing":
        table.drop(engine)
    else:
        event.listen(engine, "before_cursor_execute", deny_write)
    with Session(engine, expire_on_commit=False, autoflush=False) as db:
        async def run_sync(fn, *args):
            return fn(db, *args)
        adapter = SimpleNamespace(run_sync=run_sync, add=db.add, commit=AsyncMock(side_effect=db.commit),
                                  execute=AsyncMock(side_effect=db.execute), refresh=AsyncMock(side_effect=db.refresh),
                                  delete=AsyncMock(side_effect=db.delete))
        monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=db.get(Task, 7)))
        monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={}))
        monkeypatch.setattr(TicketService, "_attach_comment_meta", AsyncMock())
        monkeypatch.setattr(proactive, "enqueue_comment", AsyncMock())
        task = db.get(Task, 7)
        task.metadata_info = {**task.metadata_info, "resolution_gen_state": "done",
                              "resolution_draft": "旧草案", "custom": "保留"}
        db.commit()
        first = await TicketService.add_comment(adapter, 7, TicketCommentCreate(content="评论必须保存"), "甲", {})
        db.refresh(task)
        assert "resolution_draft" not in task.metadata_info
        assert task.metadata_info["ai_proactive_deferred"][0]["id"] == first.id
        await TicketService.update_comment(adapter, 1, TicketCommentUpdate(content="更正任务号"), {})
        other = await TicketService.add_comment(adapter, 7, TicketCommentCreate(content="随后删除"), "乙", {})
        await TicketService.delete_comment(adapter, other.id)
        first_id = first.id
    if fault == "missing":
        table.create(engine)
    else:
        event.remove(engine, "before_cursor_execute", deny_write)
    now[0] += proactive.QUIET_SECONDS
    with Session(engine) as db:
        meta = db.get(Task, 7).metadata_info
        assert meta["custom"] == "保留" and meta["ai_summary_revision"]
        assert "ai_summary" not in meta and "resolution_draft" not in meta
        assert db.get(TaskComment, first_id).content == "评论必须保存"
        assert db.get(TaskComment, 1).content == "更正任务号"
        assert proactive.due_tasks(db) == [7]
        snap = proactive.snapshot(db, 7)
        assert snap["pending_ids"] == [first_id, 1] and snap["edited_ids"] == [1]
        for op in ("claim", "publish"):
            result = proactive.change(db, 7, proactive.Change(operation=op, token="a", revision=snap["revision"],
                                                               anchor=first_id, content="补偿成功"))
            assert result["ok"]
            db.commit()
        assert proactive.due_tasks(db) == []
        assert not proactive.snapshot(db, 7)["pending_ids"]
        assert db.query(TaskComment).filter_by(created_by="U老师").count() == 1


async def test_concurrent_claims_renewal_and_expired_owner_cannot_publish(local, monkeypatch):
    import asyncio
    app, engine, broadcast = local
    now = [1000]
    monkeypatch.setattr(proactive, "time", SimpleNamespace(time=lambda: now[0]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local", headers=KEY) as client:
        async def apply(op, token):
            await asyncio.sleep(0)
            resp = await client.post(URL, json=dict(operation=op, token=token, anchor=1, content="一次结论"))
            return resp.json()["ok"]
        contenders = [str(i) for i in range(12)]
        claims = await asyncio.gather(*(apply("claim", x) for x in contenders))
        assert sum(claims) == 1
        owner = contenders[claims.index(True)]
        now[0] += proactive.CLAIM_TTL - 1
        assert not await apply("renew", "other")
        assert await apply("renew", owner)
        now[0] += 10
        assert not await apply("claim", "other")
        now[0] += proactive.CLAIM_TTL
        assert not await apply("renew", owner)
        assert await apply("claim", "new")
        assert not await apply("publish", owner)
        assert sum(await asyncio.gather(*(apply("publish", "new") for _ in contenders))) == 1
        broadcast.assert_awaited_once()


@pytest.mark.parametrize(("code", "failures"), [(1213, 1), (1305, 1), (1213, 2)])
async def test_deadlock_restarts_comment_transaction_without_ghost_events(local, monkeypatch, code, failures):
    from sqlalchemy import event
    from sqlalchemy.exc import OperationalError
    from app.modules.tasks.schemas.ticket import TicketCommentCreate
    from app.modules.tasks.services.ticket_service import TicketService

    _, engine, _ = local
    attempts = []
    enqueue = AsyncMock()
    monkeypatch.setattr(proactive, "enqueue_comment", enqueue)
    monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={}))
    monkeypatch.setattr(TicketService, "_attach_comment_meta", AsyncMock())

    @event.listens_for(engine, "before_cursor_execute")
    def interrupt(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO task_proactive_pending"):
            attempts.append(statement)
            if len(attempts) <= failures:
                detail = "Deadlock" if code == 1213 else "SAVEPOINT sa_savepoint_1 does not exist"
                raise OperationalError("insert pending", {}, Exception(code, detail))

    with Session(engine, expire_on_commit=False, autoflush=False) as db:
        async def run_sync(fn, *args):
            return fn(db, *args)

        adapter = SimpleNamespace(run_sync=run_sync, add=db.add, commit=AsyncMock(side_effect=db.commit),
                                  rollback=AsyncMock(side_effect=db.rollback), execute=AsyncMock(side_effect=db.execute),
                                  refresh=AsyncMock(side_effect=db.refresh))
        monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=db.get(Task, 7)))
        data = TicketCommentCreate(content="仅一次", attachments=["temp-file"])
        row = await TicketService.add_comment(adapter, 7, data, "甲", {"temp-file": ["logs/test.log"]})
        assert len(attempts) == 2
        assert adapter.rollback.await_count == failures
        enqueue.assert_awaited_once_with(row)
        assert row.attachments == ["logs/test.log"]
        assert db.query(TaskComment).filter_by(content="仅一次").count() == 1
        assert db.get(Task, 7).reply_count == 1
        assert proactive.snapshot(db, 7)["pending_ids"] == [row.id]
        meta = db.get(Task, 7).metadata_info
        if failures == 2:
            assert [e["id"] for e in meta["ai_proactive_deferred"]] == [row.id]
            assert not db.get(proactive.TaskProactivePending, 7)
        else:
            assert "ai_proactive_deferred" not in meta


@pytest.mark.parametrize("short", [True, False])
async def test_explicit_ai_comment_counts_and_rolls_back_with_origin(local, monkeypatch, short):
    import sys
    from sqlalchemy.orm import sessionmaker
    from ai.agents.AiTaskPlatform.contexts import comments

    _, engine, _ = local
    factory = sessionmaker(engine)
    for name in ("app.core.database", "app.core.db"):
        monkeypatch.setattr(sys.modules[name], "SessionLocal", factory)
    monkeypatch.setattr(comments, "notify_backend_comment_broadcast", MagicMock())

    def send():
        if short:
            return comments.add_diagnosis_comment_short(7, "答复", trigger="mention")
        return comments.add_diagnosis_comment(7, SimpleNamespace(root_cause_analysis="答复"), trigger="diagnose")

    with factory() as db:
        db.get(Task, 7).reply_count = 2
        db.commit()
    assert send()
    with factory() as db:
        assert db.get(Task, 7).reply_count == db.query(TaskComment).count() == 3
        assert db.query(TaskAgentReplyOrigin).count() == 1
    monkeypatch.setattr(comments, "_save_reply_origin", MagicMock(side_effect=RuntimeError("rollback")))
    assert not send()
    with factory() as db:
        assert db.get(Task, 7).reply_count == db.query(TaskComment).count() == 3


@pytest.mark.parametrize("form", [None, {"version": "2", "ai_proactive_claim_token": "old",
                                         "ai_participation_mode": "active"}])
async def test_generic_ticket_edit_does_not_replace_runtime_fields(local, monkeypatch, form):
    from app.modules.tasks.services.ticket_service import TicketService
    from app.modules.tasks.schemas.ticket import TicketUpdate

    _, engine, _ = local
    with Session(engine, expire_on_commit=False) as db:
        task = db.get(Task, 7)
        task.metadata_info = {"ai_participation_mode": "manual", "ai_proactive_reply_day_count": 2}
        db.commit()
        monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=task))
        monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
        monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={}))
        monkeypatch.setattr("app.modules.tasks.services.ticket_service.NotificationUtils.send_ticket_update_notification",
                            AsyncMock())
        adapter = SimpleNamespace(commit=AsyncMock(side_effect=db.commit), execute=AsyncMock(side_effect=db.execute),
                                  refresh=AsyncMock(side_effect=db.refresh))
        await TicketService.update_ticket(adapter, 7, TicketUpdate(metadata_info=form))
        db.expire_all()
        assert task.metadata_info == {"ai_participation_mode": "manual", "ai_proactive_reply_day_count": 2,
                                      **({"version": "2"} if form else {})}
