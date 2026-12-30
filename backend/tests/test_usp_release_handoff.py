"""隔离 SQLite 真实事务，不调用外部通知或模型。"""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from app.models.notification import NotificationOutbox
from app.models.task import Task, TaskComment, TaskStatus, TaskType
from app.models.usp_version import UspVersion
from app.modules.admin.services import usp_release_generation as generation
from app.modules.admin.services import usp_release_handoff as handoff

NOW = datetime(2026, 12, 30, 8)
OWNER = SimpleNamespace(username="release-owner", id="u2", wechat_openid="wx2")


@pytest.fixture
def lab(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        for table in [Task, TaskComment, NotificationOutbox, UspVersion]:
            conn.exec_driver_sql(str(CreateTable(table.__table__).compile(engine)).replace("BIGINT", "INTEGER"))
    sessions = sessionmaker(engine, autoflush=False)
    with sessions.begin() as db:
        db.add(Task(id=1590, title="测试版本", description="本地测试", created_by="pm", assigned_to=OWNER.username,
                    task_type=TaskType.RELEASE, curr_step_name="发布", step_phase_round=4,
                    status=TaskStatus.IN_PROGRESS, metadata_info={"release_version": "v2.11.0"}))
        db.add(UspVersion(version_id="2.11.0", updated_by="tester", version_meta={}))
    sent = AsyncMock(return_value={"code": 200, "data": {"recipients": [
        {"user_name": OWNER.username, "status": "delivered"}]}})
    broadcast = AsyncMock()
    monkeypatch.setattr(handoff.NotificationUtils, "send_notification", sent)
    monkeypatch.setattr("app.utils.notification_utils.to_usernames", lambda users: users)
    monkeypatch.setattr(handoff, "ws_broadcast_comment", broadcast)
    yield sessions, sent, broadcast
    engine.dispose()


def start(db, previous="测试", old="tester", new=OWNER, operator="tester"):
    task = db.get(Task, 1590)
    version = generation.enqueue(db, task)
    return handoff.register(db, task, version, previous, old, new, operator, now=NOW)


def ready(db, customer=True):
    row = db.get(UspVersion, "2.11.0")
    row.version_meta = {"release_draft": {"head": "draft", "content": "内部草稿不可外发"},
                        "release_generation": {"status": "completed", "task_id": "1590"}}
    if customer:
        row.version_meta = {**row.version_meta, "customer_release_draft": {"content": "客户版草稿"}}
    db.flush()  # enqueue 使用 populate_existing 加锁重读，已有草稿必须先写入数据库。


@pytest.mark.asyncio
async def test_delayed_until_committed_then_one_card_and_one_task_notification(lab):
    sessions, sent, ws = lab
    with sessions.begin() as db:
        assert start(db) == {"u2", OWNER.username, "wx2"}
    await handoff.process_due(sessions, NOW)
    sent.assert_not_awaited()
    ws.assert_not_awaited()
    with sessions.begin() as db:
        job = generation.claim_generation(db)
    with sessions() as db:
        generation.finish_generation(db, job[1], {"content": "内部草稿不可外发", "task_ids": ["1590"],
                                                 "customer_content": "客户版草稿"})
    for minute in (1, 2):
        await handoff.process_due(sessions, NOW + timedelta(minutes=minute))
    sent.assert_awaited_once()
    from app.modules.tasks.api.ws import _comment_payload
    serialized = _comment_payload(ws.await_args.args[2])
    assert serialized["ticket_id"] == 1590 and serialized["created_by"] == "system"
    payload = sent.await_args.args[0]
    assert payload["at"]["user_names"] == [OWNER.username]
    assert payload["template"]["url"].endswith("/tasks/1590")
    assert "Release 已生成" in str(payload) and "内部草稿" not in str(payload)
    ws.assert_awaited_once()
    with sessions() as db:
        card = db.scalars(select(TaskComment)).one()
        assert card.created_by == "system" and card.is_public and "2.11.0" in card.content
        assert "内部草稿" not in card.content and "客户版" in card.content
        assert db.get(Task, 1590).reply_count == 1
        assert db.scalars(select(NotificationOutbox)).one().status == "sent"


@pytest.mark.asyncio
@pytest.mark.parametrize("previous,old,new,operator", [
    ("开发", "tester", OWNER, "tester"), ("测试", "u2", OWNER, "tester"),
    ("测试", "tester", None, "tester"), ("测试", "tester", OWNER, OWNER.username),
])
async def test_no_delayed_recipient_for_other_transitions(lab, previous, old, new, operator):
    sessions, sent, _ = lab
    with sessions.begin() as db:
        ready(db)
        assert not start(db, previous, old, new, operator)
    await handoff.process_due(sessions, NOW)
    sent.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["failed", "timeout", "manual", "rollback", "owner", "phase", "closed", "rename"])
