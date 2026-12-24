from datetime import datetime, timezone

import pytest
from sqlalchemy import event, select
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models.notification import NotificationOutbox
from app.models.task import Task, TaskOperationLog, TaskStatus, TaskType
from app.models.usp_version import UspVersion, UspVersionMember
from app.modules.admin.api import usp
from backend.tests.test_usp_weekly_release import DEPARTMENT_ID, MONDAY, api, database, run


def ticket_for(db, version_id):
    return db.scalar(select(Task).where(Task.metadata_info["usp_version"]["id"].as_string() == version_id))


def configure(client, version_id, *bindings):
    response = client.put(f"/api/admin/usp/versions/{version_id}/members", json={"items": [
        {"role": role, "user_id": user_id} for role, user_id in bindings
    ]})
    assert response.status_code == 200, response.text


def test_future_versions_inherit_the_whole_team_and_get_individual_release_tickets(database, api):
    client, actor = api
    configure(client, "2.11.1", ("产品经理", "pm"), ("负责人", "pm"), ("研发", "pm"))
    run(database)
    with Session(database.engine) as db:
        tickets = list(db.scalars(select(Task)))
        assert {ticket.metadata_info["usp_version"]["id"] for ticket in tickets} == {
            "2.11.1", "2.11.2", "2.11.3", "3.0.0", "3.0.1",
        }
        assert all(ticket.assigned_to == "pm" and ticket.curr_step_id == 101 for ticket in tickets)
        assert len({ticket.external_id for ticket in tickets}) == 5
        assert len(list(db.scalars(select(NotificationOutbox)))) == 5
        assert len(list(db.scalars(select(TaskOperationLog)))) == 5
        for version_id in ("2.11.2", "2.11.3", "3.0.0", "3.0.1"):
            row = db.get(UspVersion, version_id)
            assert {(member["role"], member["user_id"]) for member in row.members} == {
                ("产品经理", "pm"), ("负责人", "pm"), ("研发", "pm"),
            }
            assert row.version_meta["members_inherited_from"] == "2.11.1"
            assert row.version_meta["release_task_key"] == ticket_for(db, version_id).external_id
            assert {(member.role, member.user_id) for member in db.scalars(
                select(UspVersionMember).where(UspVersionMember.version_id == version_id)
            )} == {("产品经理", "pm"), ("负责人", "pm"), ("研发", "pm")}
        assert ticket_for(db, "2.11.2").deadline_at == datetime(2026, 12, 28, 1)


def test_team_changes_apply_forward_until_the_next_explicit_configuration(database, api):
    client, actor = api
    run(database)
    with Session(database.engine) as db:
        db.execute(database.users.insert().values(id="pm2", username="second", name="新产品经理", status="active", department_id=DEPARTMENT_ID))
        db.commit()
    configure(client, "2.11.2", ("产品经理", "pm2"), ("研发", "pm2"))
    configure(client, "2.11.1", ("产品经理", "pm"), ("负责人", "pm"))
    with Session(database.engine) as db:
        assert {member["role"] for member in db.get(UspVersion, "2.11.1").members} == {"产品经理", "负责人"}
        for version_id in ("2.11.2", "2.11.3", "3.0.0", "3.0.1"):
            assert {member["user_id"] for member in db.get(UspVersion, version_id).members} == {"pm2"}
        assert "members_inherited_from" not in db.get(UspVersion, "2.11.2").version_meta
        assert db.get(UspVersion, "2.11.3").version_meta["members_inherited_from"] == "2.11.2"
        assert ticket_for(db, "2.11.2").assigned_to == "pm"


def test_explicit_empty_configuration_stops_inheritance_and_missing_manager_retries(database, api):
    client, actor = api
    with Session(database.engine) as db:
        db.query(UspVersionMember).delete()
        db.get(UspVersion, "2.11.1").members = []
        db.commit()
    run(database)
    configure(client, "2.11.2")
    configure(client, "2.11.1", ("产品经理", "pm"))
    run(database)
    with Session(database.engine) as db:
        assert {ticket.metadata_info["usp_version"]["id"] for ticket in db.scalars(select(Task))} == {"2.11.1"}
        assert db.get(UspVersion, "2.11.3").members == []
        assert db.get(UspVersion, "2.11.3").members_configured
    configure(client, "2.11.2", ("产品经理", "pm"))
    run(database)
    with Session(database.engine) as db:
        assert len(list(db.scalars(select(Task)))) == 5


