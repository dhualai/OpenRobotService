import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.models.notification import NotificationOutbox
from app.models.task import Task, TaskOperationLog, TaskStep, TaskType
from backend.tests.test_usp_weekly_release import api, database, run, ticket_for


URL = "/api/admin/usp/versions/2.11.1/release-task"


def remove_normal_stages(database):
    with Session(database.engine) as db:
        db.query(TaskStep).filter(TaskStep.task_type == TaskType.RELEASE, TaskStep.sequence >= 0).delete()
        db.commit()


def stages(db):
    return list(db.scalars(select(TaskStep).where(TaskStep.task_type == TaskType.RELEASE, TaskStep.sequence >= 0)
                           .order_by(TaskStep.sequence, TaskStep.id)))


def test_read_lists_only_normal_release_stages_and_configured_manager(database, api):
    client, actor = api
    response = client.get(URL)
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["steps"] == [{"id": "101", "step_name": "版本规划"}, {"id": "102", "step_name": "发布验证"}]
    assert state["product_manager"] == {"id": "pm", "name": "产品经理"}
    assert state["can_generate"] and not state["using_default_steps"]


def test_missing_stages_get_previews_defaults_without_database_writes(database, api):
    remove_normal_stages(database)
    writes = []

    def record(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    event.listen(database.engine, "before_cursor_execute", record)
    try:
        state = api[0].get(URL).json()
    finally:
        event.remove(database.engine, "before_cursor_execute", record)
    assert state["can_generate"] and state["using_default_steps"]
    assert state["steps"] == [{"id": f"default:{index}", "step_name": name}
                              for index, name in enumerate(("规划", "构建", "测试", "发布"), 1)]
    assert writes == []
    with Session(database.engine) as db:
        assert stages(db) == []
        assert not list(db.scalars(select(Task)))


def test_manual_send_starts_at_selected_stage_assigns_manager_and_records_actor(database, api):
    response = api[0].post(URL, json={"step_id": "102"})
    assert response.status_code == 200, response.text
    assert response.json()["task"]["step_name"] == "发布验证"
    with Session(database.engine) as db:
        ticket = ticket_for(db)
        assert ticket.curr_step_id == 102 and ticket.assigned_to == "pm"
        assert ticket.created_by == "pm"
        log = db.scalars(select(TaskOperationLog)).one()
        assert log.operator == "pm" and log.detail["step_id"] == 102
        notice = db.scalars(select(NotificationOutbox)).one()
        assert notice.task_id == ticket.id and notice.recipient_id == "pm" and notice.status == "pending"
        assert [(step.id, step.step_name) for step in stages(db)] == [(101, "版本规划"), (102, "发布验证")]


def test_manual_send_initializes_missing_stages_and_uses_selected_default(database, api):
    remove_normal_stages(database)
    response = api[0].post(URL, json={"step_id": "default:3"})
    assert response.status_code == 200, response.text
    assert response.json()["task"]["step_name"] == "测试"
    with Session(database.engine) as db:
        assert [step.step_name for step in stages(db)] == ["规划", "构建", "测试", "发布"]
        assert db.get(TaskStep, 100).sequence == -1
        assert db.get(TaskStep, 103).task_type == TaskType.FEATURE
    run(database)
    with Session(database.engine) as db:
        assert len(stages(db)) == 4
        assert ticket_for(db).curr_step_name == "测试"
        assert len(list(db.scalars(select(Task)))) == 5


def test_scheduler_initializes_defaults_once_when_only_waiting_stages_exist(database):
    remove_normal_stages(database)
    run(database)
    run(database)
    with Session(database.engine) as db:
        assert [step.step_name for step in stages(db)] == ["规划", "构建", "测试", "发布"]
        assert ticket_for(db).curr_step_name == "规划"
        assert len(list(db.scalars(select(NotificationOutbox)))) == 5


@pytest.mark.parametrize("step_id", ["100", "103", "9999", "default:2"])
def test_rejects_waiting_other_type_unknown_or_stale_default_stage(database, api, step_id):
    response = api[0].post(URL, json={"step_id": step_id})
    assert response.status_code == 409, response.text
    with Session(database.engine) as db:
        assert not list(db.scalars(select(Task)))
        assert not list(db.scalars(select(NotificationOutbox)))


def test_default_option_survives_scheduler_initialization_but_does_not_reset_existing_ticket(database, api):
    remove_normal_stages(database)
    assert api[0].get(URL).json()["using_default_steps"]
    run(database)
    with Session(database.engine) as db:
        ticket = ticket_for(db)
        task_id = str(ticket.id)
        ticket.assigned_to = "next-handler"
        ticket.curr_step_name = "人工推进"
        db.commit()
    response = api[0].post(URL, json={"step_id": "default:4"})
    assert response.status_code == 200, response.text
    assert response.json()["task"]["id"] == task_id
    assert response.json()["task"]["step_name"] == "人工推进"
    assert response.json()["task"]["assignee_id"] == "next-handler"
    with Session(database.engine) as db:
        assert len(list(db.scalars(select(NotificationOutbox)))) == 5


def test_default_stage_choice_resolves_after_another_version_initialized_defaults(database, api):
    remove_normal_stages(database)
    client, actor = api
    assert client.post(URL, json={"step_id": "default:1"}).status_code == 200
    response = client.post("/api/admin/usp/versions/2.11.2/release-task", json={"step_id": "default:4"})
    assert response.status_code == 200, response.text
    assert response.json()["task"]["step_name"] == "发布"


def test_initialization_and_ticket_are_rolled_back_if_notification_fails(database, api):
    remove_normal_stages(database)

    def fail_notice(mapper, connection, notice):
        raise RuntimeError("notification insert failed")

    event.listen(NotificationOutbox, "before_insert", fail_notice)
    try:
        with pytest.raises(RuntimeError, match="notification insert failed"):
            api[0].post(URL, json={"step_id": "default:2"})
    finally:
        event.remove(NotificationOutbox, "before_insert", fail_notice)
    with Session(database.engine) as db:
        assert stages(db) == []
        assert not list(db.scalars(select(Task)))
        assert not list(db.scalars(select(TaskOperationLog)))


def test_noneditor_cannot_initialize_or_send(database, api):
    remove_normal_stages(database)
    client, actor = api
    actor["permissions"] = []
    assert not client.get(URL).json()["can_generate"]
    assert client.post(URL, json={"step_id": "default:1"}).status_code == 403
    with Session(database.engine) as db:
        assert stages(db) == []


def test_invalid_choice_does_not_persist_initialization(database, api):
    remove_normal_stages(database)
    assert api[0].post(URL, json={"step_id": "9999"}).status_code == 409
    with Session(database.engine) as db:
        assert stages(db) == []
        assert not list(db.scalars(select(Task)))


def test_selected_stage_id_preserves_bigint_precision(database, api):
    with Session(database.engine) as db:
        db.add(TaskStep(id=9007199254740993, task_type=TaskType.RELEASE, step_name="大 ID 阶段", sequence=2))
        db.commit()
    response = api[0].post(URL, json={"step_id": "9007199254740993"})
    assert response.status_code == 200, response.text
    with Session(database.engine) as db:
        assert ticket_for(db).curr_step_id == 9007199254740993


@pytest.mark.parametrize("body", [{"step_id": "-1"}, {"step_id": "102", "assigned_to": "other"}])
def test_stage_request_rejects_malformed_id_and_forged_recipient(database, api, body):
    assert api[0].post(URL, json=body).status_code == 422
    with Session(database.engine) as db:
        assert not list(db.scalars(select(Task)))


def test_history_cannot_be_sent_or_initialize_stages(database, api):
    from app.models.usp_version import UspVersion

    remove_normal_stages(database)
    with Session(database.engine) as db:
        db.add(UspVersion(version_id="2.11.0", document_ids=[], members=[], updated_by="editor",
                          version_meta={"origin": "manual", "development_start": "2026-12-07T09:00:00+08:00"}))
        db.commit()
    response = api[0].post("/api/admin/usp/versions/2.11.0/release-task", json={"step_id": "default:1"})
    assert response.status_code == 409, response.text
    with Session(database.engine) as db:
        assert stages(db) == []
        assert not list(db.scalars(select(Task)))
