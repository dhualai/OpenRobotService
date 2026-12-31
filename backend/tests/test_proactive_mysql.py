"""仅在显式指定的本机 MySQL 测试库运行，使用独立连接和真实 InnoDB 事务。"""
import asyncio
import os
import secrets
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import delete, event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.util.concurrency import await_only

from app.models.task import ArchiveReport, Task, TaskAgentState, TaskComment
from app.models.task_agent_reply_origin import TaskAgentReplyOrigin
from app.models.task_proactive_pending import TaskProactivePending as Pending
from app.modules.tasks.schemas.ticket import TicketCommentCreate
from app.modules.tasks.services import proactive
from app.modules.tasks.services.ticket_service import TicketService


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("PROACTIVE_MYSQL_TEST_URL"), reason="需要本机专用 MySQL 测试库"),
]


@pytest_asyncio.fixture
async def lab(monkeypatch):
    url = make_url(os.environ["PROACTIVE_MYSQL_TEST_URL"])
    if (url.drivername not in {"mysql+asyncmy", "mysql+aiomysql"} or url.host != "127.0.0.1"
            or not (url.database or "").endswith(("_test", "_lab")) or url.query):
        pytest.fail("仅允许本机的 MySQL 异步驱动和专用 _test 或 _lab 库")
    engine = create_async_engine(url, isolation_level="REPEATABLE READ", pool_size=8)
    sessions = async_sessionmaker(engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={"tester": "tester"}))
    monkeypatch.setattr(TicketService, "_attach_comment_meta", AsyncMock())
    monkeypatch.setattr(proactive, "enqueue_comment", AsyncMock())
    start = secrets.randbelow(1 << 46) + (1 << 46)
    ids = [start, start + 1]
    created = False
    try:
        async with engine.begin() as conn:
            for model in (Task, TaskComment, TaskAgentState, ArchiveReport, Pending, TaskAgentReplyOrigin):
                await conn.run_sync(lambda c: model.__table__.create(c, checkfirst=True))
        async with sessions.begin() as db:
            db.add_all([Task(id=i, title="本地并发", description="测试", created_by="tester") for i in ids])
        created = True
        yield sessions, ids, engine
    finally:
        if created:
            async with sessions.begin() as db:
                await db.execute(delete(Task).where(Task.id.in_(ids)))
        await engine.dispose()


async def add(sessions, tid):
    async with sessions() as db:
        row = await TicketService.add_comment(db, tid, TicketCommentCreate(content="本地评论"), "tester", {})
        return row.id


async def test_first_pending_writes_do_not_deadlock(lab):
    sessions, ids, engine = lab
    together = asyncio.Barrier(2)
    errors = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def align(conn, cursor, statement, parameters, context, many):
        # 同时抵达首次 INSERT。旧实现此时已持有同一个空区间的间隙锁。
        if statement.startswith("INSERT INTO task_proactive_pending"):
            await_only(asyncio.wait_for(together.wait(), 5))

    @event.listens_for(engine.sync_engine, "handle_error")
    def capture(context):
        errors.append(context.original_exception.args[0])

    result = await asyncio.gather(*(add(sessions, tid) for tid in ids), return_exceptions=True)
    assert not errors, errors
    async with sessions() as db:
        for tid, cid in zip(ids, result):
            assert isinstance(cid, int), cid
            assert (await db.get(TaskComment, cid)).task_id == tid
            assert (await db.run_sync(proactive.snapshot, tid))["pending_ids"] == [cid]
    assert proactive.enqueue_comment.await_count == 2


async def test_concurrent_comment_count_matches_rows(lab):
    sessions, (tid, _), _engine = lab
    ids = await asyncio.gather(*(add(sessions, tid) for _ in range(8)))
    async with sessions() as db:
        assert (await db.get(Task, tid)).reply_count == len(set(ids)) == 8
        assert sorted((await db.run_sync(proactive.snapshot, tid))["pending_ids"]) == sorted(ids)

    async def remove(cid):
        async with sessions() as db:
            return await TicketService.delete_comment(db, cid)

    assert all(await asyncio.gather(*(remove(cid) for cid in ids)))
    async with sessions() as db:
        assert (await db.get(Task, tid)).reply_count == 0
        assert not (await db.run_sync(proactive.snapshot, tid))["comments"]


