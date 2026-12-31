import json

import pytest
from sqlalchemy import create_engine

from app.models.task import Task
from app.modules.tasks.schemas.ticket import TicketFilter, TicketFilterRequest
from app.modules.tasks.services.ticket_service import TicketService


@pytest.fixture
def activity_db():
    engine = create_engine('sqlite://')
    with engine.connect() as db:
        db.exec_driver_sql('CREATE TABLE tasks (id INTEGER PRIMARY KEY, task_type TEXT, assigned_to TEXT)')
        db.exec_driver_sql('CREATE TABLE task_operation_logs (task_id INTEGER, operation_type TEXT, operator TEXT, detail JSON)')
        db.exec_driver_sql('CREATE TABLE task_participant_roles (task_id INTEGER, username TEXT)')
        db.exec_driver_sql('CREATE TABLE task_participants (task_id INTEGER, username TEXT, created_at TEXT)')
        db.exec_driver_sql('CREATE TABLE task_comments (id INTEGER, task_id INTEGER, created_by TEXT, created_at TEXT)')
        db.exec_driver_sql('INSERT INTO tasks VALUES (?, ?, ?)', [
            (1, 'FEATURE', '42'), (2, 'REQUIREMENT', 'other'), (3, 'RELEASE', 'other'),
            (4, 'BUG', 'other'), (5, 'SUPPORT', 'other'), (6, 'REQUIREMENT', 'other'),
            (7, 'BUG', 'alice'), (8, 'RELEASE', 'other'), (9, 'REQUIREMENT', 'other'),
        ])
        yield db
    engine.dispose()


async def matching(db, field, username='alice', user_id='42'):
    request = TicketFilterRequest(filters=[TicketFilter(field=field, op='eq', value='other')])
    query = await TicketService._build_filter_query(request, current_username=username, current_user_id=user_id)
    return db.scalars(query.with_only_columns(Task.id).order_by(None).order_by(Task.id)).all()


@pytest.mark.asyncio
async def test_current_assignee_or_product_stage_history_only(activity_db):
    handoff = {'from_step': '开发', 'to_step': '自测', 'assignee_change': {'from_assignee': '42', 'to_assignee': 'other'}}
    activity_db.exec_driver_sql('INSERT INTO task_operation_logs VALUES (?, ?, ?, ?)', [
        (2, 'UPDATE', 'admin', json.dumps(handoff)),
        (2, 'UPDATE', 'alice', json.dumps(handoff)),
        (3, 'UPDATE', 'alice', json.dumps({'from_step': '规划', 'to_step': '测试'})),
        (4, 'REASSIGN', 'admin', json.dumps({'kind': 'stage', 'from_assignee': 'alice', 'new_assignee': 'other'})),
        (5, 'UPDATE', 'alice', json.dumps(handoff)),
        (6, 'REASSIGN', 'alice', json.dumps({'kind': 'misassign', 'from_assignee': '42'})),
        (8, 'UPDATE', 'alice', json.dumps({'fields': ['title']})),
        (9, 'UPDATE', 'admin', json.dumps({'assignee_change': {'to_assignee': 'alice'}})),
    ])
    assert await matching(activity_db, 'handledBy') == [1, 2, 3, 4, 7, 9]


@pytest.mark.asyncio
async def test_added_participants_and_comments_are_independent(activity_db):
    activity_db.exec_driver_sql("INSERT INTO task_participant_roles VALUES (1, '42'), (1, 'alice'), (2, 'alice'), (5, 'other')")
    activity_db.exec_driver_sql("INSERT INTO task_participants VALUES (2, 'alice', '12:00'), (3, 'alice', '12:01'), (4, 'alice', '11:00'), (6, 'alice', '10:00')")
    activity_db.exec_driver_sql("INSERT INTO task_comments VALUES (20, 2, 'alice', '12:00'), (30, 3, '42', '12:00'), (60, 6, 'alice', '12:00')")
    activity_db.exec_driver_sql('INSERT INTO task_operation_logs VALUES (?, ?, ?, ?)', [
        (2, 'COMMENT', 'alice', '{"comment_id":20}'), (3, 'COMMENT', '42', '{"comment_id":30}'),
        (5, 'COMMENT', 'other', '{}'), (6, 'COMMENT', 'alice', '{"comment_id":60}'),
    ])
    assert await matching(activity_db, 'addedParticipantBy') == [1, 2, 4, 6]
    assert await matching(activity_db, 'commentedBy') == [2, 3, 6]


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['handledBy', 'commentedBy', 'addedParticipantBy'])
async def test_activity_never_trusts_a_user_supplied_by_the_client(activity_db, field):
    assert await matching(activity_db, field, None, None) == []