async def test_outcomes(lab, case):
    sessions, sent, ws = lab
    with sessions() as db:
        if case == "manual":
            ready(db, customer=False)
        start(db)
        if case == "rollback":
            db.rollback()
        else:
            db.commit()
    with sessions.begin() as db:
        task = db.get(Task, 1590)
        row = db.get(UspVersion, "2.11.0")
        if case == "failed":
            row.version_meta = {"release_generation": {"status": "failed", "task_id": "1590"}}
        elif case not in ("timeout", "manual"):
            ready(db)
        if case == "owner":
            task.assigned_to = "other"
        if case == "phase":
            task.curr_step_name = "测试"
        if case == "closed":
            task.status = TaskStatus.CLOSED
        if case == "rename":
            row.version_id = "2.11.3"
            row.version_meta = {**row.version_meta, "previous_ids": ["2.11.0"]}
    when = NOW + timedelta(minutes=10 if case == "timeout" else 0)
    await handoff.process_due(sessions, when)
    if case in ("rollback", "owner", "phase", "closed"):
        sent.assert_not_awaited()
        return
    sent.assert_awaited_once()
    if case in ("timeout", "failed"):
        assert "已生成" not in str(sent.await_args) and "Release" in str(sent.await_args)
        ws.assert_not_awaited()
        if case == "timeout":
            with sessions.begin() as db:
                ready(db)
            await handoff.process_due(sessions, when + timedelta(minutes=1))
            ws.assert_awaited_once()
            sent.assert_awaited_once()
    else:
        ws.assert_awaited_once()
        card = ws.await_args.args[2]
        assert ("2.11.3" if case == "rename" else "2.11.0") in card.content
        if case == "manual":
            assert "客户版" not in card.content


@pytest.mark.asyncio
async def test_retry_does_not_repeat_card_or_consume_unrelated_rows(lab):
    sessions, sent, ws = lab
    delivered = sent.return_value
    sent.side_effect = [RuntimeError("stub transport unavailable"), delivered]
    with sessions.begin() as db:
        ready(db)
        start(db)
        db.add(NotificationOutbox(id="other", notify_type=6, recipient_id="other", task_id=1590,
                                  status="pending", idempotency_key="other", scheduled_at=NOW))
    for minutes in (0, 3, 6):
        await handoff.process_due(sessions, NOW + timedelta(minutes=minutes))
    assert sent.await_count == 2
    ws.assert_awaited_once()
    with sessions() as db:
        assert db.get(NotificationOutbox, "other").status == "pending"
        assert db.query(TaskComment).count() == db.get(Task, 1590).reply_count == 1


@pytest.mark.asyncio
async def test_reentering_release_supersedes_earlier_delivery_even_after_round_reset(lab):
    sessions, sent, ws = lab
    with sessions.begin() as db:
        start(db)
    # 退回后再次进入，可能复用相同 phase_round 和负责人。
    with sessions.begin() as db:
        start(db)
        ready(db)
    await handoff.process_due(sessions, NOW)
    sent.assert_awaited_once()
    ws.assert_awaited_once()


@pytest.mark.asyncio
async def test_owner_change_while_broadcasting_prevents_stale_delivery(lab):
    sessions, sent, ws = lab
    with sessions.begin() as db:
        ready(db)
        start(db)

    async def reassign(*args):
        with sessions.begin() as db:
            db.get(Task, 1590).assigned_to = "other"

    ws.side_effect = reassign
    await handoff.process_due(sessions, NOW)
    ws.assert_awaited_once()
    sent.assert_not_awaited()


@pytest.mark.asyncio
async def test_two_consumers_and_expired_claim_share_one_card(lab):
    sessions, sent, ws = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
    key, task_id = handoff._list_due(sessions, NOW)[0]
    first, claim = handoff._prepare(sessions, key, task_id, NOW)
    assert first and claim
    assert handoff._prepare(sessions, key, task_id, NOW) == (None, None)
    await handoff.process_due(sessions, NOW + timedelta(minutes=3))
    sent.assert_awaited_once()
    with sessions() as db:
        assert db.query(TaskComment).count() == 1
        assert db.get(NotificationOutbox, key).status == "sent"


@pytest.mark.asyncio
async def test_start_and_stop_release_workers_are_idempotent(monkeypatch):
    import asyncio
    from app.modules.admin.services import usp_version_tasks as tasks

    started, stopped = [], []

    async def watch(name):
        started.append(name)
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(name)

    monkeypatch.setattr(tasks, "scheduler_loop", lambda: watch("generate"))
    monkeypatch.setattr(tasks, "handoff_loop", lambda: watch("handoff"))
    tasks.start_scheduler()
    tasks.start_scheduler()
    await asyncio.sleep(0)
    tasks.stop_scheduler()
    tasks.stop_scheduler()
    await asyncio.sleep(0)
    assert sorted(started) == sorted(stopped) == ["generate", "handoff"]
