"""工单评论、摘要和派单写回。仅使用内存 SQLite。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable
from fastapi import HTTPException
from app.models.task import Task, TaskComment, TaskStatus, TaskAgentState
from app.modules.tasks.services import proactive
from app.modules.tasks.services.ticket_service import TicketService
from app.modules.tasks.schemas.ticket import TicketCommentCreate, TicketCommentUpdate
from app.modules.tasks.api import ws

pytestmark = pytest.mark.asyncio


@pytest.fixture
def local(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        for model in (Task, TaskComment, TaskAgentState, proactive.TaskProactivePending):
            conn.exec_driver_sql(str(CreateTable(model.__table__).compile(engine)).replace("BIGINT", "INTEGER"))
    with Session(engine, expire_on_commit=False) as db:
        db.add(Task(id=7, title="test", description="desc", created_by="a", source="ai",
                    status=TaskStatus.NEW, reply_count=4, metadata_info={
                        "ai_summary": "old", "ai_summary_last_comment_id": 4,
                        "ai_summary_at": "old", "ai_summary_public_only": True, "other": 1}))
        for i in range(1, 6):
            db.add(TaskComment(id=i, task_id=8 if i == 3 else 7, content=str(i),
                               created_by="a", is_public=i != 2, reply_to={4: 2, 5: 3}.get(i)))
        db.commit()
        async def run_sync(fn, *args):
            return fn(db, *args)
        adapter = SimpleNamespace(run_sync=run_sync, add=db.add, execute=AsyncMock(side_effect=db.execute),
            scalar=AsyncMock(side_effect=db.scalar), commit=AsyncMock(side_effect=db.commit),
            refresh=AsyncMock(side_effect=db.refresh), delete=AsyncMock(side_effect=db.delete))
        monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={}))
        monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=db.get(Task, 7)))
        monkeypatch.setattr(proactive, "enqueue_comment", AsyncMock())
        yield db, adapter
    engine.dispose()


async def test_public_list_and_quotes(local):
    db, api = local
    rows = await TicketService.get_comments(api, 7)
    assert {r.id for r in rows} == {1, 4, 5}
    assert all(not getattr(r, "quoted", None) for r in rows)
    row = await TicketService.add_comment(api, 7, TicketCommentCreate(content="ok", reply_to=1), "a", {})
    assert row.quoted.content == "1"


@pytest.mark.parametrize("qid", [2, 3, 99])
async def test_invalid_quote_rejected_before_write(local, qid):
    db, api = local
    with pytest.raises(HTTPException) as err:
        await TicketService.add_comment(api, 7, TicketCommentCreate(content="x", reply_to=qid), "a", {})
    assert err.value.status_code == 400
    assert db.query(TaskComment).count() == 5


async def test_private_never_broadcast(local, monkeypatch):
    db, _ = local
    send = AsyncMock()
    monkeypatch.setattr(ws.manager, "broadcast", send)
    await ws.ws_broadcast_comment("comment.created", 7, db.get(TaskComment, 2))
    send.assert_not_awaited()


@pytest.mark.parametrize("action", ["edit", "hide", "delete", "show"])
async def test_summary_invalidation(local, action):
    db, api = local
    if action == "delete":
        await TicketService.delete_comment(api, 1)
    else:
        changes = {"content": "changed"} if action == "edit" else {"is_public": action == "show"}
        row = await TicketService.update_comment(api, 2 if action == "show" else 1, TicketCommentUpdate(**changes), {})
        assert row.is_public == (action != "hide")
    meta = db.get(Task, 7).metadata_info
    assert meta["other"] == 1 and not any(k in meta for k in (
        "ai_summary", "ai_summary_at", "ai_summary_public_only", "ai_summary_last_comment_id"))
    assert meta["ai_summary_revision"]


async def test_edit_after_cursor_preserves_summary(local):
    db, api = local
    await TicketService.update_comment(api, 5, TicketCommentUpdate(content="new"), {})
    assert db.get(Task, 7).metadata_info["ai_summary"] == "old"


async def test_first_summary_rejects_concurrent_edit(local, monkeypatch):
    from app.core import database
    from ai.agents.AiTaskPlatform.handlers import summarize_flow as flow
    db, api = local
    db.get(Task, 7).metadata_info = {}
    db.commit()
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.bind))
    monkeypatch.setattr(flow, "author_display_name", lambda name: name)
    import ai.core.user_profile as profiles
    monkeypatch.setattr(profiles, "resolve_user_profile", AsyncMock(return_value=None))
    async def complete(**kwargs):
        await TicketService.update_comment(api, 1, TicketCommentUpdate(content="corrected"), {})
        return "obsolete"
    agent = flow.SummarizeFlow()
    agent._llm_client = SimpleNamespace(complete=complete)
    result = await agent._summarize_one("7")
    assert result.get("reason") == "stale_summary"
    db.expire_all()
    assert "ai_summary" not in db.get(Task, 7).metadata_info
    agent._llm_client.complete = AsyncMock(return_value="rebuilt")
    rebuilt = await agent._summarize_one("7")
    assert rebuilt["summary"] == "rebuilt"
    assert "corrected" in agent._llm_client.complete.await_args.kwargs["prompt"]
    db.expire_all()
    meta = db.get(Task, 7).metadata_info
    assert meta["ai_summary_public_only"] is True and meta["ai_summary_last_comment_id"] == 5


@pytest.mark.parametrize("expected,current,success", [(None, None, True), (None, "b", False),
                                                     ("a", "b", False), ("b", "b", True)])
async def test_dispatch_request_version(local, expected, current, success):
    from ai.agents.AiDiagnosisPlatform.assigner.pipeline.worker import AssignmentWorker, _dispatch_ticket
    db, _ = local
    task = db.get(Task, 7)
    task.metadata_info = {"dispatch_version": current} if current else {}
    db.commit()
    assert _dispatch_ticket(task).get("dispatch_version") == current
    assert AssignmentWorker._claim_unassigned(db, 7, "u1", expected) == int(success)
    db.refresh(task)
    assert task.assigned_to == ("u1" if success else None)


async def test_redispatch_during_assignment(local, monkeypatch):
    import redis.asyncio as redis
    from app.core import db as database
    from app.models.task_dispatch_log import TaskDispatchLog
    from app.models.task import TaskOperationLog
    from app.modules.tasks.api import task as route
    from ai.agents.AiDiagnosisPlatform.assigner.pipeline import worker
    db, api = local
    for model in (TaskDispatchLog, TaskOperationLog):
        db.connection().exec_driver_sql(str(CreateTable(model.__table__).compile(db.bind)).replace("BIGINT", "INTEGER"))
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.bind))
    monkeypatch.setattr(route, "has_permission_code", lambda *a: True)
    monkeypatch.setattr(route, "get_ticket_roles", AsyncMock())
    monkeypatch.setattr(route, "to_user_id", lambda value: value)
    monkeypatch.setattr(route.NotificationOutboxService, "cancel_task_notifications", lambda *a: None)
    monkeypatch.setattr(route.OperationLogService, "log", AsyncMock())
    monkeypatch.setattr(route, "_add_system_comment", AsyncMock())
    monkeypatch.setattr(redis, "from_url", lambda *a: AsyncMock())
    async def request(preferred, remark=None):
        row = await route.re_dispatch_task(7, route.ReDispatchRequest(preferred_assignee=preferred, remark=remark),
                                           api, {"username": "a", "name": "a"})
        assert {c.id for c in row.comments} == {1, 4, 5}
        return worker._dispatch_ticket(row)
    row = db.get(Task, 7)
    row.assigned_to = "manual-B"
    row.metadata_info = {**row.metadata_info, "dispatch_retry_at": 4102444800}
    db.commit()
    old = await request("a", "  first reason  ")
    assert old["preferred_assignee_remark"] == "first reason"
    assert "dispatch_retry_at" not in row.metadata_info
    assert old["prev_assignee"] == "manual-B"
    new = await request("b")
    assert new["preferred_assignee_remark"] is None
    assert route.OperationLogService.log.await_args_list[0].kwargs["detail"]["remark"] == "first reason"
    assert old["dispatch_version"] != new["dispatch_version"]
    assert new["preferred_assignee"] == "b"
    assert new["prev_assignee"] == "manual-B"
    result = SimpleNamespace(engineer_id="a", engineer_name="a", preferred_id="a", profile={},
                             confidence_score=0.9, decision_type="auto", reasoning="ok", candidates=[],
                             matched_pref=True, name_collision=False, pinyin_match=False)
    runner = worker.AssignmentWorker()
    monkeypatch.setattr(worker, "assign_ticket", AsyncMock(return_value=result))
    monkeypatch.setattr(runner, "_recently_unassignable", lambda *a: False)
    monkeypatch.setattr(runner, "_fetch_prev_assignee", lambda *a: None)
    monkeypatch.setattr(runner, "_schedule_skill_learning", lambda *a: pytest.fail("stale result"))
    await runner._assign_one(old)
    nobody = SimpleNamespace(engineer_id=None, profile={"unassignable": True})
    assert not runner._update_task_assignee(7, nobody, old["dispatch_version"])
    assert not db.query(TaskDispatchLog).count()
    assert not db.query(TaskOperationLog).count()
    result.engineer_id = result.engineer_name = result.preferred_id = "b"
    assert runner._update_task_assignee(7, result, new["dispatch_version"])
    db.expire_all()
    assert db.get(Task, 7).assigned_to == "b"
    assert db.query(TaskDispatchLog).one().assigned_id == "b"
    assert db.query(TaskOperationLog).count() == 1


async def test_log_preview_only_while_public(local, monkeypatch):
    from app.modules.tasks.api import task as route
    from app.models.task import TaskOperationLog, OperationType
    db, api = local
    logs = [TaskOperationLog(id=idx, task_id=7, operator="a", operation_type=OperationType.COMMENT,
                             description="a 添加了评论：" + str(idx), detail=detail)
            for idx, detail in [(1, {"comment_id": 1}), (2, None), (4, None)]]
    monkeypatch.setattr(route.OperationLogService, "list_by_task", AsyncMock(return_value=logs))
    rows = await route.get_task_operation_logs(7, api, {})
    assert rows[0]["description"] == logs[0].description
    assert rows[1]["description"] != logs[1].description
    assert rows[2]["description"] == logs[2].description
    await TicketService.update_comment(api, 1, TicketCommentUpdate(is_public=False), {})
    rows = await route.get_task_operation_logs(7, api, {})
    assert rows[0]["description"] != logs[0].description


async def test_hide_clears_pending_and_public_quote(local):
    db, api = local
    db.add(proactive.TaskProactivePending(task_id=7, comment_ids=[1, 5], ready_at=1))
    db.commit()
    row = db.get(TaskComment, 4)
    row.reply_to = 1
    await TicketService._attach_comment_meta(api, row, {})
    assert row.quoted.content == "1"
    await TicketService.update_comment(api, 1, TicketCommentUpdate(is_public=False), {})
    assert proactive.snapshot(db, 7)["pending_ids"] == [5]
    await TicketService._attach_comment_meta(api, row, {})
    assert row.quoted is None


async def test_stale_form_cannot_restore_server_state(local, monkeypatch):
    from app.modules.tasks.schemas.ticket import TicketUpdate
    from app.modules.tasks.services import ticket_service as ts
    from ai.agents.AiDiagnosisPlatform.assigner.pipeline.worker import AssignmentWorker
    db, api = local
    task = db.get(Task, 7)
    old = dict(task.metadata_info)
    await TicketService.update_comment(api, 1, TicketCommentUpdate(is_public=False), {})
    protected = {"dispatch_version": "v2", "dispatch_retry_at": 200, "prev_assignee": "B",
                 "ai_proactive_claim_token": "new", "ai_participation_mode": "manual",
                 "resolution_gen_state": "confirmed", "resolution_summary": "confirmed",
                 "review_feedbacks": {"u": 5}, "requirement_docs": [{"id": 9}],
                 "usp_version": {"id": 1}, "diagnosis": {"rounds": 2}}
    task.metadata_info = {**task.metadata_info, **protected, "integration": {"ok": True}}
    db.commit()
    monkeypatch.setattr(ts, "identity_keys", lambda x: [x])
    monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
    notify = AsyncMock()
    monkeypatch.setattr(ts.NotificationUtils, "send_ticket_update_notification", notify)
    patch = {**old, **dict.fromkeys(protected, "stale"), "severity": "high", "custom_field": 2}
    for incoming in (patch, None, {}):
        await TicketService.update_ticket(api, 7, TicketUpdate(metadata_info=incoming), operator_id="a")
        db.expire_all()
        meta = task.metadata_info
        assert all(meta[k] == v for k, v in protected.items())
        assert "ai_summary" not in meta and meta["ai_summary_revision"]
        assert meta["integration"] == {"ok": True} and meta["custom_field"] == 2
        assert meta["severity"] == "high"
        assert not AssignmentWorker._claim_unassigned(db, 7, "stale", None)


@pytest.mark.parametrize("action", ["hide", "delete", "edit"])
async def test_fold_revision_and_engineer_note(local, monkeypatch, action):
    from app.core import database
    from ai.agents.AiTaskPlatform.contexts import agent_state as state
    db, api = local
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.bind))
    note = {"note": "check again", "revision": 3}
    db.add(TaskAgentState(task_id=7, covered_comment_id=4, rounds=2,
                          state={"goal": "obsolete", "_public_only": True, state.CORRECTION: note}))
    db.commit()
    old = state.load_state(7)
    assert old["state"]["goal"] == "obsolete"
    if action == "delete":
        await TicketService.delete_comment(api, 1)
    else:
        change = {"is_public": False} if action == "hide" else {"content": "updated"}
        await TicketService.update_comment(api, 1, TicketCommentUpdate(**change), {})
    current = state.load_state(7, include_investigation=True)
    assert current["covered_comment_id"] == 0 and not current["state"]["goal"]
    assert current["correction"] == note
    assert not state.save_state(7, old["state"], 5, 3, old.get("revision"))
    assert state.save_state(7, {"goal": "updated"}, 4, 1, current["revision"])
    assert state.load_state(7, include_investigation=True)["correction"] == note


@pytest.mark.parametrize("mutation", ["hide", "edit", "delete", "new"])
async def test_resolution_input_changes_cancel_old_work(local, monkeypatch, mutation):
    from datetime import datetime, timezone
    from app.core import db as database
    from ai.agents.AiTaskPlatform.services import resolution_worker as worker
    db, api = local
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.bind))
    task = db.get(Task, 7)
    task.metadata_info = {**task.metadata_info, "resolution_gen_state": "pending",
                          "resolution_requested_at": datetime.now(timezone.utc).isoformat(),
                          "resolution_request_id": "abc"}
    db.commit()
    token = worker._claim_request(7, "abc")
    assert token
    if mutation == "new":
        await TicketService.add_comment(api, 7, TicketCommentCreate(content="extra"), "a", {})
    elif mutation == "delete":
        await TicketService.delete_comment(api, 1)
    else:
        changes = {"content": "updated"} if mutation == "edit" else {"is_public": False}
        await TicketService.update_comment(api, 1, TicketCommentUpdate(**changes), {})
    worker._save_resolution_draft(7, "obsolete", "abc", token)
    db.expire_all()
    meta = task.metadata_info
    assert not meta.get("resolution_summary") and not meta.get("resolution_draft")
    assert not meta.get("resolution_claim_token") and meta.get("resolution_gen_state") != "pending"


@pytest.mark.parametrize("state,expected", [("done", ""), ("pending", ""), ("confirmed", "text"), (None, "text")])
async def test_only_final_resolution_is_referenced(local, monkeypatch, state, expected):
    from ai.core import task_adapter
    from app.modules.tasks.api.task import get_resolution_summary
    db, api = local
    monkeypatch.setattr(task_adapter, "SessionLocal", lambda: Session(db.bind))
    task = db.get(Task, 7)
    task.metadata_info = {"resolution_summary": "text", **({"resolution_gen_state": state} if state else {})}
    db.commit()
    assert task_adapter.load_task_context_dict(7)["resolution_summary"] == expected
    if state == "done":
        assert (await get_resolution_summary(7, False, False, api, {}))["resolution_summary"] == "text"
    await TicketService.update_comment(api, 1, TicketCommentUpdate(is_public=False), {})
    assert task.metadata_info.get("resolution_summary", "") == expected


async def test_draft_poll_then_engineer_confirmation(local, monkeypatch):
    from app.core import db as database
    from app.modules.tasks.api.task import get_resolution_summary
    from app.modules.tasks.services import ticket_service as ts
    from ai.agents.AiTaskPlatform.services import resolution_worker as worker
    from ai.core import task_adapter
    db, api = local
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.bind))
    monkeypatch.setattr(task_adapter, "SessionLocal", lambda: Session(db.bind))
    monkeypatch.setattr(worker, "_summarize_resolution", AsyncMock(return_value=("draft", True)))
    monkeypatch.setattr(ts, "spawn_log_cache_cleanup", lambda *_: None)
    monkeypatch.setattr(ts, "_cancel_reminders_safely", lambda *_: None)
    monkeypatch.setattr(ts, "identity_keys", lambda x: [x])
    monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
    await worker._process_one(7, None)  # 兼容旧队列的纯数字工单号
    db.expire_all()
    response = await get_resolution_summary(7, False, False, api, {})
    assert response["status"] == "done" and response["resolution_summary"] == "draft"
    assert task_adapter.load_task_context_dict(7)["resolution_summary"] == ""
    await TicketService.update_ticket_status(api, 7, TaskStatus.RESOLVED, operator_id="a",
                                             resolution_summary="engineer")
    meta = db.get(Task, 7).metadata_info
    assert meta["resolution_gen_state"] == "confirmed" and "resolution_draft" not in meta
    assert task_adapter.load_task_context_dict(7)["resolution_summary"] == "engineer"
    assert (await get_resolution_summary(7, False, True, api, {}))["resolution_summary"] == "engineer"


async def test_repeat_intake_preserves_other_modules(local, monkeypatch):
    from ai.core import task_adapter as adapter
    from app.core import user_identity
    db, _ = local
    row = db.get(Task, 7)
    row.external_id = adapter._external_id_for("test-session")
    meta = {"review_feedbacks": {"me": 5}, "resolution_summary": "legacy", "dispatch_version": "latest",
            "ai_summary_revision": "r", "ai_summary": "valid", "ai_proactive_claim_token": "token",
            "requirement_docs": [{"url": "example"}], "extension": {"custom": 1}}
    row.metadata_info = {**meta, "scenario": "discard", "usp_version_pending": True}
    db.commit()
    monkeypatch.setattr(adapter, "SessionLocal", lambda: Session(db.bind))
    monkeypatch.setattr(user_identity, "to_user_id", lambda raw: raw)
    for name in ("_create_spec_doc_if_absent", "_sync_task_participants", "_fill_usp_default_participant_roles"):
        monkeypatch.setattr(adapter, name, lambda *_: None)
    updated = adapter.upsert_task({"session_id": "test-session", "title": "new", "type": "bug",
                                   "description": "new", "severity": "high",
                                   "usp_version": {"id": "v", "semver": "1.2.3"}}, "a")
    assert updated.id == 7
    assert all(updated.metadata_info[k] == v for k, v in meta.items())
    assert updated.metadata_info["severity"] == "high"
    assert "scenario" not in updated.metadata_info and "usp_version_pending" not in updated.metadata_info


async def test_edit_outside_fold_preserves_state_but_fences_slow_writer(local, monkeypatch):
    from app.core import database
    from ai.agents.AiTaskPlatform.contexts import agent_state as state
    db, api = local
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.bind))
    db.add(TaskAgentState(task_id=7, covered_comment_id=1, rounds=1,
                          state={"goal": "keep", "_public_only": True, "_investigation_v1": [{"comment": 1}]}))
    db.commit()
    old = state.load_state(7)
    await TicketService.update_comment(api, 5, TicketCommentUpdate(content="changed"), {})
    current = state.load_state(7, include_investigation=True)
    assert current["state"]["goal"] == "keep" and current["investigation"] == [{"comment": 1}]
    assert not state.save_state(7, {"goal": "late"}, 5, 2, old["revision"])
    assert not state.save_investigation(7, 5, {"env": "test"}, old["revision"])


@pytest.mark.parametrize("state", ["pending", "done", "confirmed"])
async def test_new_agent_reply_only_invalidates_unconfirmed_resolution(local, monkeypatch, state):
    from app.core import database
    from ai.agents.AiTaskPlatform.contexts import comments
    db, _ = local
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.bind))
    monkeypatch.setattr(comments, "notify_backend_comment_broadcast", lambda *_: None)
    task = db.get(Task, 7)
    task.metadata_info = {"resolution_gen_state": state, "resolution_request_id": "old",
                          "resolution_summary": "text", "custom": 9}
    db.commit()
    assert comments.add_diagnosis_comment_short(7, "reply")
    db.expire_all()
    assert task.metadata_info["custom"] == 9
    assert ("resolution_summary" in task.metadata_info) == (state == "confirmed")


async def test_title_change_cancels_draft_without_wiping_metadata(local, monkeypatch):
    from app.modules.tasks.schemas.ticket import TicketUpdate
    from app.modules.tasks.services import ticket_service as ts
    db, api = local
    task = db.get(Task, 7)
    task.metadata_info = {"resolution_gen_state": "done", "resolution_draft": "obsolete",
                          "requirement_docs": [{"id": 1}], "custom": 2}
    db.commit()
    monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
    monkeypatch.setattr(ts, "identity_keys", lambda x: [x])
    await TicketService.update_ticket(api, 7, TicketUpdate(title="changed"), operator_id="a")
    assert task.metadata_info == {"requirement_docs": [{"id": 1}], "custom": 2}


@pytest.mark.parametrize("case", ["lost_assignee", "lost_principal", "creator", "assignee", "principal", "operator"])
async def test_redispatch_authority_at_write_time(local, monkeypatch, case):
    import redis.asyncio as redis
    from unittest.mock import Mock
    from sqlalchemy import update
    from app.core import user_identity
    from app.models.task_dispatch_log import TaskDispatchLog
    from app.models.task_proxy_relation import TaskProxyRelation
    from app.modules.tasks.api import task as route

    db, api = local
    for model in (TaskProxyRelation, TaskDispatchLog):
        db.connection().exec_driver_sql(str(CreateTable(model.__table__).compile(db.bind)).replace("BIGINT", "INTEGER"))
    ticket = db.get(Task, 7)
    ticket.assigned_to = "owner"
    ticket.metadata_info = {"preferred_assignee_remark": "old note", "keep": 1}
    relation = TaskProxyRelation(task_id=7, agent_id="a", principal_id="principal", relation_status="acknowledged")
    db.add(relation)
    db.commit()
    actor = {"creator": "a", "assignee": "owner", "lost_assignee": "owner",
             "lost_principal": "principal"}.get(case, case)
    user = {"username": actor, "permissions": ["backend:tasks:operate"] if case == "operator" else []}
    monkeypatch.setattr(user_identity, "identity_keys", lambda raw: [raw])
    monkeypatch.setattr(route, "to_user_id", lambda raw: raw)
    cancel = Mock()
    monkeypatch.setattr(route.NotificationOutboxService, "cancel_task_notifications", cancel)
    monkeypatch.setattr(route.OperationLogService, "log", AsyncMock())
    monkeypatch.setattr(route, "_add_system_comment", AsyncMock())
    client = AsyncMock()
    monkeypatch.setattr(redis, "from_url", lambda *a: client)

    # 首次鉴权后、锁行前改变数据库值，让 ORM 对象和请求级角色缓存都停留在旧状态。
    def acquire(stmt):
        if case == "lost_assignee":
            db.execute(update(Task).where(Task.id == 7).values(assigned_to="other")
                       .execution_options(synchronize_session=False))
        elif case == "lost_principal":
            db.execute(update(TaskProxyRelation).where(TaskProxyRelation.task_id == 7)
                       .values(relation_status="declined").execution_options(synchronize_session=False))
        return db.scalar(stmt)

    api.scalar.side_effect = acquire
    payload = route.ReDispatchRequest(preferred_assignee="new", remark="  ")
    cache = route._roles_cache.set({})
    try:
        if case.startswith("lost"):
            with pytest.raises(HTTPException) as err:
                await route.re_dispatch_task(7, payload, api, user)
            assert err.value.status_code == 403
            api.commit.assert_not_awaited()
            client.publish.assert_not_awaited()
            cancel.assert_not_called()
            route.OperationLogService.log.assert_not_awaited()
            assert ticket.assigned_to == ("other" if case == "lost_assignee" else "owner")
            assert ticket.metadata_info == {"preferred_assignee_remark": "old note", "keep": 1}
        else:
            await route.re_dispatch_task(7, payload, api, user)
            client.publish.assert_awaited_once_with("usp:new_ticket", "7")
            assert ticket.assigned_to is None and ticket.metadata_info["prev_assignee"] == "owner"
            assert ticket.metadata_info["keep"] == 1
            assert "preferred_assignee_remark" not in ticket.metadata_info
            assert route.OperationLogService.log.await_args.kwargs["detail"]["remark"] is None
    finally:
        route._roles_cache.reset(cache)


@pytest.mark.parametrize("action", ["hide", "edit", "delete", "unchanged"])
async def test_mention_publication_revision(local, monkeypatch, action):
    from app.core import database
    from app.models.task_agent_reply_origin import TaskAgentReplyOrigin
    from ai.agents.AiTaskPlatform.contexts import comments
    from ai.agents.AiTaskPlatform.contexts.contexts import load_task_context
    from ai.agents.AiTaskPlatform.pipeline import AiTaskAgent
    from ai.core import task_adapter
    from unittest.mock import Mock

    db, api = local
    TaskAgentReplyOrigin.__table__.create(db.bind)
    for module in (database, task_adapter):
        monkeypatch.setattr(module, "SessionLocal", lambda: Session(db.bind))
    broadcast = Mock()
    monkeypatch.setattr(comments, "notify_backend_comment_broadcast", broadcast)
    if action != "hide":
        await TicketService.update_comment(api, 1, TicketCommentUpdate(content="initial"), {})
    ctx = load_task_context("7")
    if action == "delete":
        await TicketService.delete_comment(api, 1)
    elif action != "unchanged":
        change = {"is_public": False} if action == "hide" else {"content": "new"}
        await TicketService.update_comment(api, 1, TicketCommentUpdate(**change), {})
    task = db.get(Task, 7)
    task.metadata_info = {**task.metadata_info, "resolution_gen_state": "pending"}
    db.commit()
    db.refresh(task)
    count = task.reply_count

    def publish():
        return AiTaskAgent._add_diagnosis_comment_short(
            7, "answer", trigger="mention", expected_revision=ctx.discussion_revision)
    if action == "unchanged":
        assert ctx.discussion_revision == task.metadata_info["ai_summary_revision"]
        cid = publish()
        broadcast.assert_called_once_with(7, cid)
        db.refresh(task)
        assert task.reply_count == count + 1
    else:
        with pytest.raises(comments.StaleDiscussion):
            publish()
        broadcast.assert_not_called()
        assert db.query(TaskComment).filter_by(content="answer").count() == 0
        assert db.query(TaskAgentReplyOrigin).count() == 0
        db.expire_all()
        assert task.metadata_info["resolution_gen_state"] == "pending"
        assert task.reply_count == count


@pytest.mark.parametrize("cached", [True, False])
async def test_visibility_event_uses_locked_value(local, monkeypatch, cached):
    from sqlalchemy import update
    from app.modules.tasks.api import task as route

    db, api = local
    row = db.get(TaskComment, 1 if cached else 2)
    db.execute(update(TaskComment).where(TaskComment.id == row.id).values(
        is_public=not cached).execution_options(synchronize_session=False))
    db.commit()
    assert row.is_public is cached
    created, deleted = AsyncMock(), AsyncMock()
    monkeypatch.setattr(route, "ws_broadcast_comment", created)
    monkeypatch.setattr(route, "ws_broadcast_comment_deleted", deleted)
    await route.update_comment(row.id, TicketCommentUpdate(is_public=cached), api, {"username": "a"})
    if cached:
        created.assert_awaited_once_with("comment.created", 7, row)
        deleted.assert_not_awaited()
    else:
        deleted.assert_awaited_once_with(7, row.id)
        created.assert_not_awaited()


@pytest.mark.parametrize("submit", [True, False])
async def test_draft_changed_while_waiting_for_lock(local, monkeypatch, submit):
    from sqlalchemy import update
    from app.models.task import TaskType
    from app.modules.tasks.api import task as route
    from app.modules.tasks.services import ticket_service

    db, api = local
    task = db.get(Task, 7)
    task.status, task.task_type = TaskStatus.DRAFT, TaskType.BUG
    task.metadata_info = dict(steps_to_reproduce="1", expected_result="2", actual_result="3")
    db.commit()
    # 首次读到草稿后，另一个请求已经提交，处理人也已响应。
    with Session(db.bind) as other:
        other.execute(update(Task).where(Task.id == 7).values(
            status=TaskStatus.IN_PROGRESS, assigned_to="engineer", title="已提交"))
        other.commit()
    assert task.status == TaskStatus.DRAFT
    monkeypatch.setattr(route, "user_matches", lambda *_: True)
    monkeypatch.setattr(route, "ws_broadcast_task_updated", AsyncMock())
    monkeypatch.setattr(route.OperationLogService, "log", AsyncMock())
    monkeypatch.setattr(route.NotificationUtils, "send_ticket_create_notification", AsyncMock())
    monkeypatch.setattr(ticket_service, "_publish_new_ticket_to_assigner", AsyncMock())
    with pytest.raises(HTTPException) as error:
        if submit:
            await route.submit_ticket_draft(7, None, api, {"username": "a"})
        else:
            await route.update_ticket_draft(7, route.TicketDraftUpdate(title="过期修改"), api, {"username": "a"})
    assert error.value.status_code == 400
    api.commit.assert_not_awaited()
    route.OperationLogService.log.assert_not_awaited()
    route.NotificationUtils.send_ticket_create_notification.assert_not_awaited()
    ticket_service._publish_new_ticket_to_assigner.assert_not_awaited()
    route.ws_broadcast_task_updated.assert_not_awaited()
    db.refresh(task)
    assert (task.status, task.assigned_to, task.title) == (TaskStatus.IN_PROGRESS, "engineer", "已提交")


@pytest.mark.parametrize("change", [{"assigned_to": "new_owner"}, {"status": TaskStatus.CLOSED},
                                    {"curr_step_id": 12}])
async def test_status_rechecks_locked_ticket(local, monkeypatch, change):
    from unittest.mock import Mock
    from sqlalchemy import update
    from app.modules.tasks.api import task as route
    from app.modules.tasks.services import ticket_service
    db, api = local
    task = db.get(Task, 7)
    task.source = "manual"
    task.assigned_to = "owner"
    task.status = TaskStatus.IN_PROGRESS
    db.commit()
    roles = SimpleNamespace(is_creator=False, is_assignee=True, is_principal=False)
    monkeypatch.setattr(route, "get_ticket_roles", AsyncMock(return_value=roles))
    monkeypatch.setattr(route, "get_all_policies", AsyncMock(return_value={}))
    monkeypatch.setattr(route, "_check_relation_block", AsyncMock(return_value=[]))
    monkeypatch.setattr(route, "ws_broadcast_task_updated", AsyncMock())
    monkeypatch.setattr(route.OperationLogService, "log", AsyncMock())
    monkeypatch.setattr(route, "_add_system_comment", AsyncMock())
    monkeypatch.setattr(route, "_reload_ticket_with_comments", AsyncMock(return_value=task))
    monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
    monkeypatch.setattr(ticket_service.NotificationUtils, "send_ticket_update_notification", AsyncMock())
    monkeypatch.setattr(ticket_service, "_cancel_reminders_safely", Mock())
    monkeypatch.setattr(ticket_service, "spawn_log_cache_cleanup", Mock())

    async def refresh(obj, **kwargs):
        assert kwargs["with_for_update"] is True
        with Session(db.bind) as other:
            other.execute(update(Task).where(Task.id == 7).values(**change))
            other.commit()
        db.refresh(obj, **kwargs)

    api.refresh.side_effect = refresh
    request = SimpleNamespace(headers={}, json=AsyncMock(return_value={"pause_reason": "pending"}))

    actor = {"username": "owner", "permissions": []}
    with pytest.raises(HTTPException) as err:
        if "curr_step_id" in change:
            await route.complete_task_step(7, SimpleNamespace(), api, actor)
        else:
            await route.update_task_status(7, "pending_requested", None, api, actor, request)
    assert err.value.status_code == 409
    api.commit.assert_not_awaited()
    TicketService._notify_principal_key.assert_not_awaited()
    assert "pause_reason" not in task.metadata_info


async def test_redispatch_rechecks_step0_under_lock(local, monkeypatch):
    from unittest.mock import Mock
    from sqlalchemy import update
    from app.modules.tasks.api import task as route
    from app.models.task_dispatch_log import TaskDispatchLog
    import redis.asyncio as redis

    db, api = local
    db.connection().exec_driver_sql("CREATE TABLE users (id TEXT PRIMARY KEY, name TEXT)")
    db.connection().exec_driver_sql(str(CreateTable(TaskDispatchLog.__table__).compile(db.bind)).replace("BIGINT", "INTEGER"))
    db.commit()
    monkeypatch.setattr(route, "get_ticket_roles", AsyncMock(return_value=SimpleNamespace(is_creator=True)))
    monkeypatch.setattr(route, "to_user_id", lambda x: x)
    monkeypatch.setattr(route.NotificationOutboxService, "cancel_task_notifications", Mock())
    monkeypatch.setattr(route.OperationLogService, "log", AsyncMock())
    monkeypatch.setattr(route, "_add_system_comment", AsyncMock())
    client = AsyncMock()
    monkeypatch.setattr(redis, "from_url", lambda *a: client)

    def acquire(stmt):
        assert stmt._for_update_arg is not None
        with Session(db.bind) as other:
            other.execute(update(Task).where(Task.id == 7).values(assigned_to="named"))
            other.add(TaskDispatchLog(task_id=7, dispatch_round=1, assigned_id="named", preferred_id="named", matched_pref=True))
            other.commit()
        return db.scalar(stmt)

    api.scalar.side_effect = acquire

    with pytest.raises(HTTPException) as err:
        await route.re_dispatch_task(7, route.ReDispatchRequest(preferred_assignee="another"),
                                     api, {"username": "a", "permissions": ["backend:tasks:operate"]})
    assert err.value.status_code == 400 and "named" in err.value.detail
    assert db.get(Task, 7).assigned_to == "named"
    client.publish.assert_not_awaited()
    route.NotificationOutboxService.cancel_task_notifications.assert_not_called()


@pytest.mark.parametrize("source, initial, explicit, eligible", [
    ("ai", TaskStatus.DRAFT, False, True),
    ("manual", TaskStatus.NEW, True, True),
    ("manual", TaskStatus.NEW, False, False),
    ("ai", TaskStatus.PENDING, True, False),
])
async def test_start_dispatch_after_commit(local, monkeypatch, source, initial, explicit, eligible):
    from app.models.task import TaskType
    from app.modules.tasks.services import ticket_service
    from app.core import db as database
    from app.models.task import TaskStep
    from ai.agents.AiDiagnosisPlatform.assigner.pipeline.worker import AssignmentWorker

    db, api = local
    task = db.get(Task, 7)
    task.source = source
    db.connection().exec_driver_sql(str(CreateTable(TaskStep.__table__).compile(db.bind)).replace("BIGINT", "INTEGER"))
    task.status = initial
    task.task_type = TaskType.BUG
    task.assigned_to = None
    db.commit()
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.bind))
    monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
    monkeypatch.setattr(ticket_service.NotificationUtils, "send_ticket_update_notification", AsyncMock())

    published = []

    async def emitted(task_id):
        published.append((task_id, api.commit.await_count))

    emit = AsyncMock(side_effect=emitted)
    monkeypatch.setattr(ticket_service, "_publish_new_ticket_to_assigner", emit)
    await TicketService.update_ticket_status(api, 7, TaskStatus.IN_PROGRESS, auto_dispatch=explicit)
    assert task.status == TaskStatus.IN_PROGRESS
    assert published == ([(7, 1)] if eligible else [])
    assert (7 in AssignmentWorker()._get_pending_ids()) == eligible
    assert (AssignmentWorker._get_ticket_by_id(7) is not None) == eligible
    if eligible:
        version = task.metadata_info["dispatch_version"]
        before = dict(task.metadata_info)
        await TicketService.update_ticket_status(api, 7, TaskStatus.IN_PROGRESS, auto_dispatch=explicit)
        db.refresh(task)
        assert task.metadata_info == before
        assert published == [(7, 1)]
        TicketService._notify_principal_key.assert_awaited_once()
        assert 7 in AssignmentWorker()._get_pending_ids()
        assert AssignmentWorker._get_ticket_by_id(7)["dispatch_version"] == version
        assert not AssignmentWorker._claim_unassigned(db, 7, "old", None)
        assert AssignmentWorker._claim_unassigned(db, 7, "new", version)
        assert not AssignmentWorker._claim_unassigned(db, 7, "other", version)


async def test_manual_assignment_retires_start_request(local, monkeypatch):
    from unittest.mock import Mock
    from app.modules.tasks.services import ticket_service

    db, api = local
    task = db.get(Task, 7)
    task.status = TaskStatus.IN_PROGRESS
    task.metadata_info = {"dispatch_start_version": "v1", "dispatch_version": "v1", "other": 1}
    db.commit()
    monkeypatch.setattr(ticket_service, "_cancel_reminders_safely", Mock())
    monkeypatch.setattr(ticket_service, "to_user_id", lambda value: value)
    result = await TicketService.assign_ticket(api, 7, "manual")
    api.refresh.assert_awaited_once_with(task, with_for_update=True)
    assert result.assigned_to == "manual"
    assert result.metadata_info == {"dispatch_version": "v1", "other": 1}


@pytest.mark.parametrize("race", ["cooldown", "started", "claimed", "already_assigned"])
async def test_repeat_start_uses_locked_state(local, monkeypatch, race):
    from sqlalchemy import update
    from app.modules.tasks.api import task as route
    from app.modules.tasks.services import ticket_service

    db, api = local
    task = db.get(Task, 7)
    task.source = "manual"
    task.status = TaskStatus.NEW if race == "started" else TaskStatus.IN_PROGRESS
    task.assigned_to = "worker" if race == "already_assigned" else None
    task.curr_step_id = 12
    meta = {"dispatch_version": "v1", "other": 1}
    if race in ("cooldown", "claimed"):
        meta["dispatch_start_version"] = "v1"
    task.metadata_info = meta
    db.commit()
    roles = SimpleNamespace(is_creator=True, is_assignee=False, is_principal=False)
    monkeypatch.setattr(route, "get_ticket_roles", AsyncMock(return_value=roles))
    monkeypatch.setattr(route, "get_all_policies", AsyncMock(return_value={}))
    monkeypatch.setattr(route, "_check_relation_block", AsyncMock(return_value=[]))
    monkeypatch.setattr(route, "ws_broadcast_task_updated", AsyncMock())
    monkeypatch.setattr(route.OperationLogService, "log", AsyncMock())
    monkeypatch.setattr(route, "_add_system_comment", AsyncMock())
    monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
    monkeypatch.setattr(ticket_service.NotificationUtils, "send_ticket_update_notification", AsyncMock())
    monkeypatch.setattr(ticket_service, "_publish_new_ticket_to_assigner", AsyncMock())

    expected = dict(meta)
    if race == "cooldown":
        expected["dispatch_retry_at"] = 4102444800
    elif race == "claimed":
        expected.pop("dispatch_start_version")
    elif race == "started":
        expected["dispatch_start_version"] = "v1"
    owner = "worker" if race in ("claimed", "already_assigned") else None

    async def refresh(obj, **kwargs):
        assert kwargs["with_for_update"] is True
        with Session(db.bind) as other:
            other.execute(update(Task).where(Task.id == 7).values(
                metadata_info=expected, assigned_to=owner, status=TaskStatus.IN_PROGRESS))
            other.commit()
        db.refresh(obj, **kwargs)

    api.refresh.side_effect = refresh
    request = SimpleNamespace(headers={}, json=AsyncMock(return_value={"auto_dispatch": True}))
    call = route.update_task_status(7, "in_progress", None, api, {"username": "a", "permissions": []}, request)
    if race in ("started", "claimed"):
        with pytest.raises(HTTPException) as err:
            await call
        assert err.value.status_code == 409
    else:
        result = await call
        assert {c.id for c in result.comments} == {1, 4, 5}
    db.refresh(task)
    assert task.assigned_to == owner
    assert task.metadata_info == expected
    ticket_service._publish_new_ticket_to_assigner.assert_not_awaited()
    TicketService._notify_principal_key.assert_not_awaited()
    route.ws_broadcast_task_updated.assert_not_awaited()
    route.OperationLogService.log.assert_not_awaited()
    route._add_system_comment.assert_not_awaited()


@pytest.mark.parametrize("manual", [True, False])
async def test_active_start_is_retired_by_assignment_or_pause(local, monkeypatch, manual):
    from unittest.mock import Mock
    from app.core import user_identity
    from app.modules.tasks.services import ticket_service
    from ai.agents.AiDiagnosisPlatform.assigner.pipeline.worker import AssignmentWorker

    db, api = local
    task = db.get(Task, 7)
    task.status = TaskStatus.IN_PROGRESS
    task.curr_step_id = 12
    task.metadata_info = {"dispatch_start_version": "v1", "dispatch_version": "v1", "other": 1}
    db.commit()
    monkeypatch.setattr(user_identity, "to_user_id", lambda value: value)
    monkeypatch.setattr(ticket_service, "_cancel_reminders_safely", Mock())
    monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
    monkeypatch.setattr(ticket_service.NotificationUtils, "send_ticket_update_notification", AsyncMock())
    monkeypatch.setattr(ticket_service, "_publish_new_ticket_to_assigner", AsyncMock())

    if manual:
        await TicketService.update_ticket_status(api, 7, TaskStatus.IN_PROGRESS, assigned_to="human")
    else:
        await TicketService.update_ticket_status(api, 7, TaskStatus.PENDING)
        assert task.status == TaskStatus.PENDING
        await TicketService.update_ticket_status(api, 7, TaskStatus.IN_PROGRESS)
    db.refresh(task)
    assert task.status == TaskStatus.IN_PROGRESS
    assert task.assigned_to == ("human" if manual else None)
    assert task.metadata_info == {"dispatch_version": "v1", "other": 1}
    assert not AssignmentWorker._claim_unassigned(db, 7, "late", "v1")
    ticket_service._publish_new_ticket_to_assigner.assert_not_awaited()
