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
from app.models.task import (RelationType, SystemConfig, Task, TaskComment, TaskOperationLog,
                             TaskRelation, TaskStatus, TaskType)
from app.models.usp_release import INPUT_TABLES
from app.models.usp_version import UspVersion
from app.modules.admin.services import usp_release_generation as generation
from app.modules.admin.services import usp_release_handoff as handoff

NOW = datetime(2026, 12, 30, 8)
OWNER = SimpleNamespace(username="release-owner", id="u2", wechat_openid="wx2")


@pytest.fixture
def lab(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        for table in [*INPUT_TABLES, Task, TaskComment, NotificationOutbox, UspVersion, TaskOperationLog, TaskRelation, SystemConfig]:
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
    monkeypatch.setattr("app.modules.tasks.api.ws.ws_broadcast_comment", broadcast)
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
async def test_delayed_until_committed_then_one_notification_without_comment(lab):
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
    payload = sent.await_args.args[0]
    assert payload["at"]["user_names"] == [OWNER.username]
    assert payload["template"]["url"].endswith("/tasks/1590")
    assert "Release 已生成" in str(payload) and "内部草稿" not in str(payload)
    ws.assert_not_awaited()
    with sessions() as db:
        assert not db.scalar(select(TaskComment))
        assert db.get(Task, 1590).reply_count == 0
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
        assert not db.scalar(select(NotificationOutbox))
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
    if case in ("rollback", "owner", "phase", "closed", "manual"):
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
            ws.assert_not_awaited()
            sent.assert_awaited_once()
    else:
        ws.assert_not_awaited()
        assert "Release 已生成" in str(sent.await_args)


@pytest.mark.asyncio
async def test_retry_does_not_add_comments_or_consume_unrelated_rows(lab):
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
    ws.assert_not_awaited()
    with sessions() as db:
        assert db.get(NotificationOutbox, "other").status == "pending"
        assert db.query(TaskComment).count() == db.get(Task, 1590).reply_count == 0


@pytest.mark.asyncio
async def test_reentering_release_supersedes_earlier_delivery_even_after_round_reset(lab):
    sessions, sent, ws = lab
    with sessions.begin() as db:
        start(db)
    # 退回后再次进入，可能复用相同 phase_round 和负责人。
    with sessions.begin() as db:
        generation.cancel_entry(db, db.get(Task, 1590))
        start(db)
        ready(db)
    await handoff.process_due(sessions, NOW)
    sent.assert_awaited_once()
    ws.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_change_after_claim_prevents_stale_delivery(lab):
    sessions, sent, ws = lab
    with sessions.begin() as db:
        ready(db)
        start(db)

    key, task_id = handoff._list_due(sessions, NOW)[0]
    token, action = handoff._prepare(sessions, key, task_id, NOW)
    with sessions.begin() as db:
        db.get(Task, 1590).assigned_to = "other"
    assert handoff._delivery_payload(sessions, key, task_id, token, action) is None
    sent.assert_not_awaited()


@pytest.mark.asyncio
async def test_two_consumers_and_expired_claim_send_once(lab):
    sessions, sent, ws = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
    key, task_id = handoff._list_due(sessions, NOW)[0]
    claim = handoff._prepare(sessions, key, task_id, NOW)
    assert claim
    assert handoff._prepare(sessions, key, task_id, NOW) is None
    await handoff.process_due(sessions, NOW + timedelta(minutes=3))
    sent.assert_awaited_once()
    with sessions() as db:
        assert db.query(TaskComment).count() == 0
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
    monkeypatch.setattr("app.modules.admin.services.usp_release_reconcile.loop", lambda: watch("reconcile"))
    tasks.start_scheduler()
    tasks.start_scheduler()
    await asyncio.sleep(0)
    tasks.stop_scheduler()
    tasks.stop_scheduler()
    await asyncio.sleep(0)
    assert sorted(started) == sorted(stopped) == ["generate", "handoff", "reconcile"]


# 发布使用和产品页相同的读写处理函数，不启动应用或连接微信。
EDITOR = {"id": OWNER.id, "username": OWNER.username, "name": "发布人", "permissions": ["admin"]}


def publish(db, *, actor=EDITOR, dev=True, customer=True, revision=None, customer_text="客户发布稿"):
    from app.modules.admin.api import usp
    revision = revision or usp.get_release("2.11.0", db, actor)["revision"]
    body = usp.ReleaseUpdate(content="审核后研发版", tip="已核对", revision=revision,
                             customer_content=customer_text, publish=dev, publish_customer=customer)
    return usp.put_release("2.11.0", body, db, actor)


def test_publish_both_completes_only_linked_release_once(lab):
    from app.modules.admin.api import usp
    sessions, sent, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
        db.add(Task(id=1591, title="同名另一单", description="独立", created_by="pm",
                    task_type=TaskType.RELEASE, status=TaskStatus.IN_PROGRESS, curr_step_name="发布"))
    with sessions() as db:
        assert usp.get_release("2.11.0", db, EDITOR)["release_task_id"] == "1590"
        saved = publish(db, dev=False, customer=False)
        assert db.get(Task, 1590).status == TaskStatus.IN_PROGRESS
        assert saved["draft_content"] == "审核后研发版" and not saved["content"]
        result = publish(db)
        assert result["completed_release_task_id"] == "1590"
        assert result["content"] == "审核后研发版" and result["customer_content"] == "客户发布稿"
        assert not result["draft_content"] and not result["customer_draft_content"]
        ticket = db.get(Task, 1590)
        assert ticket.status == TaskStatus.RESOLVED and ticket.resolved_at and not ticket.closed_at
        assert db.get(Task, 1591).status == TaskStatus.IN_PROGRESS
        assert db.scalars(select(TaskOperationLog)).one().to_status == "resolved"
        assert "两版" in db.scalars(select(TaskComment)).one().content
        assert ticket.reply_count == 1
        assert db.scalars(select(NotificationOutbox)).one().status == "cancelled"
        assert result["resolved_release_task_id"] == "1590"
    with sessions() as db:
        for response in (usp.get_release("2.11.0", db, EDITOR),
                         publish(db, dev=False, customer=False, customer_text="客户新版"),
                         publish(db, customer_text="客户新版")):
            assert response["resolved_release_task_id"] == "1590"
            assert "completed_release_task_id" not in response
            assert "release_task_id" not in response
            assert response["tip"] == "已核对"
        assert db.get(Task, 1590).reply_count == 1
        assert db.query(TaskOperationLog).count() == db.query(TaskComment).count() == 1
    sent.assert_not_awaited()


@pytest.mark.parametrize("case", ["reopen", "rebound", "later_round"])
def test_completion_hint_only_for_current_binding(lab, case):
    from app.modules.admin.api import usp
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
    with sessions() as db:
        publish(db)
        task = db.get(Task, 1590)
        if case == "reopen":
            task.status = TaskStatus.IN_PROGRESS
            task.curr_step_name = "测试"
        elif case == "rebound":
            task.metadata_info = {"release_version": "2.10.0"}
        else:
            task.step_phase_round += 1
        db.commit()
        assert "resolved_release_task_id" not in usp.get_release("2.11.0", db, EDITOR)


@pytest.mark.parametrize("case,code", [
    ("dev_only", 422), ("customer_only", 422), ("blank", 422), ("stale", 409),
    ("transferred", 403), ("blocked", 422), ("rebound", 409), ("back", 409),
])
def test_rejected_publication_leaves_both_drafts_and_ticket_intact(lab, case, code):
    from fastapi import HTTPException
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
        task = db.get(Task, 1590)
        if case == "transferred":
            task.assigned_to = "other"
        if case == "back":
            task.curr_step_name = "测试"
        if case == "rebound":
            task.metadata_info = {"release_version": "2.10.0"}
        if case == "blocked":
            db.add(Task(id=1592, title="前置", description="未完成", created_by="pm",
                        task_type=TaskType.REQUIREMENT, status=TaskStatus.IN_PROGRESS))
            db.add(TaskRelation(source_task_id=1590, target_task_id=1592, relation_type=RelationType.PREDECESSOR))
    with sessions() as db, pytest.raises(HTTPException) as error:
        publish(db, dev=case != "customer_only", customer=case != "dev_only",
                revision="0"*64 if case=="stale" else None, customer_text=" " if case=="blank" else "客户发布稿")
    assert error.value.status_code == code
    with sessions() as db:
        meta = db.get(UspVersion, "2.11.0").version_meta
        assert "release_state" not in meta and "customer_release_state" not in meta
        assert meta["release_draft"] and meta["customer_release_draft"]
        assert db.get(Task, 1590).status == TaskStatus.IN_PROGRESS
        assert not db.scalar(select(TaskOperationLog)) and not db.scalar(select(TaskComment))


def test_release_completion_insert_failure_rolls_back_publication(lab):
    from sqlalchemy import text
    from fastapi import HTTPException
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
        db.execute(text("CREATE TRIGGER reject_completion BEFORE INSERT ON task_comments "
                        "BEGIN SELECT RAISE(ABORT,'write failure'); END"))
    with sessions() as db, pytest.raises(HTTPException) as error:
        publish(db)
    assert error.value.status_code == 409
    with sessions() as db:
        assert db.get(Task,1590).status == TaskStatus.IN_PROGRESS
        assert not db.get(UspVersion,"2.11.0").version_meta.get("release_state")
        assert not db.scalar(select(TaskOperationLog))


def test_completion_keeps_unrelated_notifications(lab):
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
        for key, kind, task_id in [("other", 5, 1590), ("overdue", 6, 1590),
                                   ("warning", 9, 1590), ("different", 9, 1591)]:
            db.add(NotificationOutbox(id=key, notify_type=kind, task_id=task_id, recipient_id="pm",
                                      scheduled_at=NOW, status="pending", idempotency_key=key))
    with sessions() as db:
        publish(db)
        assert db.get(NotificationOutbox, "other").status == "pending"
        assert db.get(NotificationOutbox, "different").status == "pending"
        assert db.get(NotificationOutbox, "overdue").status == "cancelled"
        assert db.get(NotificationOutbox, "warning").status == "cancelled"


def test_release_publication_history_survives_republish_and_excludes_drafts(lab):
    from app.modules.admin.api import usp
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
    with sessions() as db:
        def history(**kwargs):
            return usp.get_release_history("2.11.0", db=db, actor=EDITOR, **kwargs)

        assert history()["items"] == []
        publish(db, customer_text="首发客户版")
        publish(db, dev=False, customer=False, customer_text="未公开草稿")
        first = history()["items"]
        assert len(first) == 1 and first[0]["customer_content"] == "首发客户版"
        publish(db, customer_text="新版客户稿")
    with sessions() as db:
        page = history(limit=1)
        assert page["items"][0]["customer_content"] == "新版客户稿"
        assert page["items"][0]["tip"] == "已核对"
        assert history(before=page["next_before"])["items"] == first
        assert "未公开草稿" not in str(history())
        assert "customer_content" not in usp.get_release_history("2.11.0", db=db, actor={"permissions": []})["items"][0]


def test_generation_status_is_scoped_to_the_handoff(lab):
    from app.modules.admin.api import usp
    sessions = lab[0]
    with sessions.begin() as db:
        start(db)
        assert usp.get_release_generation_status("2.11.0", 1590, db, EDITOR) == {"status": "pending"}
        assert usp.get_release_generation_status("2.11.0", 1591, db, EDITOR) == {"status": None}
        generation.claim_generation(db)
    with sessions() as db:
        assert usp.get_release_generation_status("2.11.0", 1590, db, EDITOR) == {"status": "running"}


@pytest.mark.asyncio
async def test_legacy_card_only_event_is_retired_without_comment_or_resend(lab):
    sessions, sent, ws = lab
    with sessions.begin() as db:
        start(db)
        db.flush()
        event = db.scalar(select(NotificationOutbox))
        event.status = handoff.CARD_ONLY
        event.payload = {**event.payload, "delivery_status": "sent"}
    await handoff.process_due(sessions, NOW)
    sent.assert_not_awaited()
    ws.assert_not_awaited()
    with sessions() as db:
        assert db.scalar(select(NotificationOutbox)).status == "sent"
        assert not db.scalar(select(TaskComment))