def test_future_manual_trigger_only_creates_selected_version_and_monday_reuses_it(database, api):
    client, actor = api
    response = client.post("/api/admin/usp/versions/2.11.2/release-task")
    assert response.status_code == 200, response.text
    task_id = response.json()["task"]["id"]
    with Session(database.engine) as db:
        assert len(list(db.scalars(select(Task)))) == 1
        ticket = ticket_for(db, "2.11.2")
        ticket.status = TaskStatus.PENDING
        ticket.assigned_to = "manual-handler"
        db.commit()
    run(database)
    run(database, datetime(2026, 12, 21, 1, tzinfo=timezone.utc))
    with Session(database.engine) as db:
        ticket = ticket_for(db, "2.11.2")
        assert str(ticket.id) == task_id and ticket.status == TaskStatus.PENDING
        assert ticket.assigned_to == "manual-handler"
        assert len(list(db.scalars(select(Task)))) == 6
        assert len(list(db.scalars(select(NotificationOutbox)))) == 6


def test_future_rename_retains_ticket_and_does_not_reintroduce_old_version(database, api):
    client, actor = api
    run(database)
    with Session(database.engine) as db:
        task_id = ticket_for(db, "2.11.2").id
    response = client.patch("/api/admin/usp/versions/2.11.2", json={"version_id": "2.11.8"})
    assert response.status_code == 200, response.text
    run(database)
    with Session(database.engine) as db:
        assert db.get(UspVersion, "2.11.2") is None
        assert ticket_for(db, "2.11.8").id == task_id
        assert ticket_for(db, "2.11.2") is None
        assert len(list(db.scalars(select(Task)))) == 5


def test_one_version_notification_failure_does_not_block_other_planned_tickets(database, api):
    client, actor = api
    with Session(database.engine) as db:
        db.execute(database.users.insert().values(id="pm2", username="second", name="新产品经理", status="active", department_id=DEPARTMENT_ID))
        usp.version_schedule.sync_versions(db, MONDAY, database.root)
        db.commit()
    configure(client, "2.11.3", ("产品经理", "pm"))
    configure(client, "2.11.2", ("产品经理", "pm2"))

    def fail_notice(mapper, connection, notice):
        if notice.recipient_id == "pm2":
            raise RuntimeError("planned notification insert failed")

    event.listen(NotificationOutbox, "before_insert", fail_notice)
    try:
        run(database)
    finally:
        event.remove(NotificationOutbox, "before_insert", fail_notice)
    with Session(database.engine) as db:
        assert ticket_for(db, "2.11.2") is None
        assert len(list(db.scalars(select(Task)))) == 4
        assert len(list(db.scalars(select(TaskOperationLog)))) == 4
        assert len(list(db.scalars(select(NotificationOutbox)))) == 4
    run(database)
    with Session(database.engine) as db:
        assert ticket_for(db, "2.11.2").assigned_to == "pm2"
        assert len(list(db.scalars(select(Task)))) == 5


def test_existing_weekly_ticket_is_adopted_without_duplicate_or_reassignment(database):
    with Session(database.engine) as db:
        db.add(Task(title="已存在周版本单", description="existing", created_by="system:usp-weekly", source="manual",
                    external_id="usp-weekly:2026-12-14", task_type=TaskType.RELEASE, status=TaskStatus.CLOSED,
                    assigned_to="manual-handler", metadata_info={"trigger": "usp_weekly", "usp_version": {"id": "2.11.1", "semver": "2.11.1"}}))
        db.commit()
    run(database)
    run(database)
    with Session(database.engine) as db:
        ticket = ticket_for(db, "2.11.1")
        assert ticket.external_id == "usp-weekly:2026-12-14" and ticket.status == TaskStatus.CLOSED
        assert ticket.assigned_to == "manual-handler"
        assert len(list(db.scalars(select(Task)))) == 5
        assert len(list(db.scalars(select(NotificationOutbox)))) == 4


def test_pre_monday_switch_can_prepare_future_versions_without_backfilling_old_week(database):
    run(database, datetime(2026, 12, 14, 0, 59, tzinfo=timezone.utc))
    with Session(database.engine) as db:
        assert {ticket.metadata_info["usp_version"]["id"] for ticket in db.scalars(select(Task))} == {
            "2.11.1", "2.11.2", "2.11.3", "3.0.0",
        }
        assert ticket_for(db, "2.11.0") is None


def test_first_configuration_in_an_older_week_carries_forward_without_backfilling_history(database):
    with Session(database.engine) as db:
        db.query(UspVersionMember).delete()
        current = db.get(UspVersion, "2.11.1")
        current.members = []
        current.members_configured = False
        db.add(UspVersion(version_id="2.11.0", members_configured=True, updated_by="previous-editor", document_ids=[],
                          members=[{"role": "产品经理", "user_id": "pm", "updated_by": "previous-editor"}],
                          version_meta={"origin": "manual", "development_start": "2026-12-07T09:00:00+08:00"}))
        db.add(UspVersionMember(version_id="2.11.0", role="产品经理", user_id="pm", updated_by="previous-editor"))
        db.commit()
    run(database)
    with Session(database.engine) as db:
        assert ticket_for(db, "2.11.0") is None
        assert len(list(db.scalars(select(Task)))) == 5
        for version_id in ("2.11.1", "2.11.2", "2.11.3", "3.0.0", "3.0.1"):
            row = db.get(UspVersion, version_id)
            assert row.version_meta["members_inherited_from"] == "2.11.0"
            assert row.members[0]["updated_by"] == "previous-editor"