async def test_locked_pending_degrades_and_restores_session_settings(lab):
    sessions, (tid, _), engine = lab
    first = await add(sessions, tid)
    settings = text("SELECT @@session.innodb_lock_wait_timeout, @@session.lock_wait_timeout")
    async with sessions() as holder, engine.connect() as conn:
        await holder.execute(select(Pending).where(Pending.task_id == tid).with_for_update())
        original = (await conn.execute(settings)).one()
        await conn.commit()
        async with sessions(bind=conn) as db:
            row = await asyncio.wait_for(TicketService.add_comment(
                db, tid, TicketCommentCreate(content="锁等待"), "tester", {}), timeout=5)
            second = row.id
            assert (await db.execute(settings)).one() == original
    async with sessions() as db:
        meta = (await db.get(Task, tid)).metadata_info
        assert [e["id"] for e in meta["ai_proactive_deferred"]] == [second]
        assert (await db.get(TaskComment, second)).content == "锁等待"
    third = await add(sessions, tid)
    async with sessions() as db:
        snap = await db.run_sync(proactive.snapshot, tid)
        assert not snap["has_deferred"]
        assert snap["pending_ids"] == [first, second, third]


async def test_deadlock_victim_replays_only_uncommitted_work(lab):
    sessions, (tid, other), engine = lab
    first = await add(sessions, tid)
    inserting = asyncio.Event()
    errors = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def mark_insert(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO task_proactive_pending"):
            inserting.set()

    @event.listens_for(engine.sync_engine, "handle_error")
    def capture(context):
        errors.append(context.original_exception.args[0])

    # 人为反转锁顺序。另一事务先改多行，让 InnoDB 选择较小的评论事务作为牺牲者。
    async with sessions() as holder:
        holder.add_all([TaskComment(task_id=other, created_by="tester", content=str(i)) for i in range(20)])
        await holder.flush()
        await holder.execute(select(Pending).where(Pending.task_id == tid).with_for_update())
        writer = asyncio.create_task(add(sessions, tid))
        try:
            await asyncio.wait_for(inserting.wait(), 5)
            await holder.execute(select(Task.id).where(Task.id == tid).with_for_update())
        finally:
            await holder.rollback()
            second = await writer
    assert 1213 in errors
    async with sessions() as db:
        snap = await db.run_sync(proactive.snapshot, tid)
        assert not snap["has_deferred"]
        assert snap["pending_ids"] == [first, second]
        assert (await db.get(Task, tid)).reply_count == len(snap["comments"]) == 2
    assert proactive.enqueue_comment.await_count == 2


async def test_concurrent_deferred_recovery_and_stale_claim(lab):
    sessions, ids, engine = lab
    async with sessions.begin() as db:
        for tid in ids:
            row = TaskComment(task_id=tid, created_by="tester", content="降级期间的评论")
            db.add(row)
            await db.flush()
            task = await db.get(Task, tid)
            task.metadata_info = {"ai_proactive_deferred": [{"id": row.id, "at": 1}]}

    async def claim(tid, rev=""):
        async with sessions.begin() as db:
            cmd = proactive.Change(operation="claim", revision=rev, token="recover")
            return await db.run_sync(proactive.change, tid, cmd)

    assert not (await claim(ids[0], "stale"))["ok"]
    async with sessions() as db:
        assert await db.get(Pending, ids[0]) is None

    barrier = asyncio.Barrier(2)

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def align(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO task_proactive_pending"):
            await_only(asyncio.wait_for(barrier.wait(), 5))

    results = await asyncio.gather(*(claim(t) for t in ids), return_exceptions=True)
    assert all(isinstance(r, dict) and r["ok"] for r in results), results
    async with sessions() as db:
        for tid in ids:
            snap = await db.run_sync(proactive.snapshot, tid)
            assert not snap["has_deferred"]
            assert snap["pending_ids"] == [snap["comments"][0]["id"]]


async def test_human_read_before_ai_commit_preserves_both_counts(lab, monkeypatch):
    sessions, (tid, _), _engine = lab
    monkeypatch.setattr(proactive, "QUIET_SECONDS", 0)
    first = await add(sessions, tid)

    async def change(operation, **fields):
        async with sessions.begin() as db:
            cmd = proactive.Change(operation=operation, token="worker", **fields)
            result = await db.run_sync(proactive.change, tid, cmd)
            assert result["ok"]
            return result["comment_id"]

    await change("claim")
    # 人工请求读到旧值，等待用户信息期间 AI 完成了发布。
    read = asyncio.Event()
    resume = asyncio.Event()

    async def wait_for_ai(*args):
        read.set()
        await asyncio.wait_for(resume.wait(), 5)
        return {"tester": "tester"}

    monkeypatch.setattr(TicketService, "_get_user_map", staticmethod(wait_for_ai))
    writer = asyncio.create_task(add(sessions, tid))
    try:
        await asyncio.wait_for(read.wait(), 5)
        published = await change("publish", anchor=first, content="本地结论")
    finally:
        resume.set()
        latest = await writer
    async with sessions() as db:
        snap = await db.run_sync(proactive.snapshot, tid)
        assert [c["id"] for c in snap["comments"]] == [first, published, latest]
        assert snap["pending_ids"] == [latest]
        assert snap["metadata"]["ai_proactive_reply_day_count"] == 1
        assert (await db.get(Task, tid)).reply_count == 3


async def test_same_comment_deleted_twice_decrements_once(lab):
    sessions, (tid, _), _engine = lab
    first = await add(sessions, tid)
    second = await add(sessions, tid)

    async def remove():
        async with sessions() as db:
            return await TicketService.delete_comment(db, first)

    assert sorted(await asyncio.gather(remove(), remove())) == [False, True]
    async with sessions() as db:
        assert (await db.get(Task, tid)).reply_count == 1
        assert (await db.run_sync(proactive.snapshot, tid))["pending_ids"] == [second]


async def test_claim_blocked_on_pending_releases_task_before_human_write(lab, monkeypatch):
    from fastapi import HTTPException
    from app.modules.tasks.api import proactive as api

    sessions, (tid, _), engine = lab
    monkeypatch.setattr(proactive, "QUIET_SECONDS", 0)
    await add(sessions, tid)
    entered = asyncio.Event()

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def observe(conn, cursor, statement, parameters, context, many):
        if "FROM task_proactive_pending" in statement and "FOR UPDATE" in statement:
            entered.set()

    async def worker():
        async with sessions() as db:
            with pytest.raises(HTTPException) as exc:
                await api.proactive_change(tid, proactive.Change(operation="claim", token="worker"), db=db)
            assert exc.value.status_code == 503
            assert not db.in_transaction()

    async with sessions() as holder:
        await holder.execute(select(Pending).where(Pending.task_id == tid).with_for_update())
        job = asyncio.create_task(worker())
        try:
            await asyncio.wait_for(entered.wait(), 4)
            # 第三个连接在 Worker 仍持有工单锁时开始提交，持有待办锁的连接全程不释放。
            _, cid = await asyncio.wait_for(asyncio.gather(job, add(sessions, tid)), 5)
        finally:
            if not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
    async with sessions() as db:
        assert (await db.get(Task, tid)).reply_count == 2
        assert cid in (await db.run_sync(proactive.snapshot, tid))["pending_ids"]


@pytest.mark.parametrize("change", ["manual", "publish"])
async def test_version_edit_preserves_concurrent_participation_and_publication(lab, monkeypatch, change):
    from app.modules.tasks.api import task as route

    sessions, (tid, _), _engine = lab
    monkeypatch.setattr(proactive, "QUIET_SECONDS", 0)
    monkeypatch.setattr(route, "has_permission_code", lambda *_: True)
    monkeypatch.setattr(route, "ws_broadcast_task_updated", AsyncMock())
    cid = await add(sessions, tid)
    async with sessions.begin() as db:
        assert (await db.run_sync(proactive.change, tid, proactive.Change(operation="claim", token="t")))["ok"]

    async def during_permission_check(*args):
        async with sessions.begin() as db:
            if change == "manual":
                task = await db.get(Task, tid)
                task.metadata_info = {**task.metadata_info, "ai_participation_mode": "manual"}
            else:
                cmd = proactive.Change(operation="publish", token="t", anchor=cid, content="已核实")
                assert (await db.run_sync(proactive.change, tid, cmd))["ok"]

    monkeypatch.setattr(route, "get_ticket_roles", during_permission_check)
    async with sessions() as db:
        await route.update_task_usp_version(tid, route.UspVersionUpdate(pending=True), db, {"username": "tester"})
    async with sessions() as db:
        meta = (await db.get(Task, tid)).metadata_info
        assert meta["usp_version_pending"]
        if change == "manual":
            assert meta["ai_participation_mode"] == "manual"
        else:
            assert "ai_proactive_claim_token" not in meta
            assert meta["ai_proactive_reply_day_count"] == 1
            assert meta["ai_proactive_checked_comment_id"] > cid
