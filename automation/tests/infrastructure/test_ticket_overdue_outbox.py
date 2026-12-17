"""Exercise daily overdue notification scheduling and delivery with a local DB."""

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import allure
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


BACKEND_APP = Path(__file__).resolve().parents[3] / "backend" / "app"
ASSIGNEE = "test-assignee"
SUPERVISOR = "test-supervisor"
TICKET_ID = 1501


@pytest.fixture
def overdue_outbox(monkeypatch):
    """Load production outbox code without importing backend startup or network clients."""
    def stub(name, **attributes):
        module = ModuleType(name)
        vars(module).update(attributes)
        monkeypatch.setitem(sys.modules, name, module)

    def load(name):
        path = BACKEND_APP.joinpath(*name.split(".")[1:]).with_suffix(".py")
        spec = spec_from_file_location(name, path)
        module = module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        return module

    engine = create_engine("sqlite://")
    sessions = sessionmaker(bind=engine)
    ticket = SimpleNamespace(deadline_at=None, title="合成超时工单", project_name="回归测试")
    clock = SimpleNamespace(now=None)

    async def deliver(**request):
        return {"data": {"recipients": [
            {"user_name": request["user_names"][0], "status": "delivered"},
        ]}}

    wechat = AsyncMock(side_effect=deliver)
    stub("app.core.database", db_manager=SimpleNamespace(get_db=sessions),
         AsyncSessionLocal=lambda: nullcontext())
    stub("app.models.organization", Company=object())
    stub("app.models.work_calendar", CompanyHoliday=object())
    stub(
        "app.modules.tasks.services.ticket_service",
        TicketService=SimpleNamespace(
            get_ticket_by_id=AsyncMock(return_value=ticket),
            _get_user_map=AsyncMock(return_value={ASSIGNEE: "受理人", SUPERVISOR: "上级"}),
        ),
    )
    stub("app.utils.notification_utils",
         NotificationUtils=SimpleNamespace(send_ticket_cuiban_notification=wechat, NEW_TICKET=5))

    load("app.models.base")
    model = load("app.models.notification").NotificationOutbox
    working_time = load("app.services.working_time_service").WorkingTimeService
    outbox = load("app.services.notification_outbox_service")
    worker = load("app.services.notification_outbox_worker")

    class FrozenDatetime(datetime):
        @classmethod
        def utcnow(cls):
            return clock.now.replace(tzinfo=None)

    monkeypatch.setattr(outbox, "datetime", FrozenDatetime)
    monkeypatch.setattr(working_time, "now_utc", staticmethod(lambda: clock.now))
    monkeypatch.setattr(working_time, "get_user_context",
                        staticmethod(lambda _user: {"timezone": "Asia/Shanghai"}))
    model.__table__.create(engine)

    def schedule(occurrence, recipient=ASSIGNEE):
        return outbox.NotificationOutboxService.schedule(
            notify_type=6, recipient_id=recipient, task_id=TICKET_ID,
            deadline_at=ticket.deadline_at, occurrence=occurrence,
        )

    def statuses():
        with sessions() as session:
            return dict(session.execute(select(model.id, model.status)).all())

    try:
        yield SimpleNamespace(
            clock=clock, ticket=ticket, schedule=schedule, statuses=statuses,
            deliver=worker._dispatch_due, wechat=wechat,
            cancel=outbox.NotificationOutboxService.cancel_task_notifications,
        )
    finally:
        engine.dispose()


@allure.feature("超时工单每日通知")
@allure.story("每天按接收人投递")
@pytest.mark.asyncio
async def test_each_workday_delivers_one_reminder_per_recipient(overdue_outbox):
    outbox = overdue_outbox
    outbox.clock.now = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)  # 周一上海时间 10:00
    outbox.ticket.deadline_at = outbox.clock.now - timedelta(minutes=30)

    first = outbox.schedule("day0")
    assert first["status"] == "scheduled"
    repeat = outbox.schedule("day0")
    assert repeat["status"] == "duplicate"
    assert repeat["outbox_id"] == first["outbox_id"]
    assert await outbox.deliver() == 1
    assert await outbox.deliver() == 0

    outbox.clock.now += timedelta(days=1)
    assignee = outbox.schedule("day1")
    supervisor = outbox.schedule("day1", SUPERVISOR)
    assert assignee["status"] == supervisor["status"] == "scheduled"
    assert await outbox.deliver() == 2
    assert await outbox.deliver() == 0

    requests = [call.kwargs for call in outbox.wechat.await_args_list]
    assert requests[0]["user_names"] == [ASSIGNEE]
    assert requests[0]["yuqi_day"] == "0"
    assert {(item["user_names"][0], item["yuqi_day"]) for item in requests[1:]} == {
        (ASSIGNEE, "1"), (SUPERVISOR, "1"),
    }
    assert all(item["wait"] and item["notify_type"] == 6 for item in requests)
    assert outbox.statuses() == {
        first["outbox_id"]: "sent",
        assignee["outbox_id"]: "sent",
        supervisor["outbox_id"]: "sent",
    }


@allure.feature("超时工单每日通知")
@allure.story("非工作时间顺延与合并")
@pytest.mark.asyncio
async def test_weekend_reminders_merge_and_wait_until_working_time(overdue_outbox):
    outbox = overdue_outbox
    outbox.clock.now = datetime(2026, 12, 5, 2, tzinfo=timezone.utc)  # 周六上海时间 10:00
    outbox.ticket.deadline_at = outbox.clock.now - timedelta(minutes=30)
    monday_open = datetime(2026, 12, 7, 1, tzinfo=timezone.utc)

    saturday = outbox.schedule("day0")
    assert saturday["status"] == "scheduled"
    assert saturday["scheduled_at"] == monday_open.replace(tzinfo=None).isoformat()
    outbox.clock.now += timedelta(days=1)
    sunday = outbox.schedule("day1")
    supervisor = outbox.schedule("day1", SUPERVISOR)
    assert sunday["status"] == "duplicate"
    assert sunday["outbox_id"] == saturday["outbox_id"]
    assert supervisor["status"] == "scheduled"
    assert supervisor["scheduled_at"] == saturday["scheduled_at"]

    outbox.clock.now = monday_open - timedelta(seconds=1)
    assert await outbox.deliver() == 0
    outbox.wechat.assert_not_awaited()
    outbox.clock.now = monday_open
    assert await outbox.deliver() == 2
    assert await outbox.deliver() == 0
    assert {call.kwargs["user_names"][0] for call in outbox.wechat.await_args_list} == {
        ASSIGNEE, SUPERVISOR,
    }


@allure.feature("超时工单每日通知")
@allure.story("工单完结取消待发通知")
@pytest.mark.asyncio
async def test_cancelled_reminders_are_not_delivered(overdue_outbox):
    outbox = overdue_outbox
    outbox.clock.now = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)
    outbox.ticket.deadline_at = outbox.clock.now - timedelta(days=1)
    first = outbox.schedule("day1")
    supervisor = outbox.schedule("day1", SUPERVISOR)

    assert first["status"] == supervisor["status"] == "scheduled"
    assert outbox.cancel(TICKET_ID) == 2
    assert await outbox.deliver() == 0
    outbox.wechat.assert_not_awaited()
    assert outbox.statuses() == {
        first["outbox_id"]: "cancelled", supervisor["outbox_id"]: "cancelled",
    }