def test_existing_tickets_keep_their_planned_versions_after_current_version_skips_a_number(database, api):
    client, actor = api
    run(database)
    with Session(database.engine) as db:
        future_ids = {version_id: ticket_for(db, version_id).id for version_id in ("2.11.2", "2.11.3", "3.0.0", "3.0.1")}
    response = client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.9"})
    assert response.status_code == 200, response.text
    run(database)
    with Session(database.engine) as db:
        assert len(list(db.scalars(select(Task)))) == 5
        assert ticket_for(db, "2.11.9") is not None
        for version_id, task_id in future_ids.items():
            assert ticket_for(db, version_id).id == task_id
            assert db.get(UspVersion, version_id) is not None


def test_inherited_teams_do_not_freeze_unissued_future_placeholders_when_skipping_versions(database, api):
    client, actor = api
    configure(client, "2.11.1", ("研发", "pm"))
    run(database)
    response = client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.9"})
    assert response.status_code == 200, response.text
    run(database)
    with Session(database.engine) as db:
        assert db.get(UspVersion, "2.11.2") is None
        assert db.get(UspVersion, "2.11.3") is None
        assert not list(db.scalars(select(UspVersionMember).where(UspVersionMember.version_id.in_(["2.11.2", "2.11.3"]))))
        assert db.get(UspVersion, "2.11.10").members[0]["role"] == "研发"
        assert db.get(UspVersion, "2.11.11").members[0]["role"] == "研发"
        assert not list(db.scalars(select(Task)))


def test_dispatch_uses_current_reads_for_members_and_manager_but_get_remains_nonlocking(database, api):
    client, actor = api
    statements = []

    def record_query(execution):
        if execution.is_select:
            statements.append(str(execution.statement.compile(dialect=mysql.dialect())))

    event.listen(Session, "do_orm_execute", record_query)
    try:
        response = client.post("/api/admin/usp/versions/2.11.2/release-task")
        assert response.status_code == 200, response.text
        member_reads = [statement for statement in statements if "FROM usp_version_members" in statement]
        assert member_reads[-1].endswith("FOR UPDATE")
        assert any("FROM users" in statement and statement.endswith("FOR UPDATE") for statement in statements)
        statements.clear()
        assert client.get("/api/admin/usp/versions/2.11.2/members").status_code == 200
        assert client.get("/api/admin/usp/versions/2.11.2/release-task").status_code == 200
        assert all("FOR UPDATE" not in statement for statement in statements)
    finally:
        event.remove(Session, "do_orm_execute", record_query)


def test_member_save_takes_ordered_version_locks_before_target_or_user_locks(database, api):
    client, actor = api
    statements = []

    def record_query(execution):
        if execution.is_select:
            statements.append(str(execution.statement.compile(dialect=mysql.dialect())))

    event.listen(Session, "do_orm_execute", record_query)
    try:
        configure(client, "2.11.1", ("产品经理", "pm"), ("研发", "pm"))
    finally:
        event.remove(Session, "do_orm_execute", record_query)
    locked = [statement for statement in statements if statement.endswith("FOR UPDATE")]
    assert "FROM usp_version_settings" in locked[0]
    assert "ORDER BY usp_version_settings.version_id" in locked[0]


@pytest.mark.parametrize("code", [1205, 1213])
def test_member_save_retries_entire_transaction_after_mysql_deadlock(database, api, code):
    client, actor = api
    attempts = []

    def fail_once(db):
        attempts.append(True)
        if len(attempts) == 1:
            raise OperationalError("COMMIT", None, Exception(code, "test lock error"))

    event.listen(Session, "before_commit", fail_once)
    try:
        configure(client, "2.11.1", ("产品经理", "pm"), ("研发", "pm"))
    finally:
        event.remove(Session, "before_commit", fail_once)
    assert len(attempts) == 2
    with Session(database.engine) as db:
        assert {member["role"] for member in db.get(UspVersion, "2.11.1").members} == {"产品经理", "研发"}


def test_member_save_stops_after_three_lock_conflicts_and_rolls_back_changes(database, api):
    client, actor = api
    attempts = []

    def fail_commit(db):
        attempts.append(True)
        raise OperationalError("COMMIT", None, Exception(1213, "test deadlock"))

    event.listen(Session, "before_commit", fail_commit)
    try:
        response = client.put("/api/admin/usp/versions/2.11.1/members", json={"items": []})
    finally:
        event.remove(Session, "before_commit", fail_commit)
    assert response.status_code == 409, response.text
    assert len(attempts) == 3
    with Session(database.engine) as db:
        assert db.get(UspVersion, "2.11.1").members[0]["user_id"] == "pm"
        assert db.scalars(select(UspVersionMember)).one().user_id == "pm"
