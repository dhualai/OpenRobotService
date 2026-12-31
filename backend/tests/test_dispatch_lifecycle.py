"""派单到关单的本地事务回归。使用真实 SQL，隔离外部目录、通知、Redis 和模型。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import redis.asyncio as redis
from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from ai.agents.AiDiagnosisPlatform.assigner.pipeline.worker import AssignmentWorker as Worker
from ai.agents.AiTaskPlatform.services import resolution_worker
from ai.core import task_adapter
from app.core import db as database, user_identity
from app.models.task import Task, TaskOperationLog, TaskStatus, TaskStep, TaskType
from app.models.task_dispatch_log import TaskDispatchLog
from app.modules.tasks.api import task as route
from app.modules.tasks.schemas.ticket import TicketCreate, TicketUpdate
from app.modules.tasks.services import ticket_service as service
from app.modules.tasks.services.ticket_service import TicketService
from backend.tests.test_task_p1_regressions import local

pytestmark = pytest.mark.asyncio
ACTOR = {"username": "a", "permissions": []}
PAYLOAD = {"session_id": "smoke", "title": "Original", "description": "Bug", "type": "bug",
           "steps_to_reproduce": "open", "expected_result": "ok", "actual_result": "error"}


@pytest.fixture
def flow(local, monkeypatch):
    db, api = local
    for model in (TaskStep, TaskDispatchLog, TaskOperationLog):
        ddl = str(CreateTable(model.__table__).compile(db.bind))
        db.connection().exec_driver_sql(ddl.replace("BIGINT", "INTEGER"))
    db.add(TaskStep(id=11, task_type=TaskType.BUG, sequence=0, step_name="确认"))
    db.commit()
    api.flush = AsyncMock(side_effect=db.flush)
    api.in_transaction = lambda: True
    api.rollback = AsyncMock(side_effect=db.rollback)
    for module in (database, task_adapter):
        monkeypatch.setattr(module, "SessionLocal", lambda: Session(db.bind))
    for name in ("_log_task_creation", "_create_spec_doc_if_absent", "_sync_task_participants",
                 "_fill_usp_default_participant_roles"):
        monkeypatch.setattr(task_adapter, name, Mock())
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(side_effect=lambda _, tid: db.get(Task, tid)))
    monkeypatch.setattr(TicketService, "_notify_principal_key", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "identity_keys", lambda x: [x])
    monkeypatch.setattr(service, "_cancel_reminders_safely", Mock())
    monkeypatch.setattr(service, "spawn_log_cache_cleanup", Mock())
    for module in (service, user_identity, route):
        monkeypatch.setattr(module, "to_user_id", lambda x: x)
    monkeypatch.setattr(service, "project_default_participants", lambda *a: [])
    monkeypatch.setattr(service.NotificationUtils, "send_ticket_update_notification", AsyncMock())
    monkeypatch.setattr(service.NotificationUtils, "send_ticket_create_notification", AsyncMock())
    monkeypatch.setattr(service, "_publish_new_ticket_to_assigner", AsyncMock())
    roles = SimpleNamespace(is_related=True, is_creator=True, is_assignee=True, is_principal=False)
    monkeypatch.setattr(route, "get_ticket_roles", AsyncMock(return_value=roles))
    monkeypatch.setattr(route, "_build_step_notify_users", AsyncMock(return_value=[]))
    monkeypatch.setattr(route, "_actor_side", lambda *a: None)
    monkeypatch.setattr(route, "get_role_prefix", lambda *a: "")
    monkeypatch.setattr(route, "ws_broadcast_task_updated", AsyncMock())
    monkeypatch.setattr(route.OperationLogService, "log", AsyncMock())
    monkeypatch.setattr(route, "_add_system_comment", AsyncMock())
    monkeypatch.setattr(route, "user_matches", lambda actor, uid: actor["username"] == uid)
    return db, api


def claim(db, task):
    assert task.id in Worker()._get_pending_ids()
    item = Worker._get_ticket_by_id(task.id)
    version = item["dispatch_version"]
    result = SimpleNamespace(engineer_id="worker", engineer_name="worker", preferred_id=None, profile={},
                             confidence_score=0.9, decision_type="auto", reasoning="ok", candidates=[],
                             matched_pref=False, name_collision=False, pinyin_match=False)
    assert Worker._update_task_assignee(task.id, result, version)
    assert not Worker._update_task_assignee(task.id, result, version)
    assert db.query(TaskDispatchLog).count() == 1
    db.refresh(task)


@pytest.mark.parametrize("case", ["ai", "assigned", "return"])
async def test_lifecycle(flow, case, monkeypatch):
    db, api = flow
    if case == "ai":
        task = db.get(Task, task_adapter.upsert_task(PAYLOAD, "a").id)
    else:
        body = TicketCreate(title="Test ticket", description="Test bug", ticket_type=TaskType.BUG,
                            assigned_to="worker")
        task = await TicketService.create_ticket(api, body, "a", {})
    if case == "return":
        await TicketService.update_ticket_status(api, task.id, TaskStatus.NEW)
        await TicketService.update_ticket(api, task.id, TicketUpdate(assigned_to="a", operation_type="return"),
                                          operator_id="worker")
        await TicketService.update_ticket_status(api, task.id, TaskStatus.IN_PROGRESS, auto_dispatch=True)
        assert not task.assigned_to
        service._publish_new_ticket_to_assigner.assert_awaited_once_with(task.id)
    if case != "assigned":
        claim(db, task)
    assert task.assigned_to == "worker" and task.curr_step_id == 11 and task.curr_step_endtime
    await route.respond_task(task.id, route.RespondRequest(curr_step_id=None), api,
                             {"username": "worker", "permissions": []})
    assert task.status == TaskStatus.IN_PROGRESS and task.curr_step_agreed
    await TicketService.assign_ticket(api, task.id, "other")
    monkeypatch.setattr(resolution_worker, "_summarize_resolution", AsyncMock(return_value=("draft", True)))
    await resolution_worker._process_one(task.id, None)
    db.refresh(task)
    draft = await route.get_resolution_summary(task.id, False, False, api, ACTOR)
    assert draft["status"] == "done" and draft["resolution_summary"] == "draft"
    assert task_adapter.load_task_context_dict(task.id)["resolution_summary"] == ""
    await TicketService.update_ticket_status(api, task.id, TaskStatus.RESOLVED, resolution_summary="confirmed")
    assert task.status == TaskStatus.RESOLVED and task.resolved_at
    await TicketService.update_ticket_status(api, task.id, TaskStatus.CLOSED)
    db.refresh(task)
    assert task.status == TaskStatus.CLOSED and task.assigned_to == "other"
    assert task.closed_at and "resolution_draft" not in task.metadata_info
    assert task_adapter.load_task_context_dict(task.id)["resolution_summary"] == "confirmed"
    assert task.id not in Worker()._get_pending_ids()


@pytest.mark.parametrize("draft", [False, True])
@pytest.mark.parametrize("status", [TaskStatus.NEW, TaskStatus.IN_PROGRESS, TaskStatus.CLOSED])
async def test_late_intake_does_not_overwrite_work(flow, draft, status):
    db, _ = flow
    task = db.get(Task, task_adapter.upsert_task(PAYLOAD, "a").id)
    task.status, task.assigned_to = status, "engineer"
    db.commit()
    task_adapter.upsert_task({**PAYLOAD, "title": "late", "assigned_to": "another"}, "a", draft=draft)
    db.refresh(task)
    assert (task.title, task.curr_step_id, task.assigned_to) == ("Original", 11, "engineer")


@pytest.mark.parametrize("change", [
    *({"status": state} for state in (TaskStatus.RESOLVED, TaskStatus.CANCELED, TaskStatus.ARCHIVED,
                                      TaskStatus.ARCHIVING, TaskStatus.UNSOLVABLE, TaskStatus.CLOSED)),
    {"assigned_to": "winner"},
    {"metadata_info": {"dispatch_version": "other", "preferred_assignee": "winner"}},
])
async def test_redispatch_after_concurrent_change(flow, change, monkeypatch):
    db, api = flow
    monkeypatch.setattr(route, "has_permission_code", lambda *a: True)
    monkeypatch.setattr(redis, "from_url", lambda *a: AsyncMock())
    cancel = Mock()
    monkeypatch.setattr(route.NotificationOutboxService, "cancel_task_notifications", cancel)

    def acquire(stmt):
        with Session(db.bind) as other:
            other.execute(update(Task).where(Task.id == 7).values(**change))
            other.commit()
        return db.scalar(stmt)

    api.scalar.side_effect = acquire
    with pytest.raises(HTTPException) as err:
        await route.re_dispatch_task(7, route.ReDispatchRequest(preferred_assignee="x"), api, ACTOR)
    assert err.value.status_code == 409
    cancel.assert_not_called()
    api.commit.assert_not_awaited()


@pytest.mark.parametrize("change", [
    {"status": TaskStatus.CLOSED}, {"assigned_to": "winner"},
    {"metadata_info": {"dispatch_version": "another"}},
])
async def test_put_rechecks_before_reassign(flow, change):
    db, api = flow
    task = db.get(Task, 7)
    task.status, task.assigned_to = TaskStatus.IN_PROGRESS, "a"
    db.commit()

    def refresh(obj, **kwargs):
        with Session(db.bind) as other:
            other.execute(update(Task).where(Task.id == 7).values(**change))
            other.commit()
        db.refresh(obj, **kwargs)

    api.refresh.side_effect = refresh
    with pytest.raises(HTTPException) as err:
        await route.update_task(7, TicketUpdate(assigned_to="stale"), api, ACTOR)
    assert err.value.status_code == 409
    api.commit.assert_not_awaited()


@pytest.mark.parametrize("case", ["null", "pause", "return"])
async def test_version_fences(flow, case):
    db, api = flow
    task = db.get(Task, 7)
    task.status = TaskStatus.IN_PROGRESS
    task.metadata_info = {"dispatch_version": "v1", "dispatch_start_version": "v1", "other": 1}
    db.commit()
    if case == "return":
        await TicketService.update_ticket_status(api, 7, TaskStatus.NEW)
    elif case == "pause":
        for status in (TaskStatus.PENDING, TaskStatus.IN_PROGRESS):
            await TicketService.update_ticket(api, 7, TicketUpdate(status=status), operator_id="a")
    else:
        await TicketService.update_ticket(api, 7, TicketUpdate(assigned_to=None), operator_id="a")
    assert task.metadata_info["other"] == 1
    assert Worker._claim_unassigned(db, 7, "old", "v1") == int(case == "null")


@pytest.mark.parametrize("new_owner", ["a", "engineer"])
async def test_assignment_after_return_wins_over_delayed_auto_start(flow, new_owner):
    db, api = flow
    task = db.get(Task, 7)
    await TicketService.update_ticket(api, 7, TicketUpdate(assigned_to="a", operation_type="return"))
    await TicketService.update_ticket(api, 7, TicketUpdate(assigned_to=new_owner, operation_type="reassign"))
    await TicketService.update_ticket_status(api, 7, TaskStatus.IN_PROGRESS, auto_dispatch=True)
    assert task.assigned_to == new_owner
    assert "dispatch_return_owner" not in task.metadata_info
    service._publish_new_ticket_to_assigner.assert_not_awaited()


async def test_unclaimed_retry_keeps_first_step_and_refreshes_input(flow):
    db, _ = flow
    first = task_adapter.upsert_task(PAYLOAD, "a")
    second = task_adapter.upsert_task({**PAYLOAD, "description": "supplement"}, "a")
    assert first.id == second.id
    assert second.description == "supplement" and second.curr_step_id == 11
    assert second.curr_step_endtime == first.curr_step_endtime
    claim(db, db.get(Task, second.id))


async def test_return_waits_for_explicit_start_and_old_result_stays_invalid(flow):
    db, api = flow
    task = db.get(Task, 7)
    task.status = TaskStatus.IN_PROGRESS
    task.task_type = TaskType.BUG
    task.metadata_info = {"dispatch_version": "old", "dispatch_start_version": "old", "custom": 1}
    db.commit()
    await TicketService.update_ticket_status(api, 7, TaskStatus.NEW)
    assert 7 not in Worker()._get_pending_ids()
    await TicketService.update_ticket_status(api, 7, TaskStatus.IN_PROGRESS, auto_dispatch=True)
    assert not Worker._claim_unassigned(db, 7, "wrong", "old")
    claim(db, task)
    assert task.metadata_info["custom"] == 1
    assert "dispatch_waiting_start" not in task.metadata_info


@pytest.mark.parametrize("current", [TaskStatus.IN_PROGRESS, TaskStatus.RESOLVED, TaskStatus.CLOSED])
async def test_late_return_after_restart_or_finish_is_rejected(flow, current):
    db, api = flow
    task = db.get(Task, 7)
    task.status, task.assigned_to = current, "winner"
    db.commit()
    with pytest.raises(HTTPException) as err:
        await TicketService.update_ticket(api, 7, TicketUpdate(assigned_to="a", operation_type="return"))
    assert err.value.status_code == 409
    api.commit.assert_not_awaited()
    db.refresh(task)
    assert task.status == current and task.assigned_to == "winner"


async def test_late_intake_cannot_reassign_a_returned_ticket(flow):
    db, api = flow
    task = db.get(Task, task_adapter.upsert_task(PAYLOAD, "a").id)
    task.status = TaskStatus.IN_PROGRESS
    db.commit()
    await TicketService.update_ticket_status(api, task.id, TaskStatus.NEW)
    task_adapter.upsert_task({**PAYLOAD, "title": "late", "assigned_to": "late"}, "a")
    db.refresh(task)
    assert task.title == "Original" and task.assigned_to is None
    assert task.id not in Worker()._get_pending_ids()
