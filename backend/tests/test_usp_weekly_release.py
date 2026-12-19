import asyncio
from datetime import datetime, timezone
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import BigInteger, Column, Integer, MetaData, String, Table, create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.notification import NotificationOutbox
from app.models.ors_version import OrsVersion
from app.models.task import OperationType, RelationType, Task, TaskOperationLog, TaskRelation, TaskStatus, TaskStep, TaskType
from app.models.usp_version import UspVersion, UspVersionMember
from app.modules.admin.api import usp


MONDAY = datetime(2026, 12, 14, 1, tzinfo=timezone.utc)


@pytest.fixture
def database(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    metadata = MetaData()
    for model in (UspVersion, UspVersionMember, OrsVersion, Task, TaskRelation, TaskStep, TaskOperationLog, NotificationOutbox):
        table = model.__table__.to_metadata(metadata)
        for column in table.columns:
            if isinstance(column.type, BigInteger):
                column.type = Integer()
    users = Table("users", metadata, Column("id", String, primary_key=True), Column("username", String),
                  Column("name", String), Column("status", String), Column("department_id", String),
                  Column("usp_product_visible", Integer))
    metadata.create_all(engine)
    with Session(engine) as db:
        db.execute(users.insert(), [{"id": "pm", "username": "product-manager", "name": "产品经理",
                                    "status": "active", "department_id": usp.KB_DEPT_ID, "usp_product_visible": 1}])
        db.add(UspVersion(version_id="2.11.1", members_configured=True, updated_by="editor", document_ids=[],
                          members=[{"role": "产品经理", "user_id": "pm", "updated_by": "editor"}],
                          version_meta={"origin": "manual", "development_start": "2026-12-14T09:00:00+08:00"}))
        db.add(UspVersionMember(version_id="2.11.1", role="产品经理", user_id="pm", updated_by="editor"))
        db.add_all([TaskStep(id=100, task_type=TaskType.RELEASE, step_name="等待外部条件", sequence=-1),
                    TaskStep(id=101, task_type=TaskType.RELEASE, step_name="版本规划", sequence=0),
                    TaskStep(id=102, task_type=TaskType.RELEASE, step_name="发布验证", sequence=1),
                    TaskStep(id=103, task_type=TaskType.FEATURE, step_name="其他类型", sequence=0)])
        db.commit()
    worker = importlib.import_module("app.modules.admin.services.usp_version_tasks")
    monkeypatch.setattr(worker, "SessionLocal", lambda: Session(engine, autoflush=False))
    yield SimpleNamespace(engine=engine, users=users, worker=worker, root=tmp_path)
    engine.dispose()


def run(database, instant=MONDAY):
    database.worker.run_once(now=instant, kb_root=database.root)


def ticket_for(db, version_id="2.11.1"):
    return db.scalars(select(Task).where(Task.metadata_info["usp_version"]["id"].as_string() == version_id)).one()


def test_monday_nine_creates_existing_release_workflow_and_transactional_notification(database):
    run(database)
    with Session(database.engine) as db:
        ticket = ticket_for(db)
        assert ticket.task_type == TaskType.RELEASE
        assert ticket.status == TaskStatus.IN_PROGRESS
        assert ticket.assigned_to == "pm"
        assert ticket.curr_step_id == 101
        assert ticket.curr_step_name == "版本规划"
        assert ticket.metadata_info["usp_version"] == {"id": "2.11.1", "semver": "2.11.1"}
        assert ticket.metadata_info["release_version"] == "2.11.1"
        assert ticket.source == "manual"
        assert ticket.external_id.startswith("usp-version:")
        assert ticket.created_by == "system:usp-weekly"
        notice = db.scalars(select(NotificationOutbox).where(NotificationOutbox.task_id == ticket.id)).one()
        assert notice.task_id == ticket.id and notice.recipient_id == "pm"
        assert notice.notify_type == 5 and notice.status == "pending"
        log = db.scalars(select(TaskOperationLog).where(TaskOperationLog.task_id == ticket.id)).one()
        assert log.task_id == ticket.id and log.operation_type == OperationType.CREATE


def test_before_monday_nine_only_prepares_planned_versions_not_previous_week(database):
    run(database, datetime(2026, 12, 14, 0, 59, 59, tzinfo=timezone.utc))
    with Session(database.engine) as db:
        assert {ticket.metadata_info["week_start"] for ticket in db.scalars(select(Task))} == {
            "2026-12-14T09:00:00+08:00", "2026-12-21T09:00:00+08:00",
            "2026-12-28T09:00:00+08:00", "2027-01-04T09:00:00+08:00",
        }
        assert len(list(db.scalars(select(NotificationOutbox)))) == 4


def test_retry_and_restart_reuse_ticket_even_after_it_is_closed(database):
    run(database)
    with Session(database.engine) as db:
        ticket = ticket_for(db)
        ticket.status = TaskStatus.CLOSED
        db.commit()
    run(database)
    run(database, datetime(2026, 12, 18, 4, tzinfo=timezone.utc))
    with Session(database.engine) as db:
        assert ticket_for(db).status == TaskStatus.CLOSED
        assert len(list(db.scalars(select(NotificationOutbox)))) == 5
        assert len(list(db.scalars(select(TaskOperationLog)))) == 5


@pytest.mark.parametrize("reason", ["missing", "inactive", "outside_department", "multiple"])
def test_invalid_configuration_does_not_generate_unassigned_or_wrongly_assigned_ticket(database, reason):
    with Session(database.engine) as db:
        if reason == "missing":
            db.query(UspVersionMember).delete()
            db.get(UspVersion, "2.11.1").members = []
        elif reason == "inactive":
            db.execute(database.users.update().values(status="inactive"))
        elif reason == "outside_department":
            db.execute(database.users.update().values(department_id="other"))
        elif reason == "multiple":
            db.execute(database.users.insert().values(id="pm2", username="second", name="第二位产品经理", status="active", department_id=usp.KB_DEPT_ID))
            db.add(UspVersionMember(version_id="2.11.1", role="产品经理", user_id="pm2", updated_by="editor"))
        db.commit()
    run(database)
    with Session(database.engine) as db:
        assert not list(db.scalars(select(Task)))
        assert not list(db.scalars(select(NotificationOutbox)))


def test_catchup_ignores_history_and_ors_and_respects_manual_version(database):
    with Session(database.engine) as db:
        row = db.get(UspVersion, "2.11.1")
        row.version_id = "2.11.9"
        db.query(UspVersionMember).update({"version_id": "2.11.9"})
        db.add(UspVersion(version_id="2.11.0", document_ids=[], updated_by="editor", members=[],
                          version_meta={"origin": "manual", "development_start": "2026-12-07T09:00:00+08:00"}))
        db.add(OrsVersion(version_id="ors:1.1.2", document_ids=[], updated_by="editor", members=[]))
        db.commit()
    run(database, datetime(2026, 12, 18, 4, tzinfo=timezone.utc))
    with Session(database.engine) as db:
        ticket = ticket_for(db, "2.11.9")
        assert ticket.metadata_info["usp_version"]["id"] == "2.11.9"
        assert {ticket.project_name for ticket in db.scalars(select(Task))} == {"USP产品"}
        assert not db.scalar(select(Task.id).where(Task.metadata_info["usp_version"]["id"].as_string() == "2.11.0"))


def test_notification_insert_failure_rolls_back_ticket_then_retry_succeeds(database):
    def fail_notice(mapper, connection, notice):
        raise RuntimeError("notification insert failed")

    event.listen(NotificationOutbox, "before_insert", fail_notice)
    try:
        run(database)
    finally:
        event.remove(NotificationOutbox, "before_insert", fail_notice)
    with Session(database.engine) as db:
        assert not list(db.scalars(select(Task)))
        assert not list(db.scalars(select(TaskOperationLog)))
    run(database)
    with Session(database.engine) as db:
        assert len(list(db.scalars(select(Task)))) == 5
        assert len(list(db.scalars(select(NotificationOutbox)))) == 5


def test_each_new_week_creates_one_ticket_without_regenerating_previous_weeks(database):
    run(database)
    with Session(database.engine) as db:
        existing = {ticket.id for ticket in db.scalars(select(Task))}
    run(database, datetime(2026, 12, 21, 1, tzinfo=timezone.utc))
    with Session(database.engine) as db:
        assert existing < {ticket.id for ticket in db.scalars(select(Task))}
        assert len(list(db.scalars(select(Task)))) == 6
        assert len(list(db.scalars(select(NotificationOutbox)))) == 6


def test_configuration_can_be_completed_after_monday_and_then_generates_automatically(database):
    with Session(database.engine) as db:
        db.execute(database.users.update().values(status="inactive"))
        db.commit()
    run(database)
    with Session(database.engine) as db:
        assert not list(db.scalars(select(Task)))
        db.execute(database.users.update().values(status="active"))
        db.commit()
    run(database)
    with Session(database.engine) as db:
        assert ticket_for(db).assigned_to == "pm"


def test_version_rename_keeps_ticket_and_manual_progress_while_updating_version_link(database):
    run(database)
    with Session(database.engine) as db:
        ticket = ticket_for(db)
        task_id = ticket.id
        ticket.status = TaskStatus.PENDING
        ticket.assigned_to = "next-handler"
        row = db.get(UspVersion, "2.11.1")
        row.version_id = "2.11.9"
        row.version_meta = {**row.version_meta, "previous_ids": ["2.11.1"]}
        db.query(UspVersionMember).filter(UspVersionMember.version_id == "2.11.1").update({"version_id": "2.11.9"})
        db.commit()
    run(database)
    with Session(database.engine) as db:
        ticket = ticket_for(db, "2.11.9")
        assert ticket.id == task_id and ticket.status == TaskStatus.PENDING
        assert ticket.assigned_to == "next-handler"
        assert ticket.metadata_info["usp_version"] == {"id": "2.11.9", "semver": "2.11.9"}
        assert ticket.metadata_info["release_version"] == "2.11.9"
        assert len(list(db.scalars(select(NotificationOutbox)))) == 5


def test_database_unique_key_prevents_duplicate_weekly_ticket(database):
    run(database)
    with Session(database.engine) as db:
        key = ticket_for(db).external_id
        db.add(Task(title="duplicate", description="duplicate", created_by="system:usp-weekly",
                    source="manual", external_id=key, task_type=TaskType.RELEASE))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
        assert len(list(db.scalars(select(Task)))) == 5
        assert len(list(db.scalars(select(NotificationOutbox)))) == 5


def test_legacy_physical_version_key_is_resolved_before_building_ticket(database):
    with Session(database.engine) as db:
        db.get(UspVersion, "2.11.1").version_id = "v2.11.1"
        db.query(UspVersionMember).update({"version_id": "v2.11.1"})
        db.commit()
    run(database)
    with Session(database.engine) as db:
        assert ticket_for(db).metadata_info["usp_version"]["id"] == "2.11.1"


@pytest.fixture
def api(database, monkeypatch):
    app = FastAPI()
    app.include_router(usp.router, prefix="/api/admin")
    actor = {"id": "pm", "username": "product-manager", "permissions": ["frontend:kb:write"]}

    def get_db():
        with Session(database.engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[usp.get_db] = get_db
    app.dependency_overrides[usp.get_current_active_user_from_token] = lambda: actor
    monkeypatch.setattr(usp.version_schedule, "utcnow", lambda: MONDAY)
    monkeypatch.setattr(usp.kb_browse, "KB_ROOT", database.root)
    with TestClient(app) as client:
        yield client, actor


def test_manual_trigger_and_read_reuse_existing_detail_and_do_not_duplicate(database, api):
    client, actor = api
    assert client.get("/api/admin/usp/versions/2.11.1/release-task").json()["task"] is None
    with Session(database.engine) as db:
        assert not list(db.scalars(select(Task)))
    response = client.post("/api/admin/usp/versions/2.11.1/release-task")
    assert response.status_code == 200, response.text
    task_id = response.json()["task"]["id"]
    assert response.json()["task"]["subtasks"] == []
    assert response.json()["task"]["step_name"] == "版本规划"
    assert client.post("/api/admin/usp/versions/2.11.1/release-task").json()["task"]["id"] == task_id
    assert client.get("/api/admin/usp/versions/2.11.1/release-task").json()["task"]["id"] == task_id
    actor["permissions"] = []
    assert client.post("/api/admin/usp/versions/2.11.1/release-task").status_code == 403


def test_release_lists_only_direct_requirement_and_defect_children_with_their_own_status(database, api):
    run(database)
    with Session(database.engine) as db:
        release = ticket_for(db)
        other_release = ticket_for(db, "2.11.2")

        def add_child(parent, title, kind, status, relation=RelationType.SUBTASK):
            child = Task(title=title, description="", created_by="dev", task_type=kind, status=status)
            db.add(child)
            db.flush()
            db.add(TaskRelation(source_task_id=parent.id, target_task_id=child.id, relation_type=relation))
            return child

        requirement = add_child(release, "路径优化", TaskType.REQUIREMENT, TaskStatus.PENDING)
        bug = add_child(release, "地图闪退", TaskType.BUG, TaskStatus.RESOLVED)
        fix = add_child(release, "基线修复", TaskType.FIX, TaskStatus.CLOSED)
        add_child(release, "其他类型", TaskType.FEATURE, TaskStatus.NEW)
        add_child(release, "前置需求", TaskType.REQUIREMENT, TaskStatus.NEW, RelationType.PREDECESSOR)
        add_child(release, "重复缺陷", TaskType.BUG, TaskStatus.NEW, RelationType.DUPLICATE)
        add_child(release, "未提交的草稿", TaskType.BUG, TaskStatus.DRAFT)
        add_child(requirement, "下一级缺陷", TaskType.BUG, TaskStatus.NEW)
        add_child(other_release, "其他版本需求", TaskType.REQUIREMENT, TaskStatus.NEW)
        requirement_id, bug_id, fix_id = requirement.id, bug.id, fix.id
        db.commit()

    client, actor = api
    actor["permissions"] = []
    url = "/api/admin/usp/versions/2.11.1/release-task"
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["subtasks"] == [
        {"id": str(requirement_id), "ticket_type": "requirement", "title": "路径优化", "status": "pending"},
        {"id": str(bug_id), "ticket_type": "bug", "title": "地图闪退", "status": "resolved"},
        {"id": str(fix_id), "ticket_type": "fix", "title": "基线修复", "status": "closed"},
    ]
    with Session(database.engine) as db:
        db.get(Task, requirement_id).status = TaskStatus.IN_PROGRESS
        db.commit()
    assert client.get(url).json()["task"]["subtasks"][0]["status"] == "in_progress"


def test_release_combines_explicit_version_and_child_links_without_duplicates(database, api):
    run(database)
    with Session(database.engine) as db:
        release = ticket_for(db)
        version = db.get(UspVersion, "2.11.1")
        version.version_meta = {**version.version_meta, "previous_ids": ["2.10.9"]}
        binding = {"usp_version": {"id": "release-123", "semver": "v2.11.1"}}

        def add(title, kind, meta, status=TaskStatus.NEW):
            ticket = Task(title=title, description="", created_by="dev", task_type=kind, status=status, metadata_info=meta)
            db.add(ticket)
            db.flush()
            return ticket.id

        requirement = add("只选版本", TaskType.REQUIREMENT, binding, TaskStatus.IN_PROGRESS)
        add("仅有版本号 ID", TaskType.BUG, {"usp_version": {"id": "2.11.1"}})
        add("改号前的绑定", TaskType.FIX, {"usp_version": {"semver": "2.10.9"}})
        both = add("两种关联", TaskType.BUG, binding)
        pending = add("版本待定", TaskType.FIX, {**binding, "usp_version_pending": True})
        for child_id in (both, pending):
            db.add(TaskRelation(source_task_id=release.id, target_task_id=child_id, relation_type=RelationType.SUBTASK))
        add("其他版本", TaskType.BUG, {"usp_version": {"id": "2.11.2", "semver": "2.11.2"}})
        add("普通版本文本", TaskType.BUG, {"version": "2.11.1"})
        add("非需求类型", TaskType.FEATURE, binding)
        add("草稿", TaskType.REQUIREMENT, binding, TaskStatus.DRAFT)
        db.commit()

    client, _ = api
    url = "/api/admin/usp/versions/2.11.1/release-task"
    items = client.get(url).json()["task"]["subtasks"]
    assert [item["title"] for item in items] == ["只选版本", "仅有版本号 ID", "改号前的绑定", "两种关联"]
    assert items[0]["status"] == "in_progress"
    with Session(database.engine) as db:
        db.get(Task, requirement).metadata_info = {"usp_version": {"id": "2.11.2", "semver": "2.11.2"}}
        db.commit()
    assert "只选版本" not in [item["title"] for item in client.get(url).json()["task"]["subtasks"]]
    other = client.get("/api/admin/usp/versions/2.11.2/release-task").json()
    assert [item["title"] for item in other["task"]["subtasks"]] == ["只选版本", "其他版本"]


def test_version_binding_is_visible_before_release_exists_without_creating_relations(database, api):
    with Session(database.engine) as db:
        db.add(Task(title="提前绑定", description="", created_by="dev", task_type=TaskType.FIX,
                    metadata_info={"usp_version": {"id": "2.11.1", "semver": "2.11.1"}}))
        db.commit()
    client, _ = api
    url = "/api/admin/usp/versions/2.11.1/release-task"
    state = client.get(url).json()
    assert state["task"] is None and state["can_generate"]
    assert [item["title"] for item in state["subtasks"]] == ["提前绑定"]
    assert client.post(url).json()["task"]["subtasks"] == state["subtasks"]
    with Session(database.engine) as db:
        assert db.scalar(select(TaskRelation.id)) is None


def test_manual_trigger_allows_future_version_and_product_access_is_required(database, api):
    client, actor = api
    run(database)
    assert client.post("/api/admin/usp/versions/2.11.2/release-task").status_code == 200
    with Session(database.engine) as db:
        db.execute(database.users.update().values(usp_product_visible=0))
        db.commit()
    assert client.get("/api/admin/usp/versions/2.11.1/release-task").status_code == 403


def test_independent_same_week_version_cannot_steal_an_existing_release_task(database, api):
    run(database)
    with Session(database.engine) as db:
        db.execute(database.users.insert().values(id="pm2", username="second", name="另一版本产品经理", status="active", department_id=usp.KB_DEPT_ID))
        db.add(UspVersion(version_id="2.11.9", members_configured=True, members=[], updated_by="editor", document_ids=[],
                          version_meta={"origin": "manual", "development_start": "2026-12-14T09:00:00+08:00", "manual_updated_at": "2026-12-14T10:00:00+08:00"}))
        db.add(UspVersionMember(version_id="2.11.9", role="产品经理", user_id="pm2", updated_by="editor"))
        db.commit()
    client, actor = api
    assert client.get("/api/admin/usp/versions/2.11.9/release-task").json()["task"] is None
    response = client.post("/api/admin/usp/versions/2.11.9/release-task")
    assert response.status_code == 200, response.text
    run(database)
    with Session(database.engine) as db:
        ticket = ticket_for(db)
        assert ticket.metadata_info["usp_version"]["id"] == "2.11.1"
        assert ticket.assigned_to == "pm"
        assert ticket_for(db, "2.11.9").assigned_to == "pm2"
        assert len(list(db.scalars(select(NotificationOutbox)))) == 6


@pytest.mark.parametrize("delivery,ok,retryable", [
    ({"status": "delivered"}, True, False),
    ({"status": "failed", "error_code": "NO_OPEN_ID"}, False, False),
    ({"status": "failed", "errcode": -1}, False, True),
])
def test_outbox_dispatch_waits_for_real_create_notification_result(monkeypatch, delivery, ok, retryable):
    from app.modules.tasks.services.ticket_service import TicketService
    from app.services.notification_outbox_service import NotificationOutboxService
    from app.utils.notification_utils import NotificationUtils

    ticket = SimpleNamespace(id=42, title="USP 本周版本单", project_name="USP产品", assigned_to="pm",
                             created_by="system:usp-weekly", deadline_at=None, status=TaskStatus.IN_PROGRESS)
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    monkeypatch.setattr(TicketService, "_get_user_map", AsyncMock(return_value={"pm": "产品经理"}))
    send = AsyncMock(return_value={"data": {"recipients": [{"user_name": "pm", **delivery}]}})
    monkeypatch.setattr(NotificationUtils, "send_ticket_create_notification", send)

    result = asyncio.run(NotificationOutboxService.dispatch({"id": "notice", "notify_type": 5, "task_id": 42, "recipient_id": "pm"}))
    assert result["ok"] is ok and result["retryable"] is retryable
    assert send.await_args.kwargs["wait"] is True
    assert send.await_args.kwargs["user_names"] == ["pm"]


@pytest.mark.parametrize("assigned_to,status", [("other", TaskStatus.IN_PROGRESS), ("pm", TaskStatus.CLOSED)])
def test_new_ticket_notice_is_not_sent_after_reassignment_or_completion(monkeypatch, assigned_to, status):
    from app.modules.tasks.services.ticket_service import TicketService
    from app.services.notification_outbox_service import NotificationOutboxService
    from app.utils.notification_utils import NotificationUtils

    ticket = SimpleNamespace(id=42, title="USP 本周版本单", project_name="USP产品", assigned_to=assigned_to,
                             created_by="system:usp-weekly", deadline_at=None, status=status)
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=ticket))
    send = AsyncMock()
    monkeypatch.setattr(NotificationUtils, "send_ticket_create_notification", send)
    result = asyncio.run(NotificationOutboxService.dispatch({"notify_type": 5, "task_id": 42, "recipient_id": "pm"}))
    assert not result["ok"] and not result["retryable"]
    send.assert_not_called()


def test_create_notification_wait_true_returns_transport_result(monkeypatch):
    from app.utils.notification_utils import NotificationUtils

    response = {"data": {"recipients": [{"user_name": "pm", "status": "delivered"}]}}
    monkeypatch.setattr(NotificationUtils, "simplify_title", AsyncMock(return_value="USP 版本单"))
    monkeypatch.setattr(NotificationUtils, "instantiate_template", Mock(return_value={"template": "new_ticket"}))
    send = AsyncMock(return_value=response)
    monkeypatch.setattr(NotificationUtils, "send_notification", send)
    result = asyncio.run(NotificationUtils.send_ticket_create_notification(
        ticket_id=42, title="USP 本周版本单", project_name="USP产品", operator="系统任务", user_names=["pm"], wait=True,
    ))
    assert result == response
    send.assert_awaited_once()
