"""Exercise the production Airflow task bodies with a frozen clock and fake HTTP."""

from datetime import datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call

import allure
import pytest


API_ROOT = "https://ors-notify.test.invalid"
NOW = datetime(2026, 6, 10, 8, tzinfo=timezone.utc)
TOKEN = "synthetic-dag-token"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
ASSIGNEE = "test-assignee"
SUPERVISOR = "test-supervisor"
TICKET_ID = 101

class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def response(status_code=200, **data):
    return SimpleNamespace(
        status_code=status_code, json=lambda: data, text="synthetic response",
        raise_for_status=Mock(),
    )


def ticket(overdue_seconds, *, assigned_to=ASSIGNEE):
    deadline = NOW - timedelta(seconds=overdue_seconds)
    return {"id": TICKET_ID, "deadline_at": deadline.isoformat(), "assigned_to": assigned_to}


def notify_call(assignee, occurrence):
    return call(
        f"{API_ROOT}/api/tasks/cuiban-notification", headers=HEADERS, timeout=30,
        json={
            "ticket_id": TICKET_ID, "notify_type": 6,
            "assigned_to": assignee, "occurrence": occurrence,
        },
    )


@pytest.fixture
def notification_dag(monkeypatch):
    tasks = {}
    metadata = {}

    def dag(**settings):
        metadata.update(settings)
        return lambda function: function

    def task(function):
        tasks[function.__name__] = function
        # TaskFlow wires dependencies at import time without executing task bodies.
        return lambda *args, **kwargs: None

    airflow = ModuleType("airflow")
    decorators = ModuleType("airflow.decorators")
    decorators.dag = dag
    decorators.task = task
    airflow.decorators = decorators
    monkeypatch.setitem(sys.modules, "airflow", airflow)
    monkeypatch.setitem(sys.modules, "airflow.decorators", decorators)

    fake_http = ModuleType("requests")
    fake_http.get = Mock(side_effect=AssertionError("unexpected GET in DAG test"))
    fake_http.post = Mock(return_value=response(scheduled=[{"status": "scheduled"}]))
    monkeypatch.setitem(sys.modules, "requests", fake_http)
    monkeypatch.setenv("ORS_API_BASE_URL", API_ROOT)
    monkeypatch.setenv("ORS_ADMIN_USERNAME", "synthetic-user")
    monkeypatch.setenv("ORS_ADMIN_PASSWORD", "synthetic-password")

    source = Path(__file__).resolve().parents[3] / "dags" / "notification_dag.py"
    spec = spec_from_file_location("ors_notification_dag_under_test", source)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    return SimpleNamespace(tasks=tasks, metadata=metadata, http=fake_http)


@allure.title("调度每整点扫描且不补跑历史触发")
def test_scans_hourly_without_historical_catchup(notification_dag):
    assert notification_dag.metadata["dag_id"] == "ticket_deadline_notification"
    assert notification_dag.metadata["schedule"] == "0 * * * *"
    assert notification_dag.metadata["catchup"] is False
    notification_dag.http.get.assert_not_called()
    notification_dag.http.post.assert_not_called()


@allure.title("分页扫描仅请求活跃工单")
def test_fetches_only_active_statuses_across_pages(notification_dag):
    first, second = {"id": 1}, {"id": 2}
    notification_dag.http.get.side_effect = [
        response(items=[first], pages=2), response(items=[second], pages=2),
    ]

    assert notification_dag.tasks["fetch_active_tasks"](TOKEN) == [first, second]
    assert notification_dag.http.get.call_args_list == [
        call(f"{API_ROOT}/api/tasks/", headers=HEADERS, timeout=30, params={
            "status": "new,in_progress,pending_requested", "page": page, "size": 100,
        })
        for page in (1, 2)
    ]
    notification_dag.http.post.assert_not_called()


@allure.title("逾期首日通知受理人，后续每天升级通知上级")
@pytest.mark.parametrize(("seconds", "day"), [(0, 0), (3599, 0), (86400, 1), (89999, 1), (172800, 2)])
def test_overdue_window_sends_occurrence_to_each_recipient(notification_dag, seconds, day):
    notification_dag.http.get.side_effect = None
    notification_dag.http.get.return_value = response(supervisor_id=SUPERVISOR)

    result = notification_dag.tasks["check_and_notify"](TOKEN, [ticket(seconds)])

    recipients = [ASSIGNEE, SUPERVISOR] if day else [ASSIGNEE]
    assert notification_dag.http.post.call_args_list == [
        notify_call(recipient, f"day{day}") for recipient in recipients
    ]
    if day:
        notification_dag.http.get.assert_called_once_with(
            f"{API_ROOT}/api/admin/users/{ASSIGNEE}/detail", headers=HEADERS, timeout=30,
        )
    else:
        notification_dag.http.get.assert_not_called()
    assert result["overdue_assignee"] == int(day == 0)
    assert result["overdue_escalate"] == int(day > 0)


@allure.title("窗口之外的扫描不重复排程")
@pytest.mark.parametrize("seconds", [-1, 3600, 90000, 176400])
def test_does_not_schedule_outside_daily_window(notification_dag, seconds):
    result = notification_dag.tasks["check_and_notify"](TOKEN, [ticket(seconds)])

    assert result["overdue_assignee"] == result["overdue_escalate"] == 0
    notification_dag.http.get.assert_not_called()
    notification_dag.http.post.assert_not_called()


@allure.title("缺截止时间、截止时间无效或无受理人时跳过通知")
def test_skips_invalid_ticket_data(notification_dag):
    rows = [
        dict(ticket(0), deadline_at=None),
        dict(ticket(0), deadline_at="invalid"),
        ticket(86400, assigned_to=None),
    ]

    result = notification_dag.tasks["check_and_notify"](TOKEN, rows)

    assert result["skipped_no_deadline"] == 1
    assert result["overdue_assignee"] == result["overdue_escalate"] == 0
    notification_dag.http.get.assert_not_called()
    notification_dag.http.post.assert_not_called()


@allure.title("上级缺失或与受理人相同时仅排程一次")
@pytest.mark.parametrize("supervisor", [None, ASSIGNEE])
def test_overdue_escalation_deduplicates_recipient(notification_dag, supervisor):
    notification_dag.http.get.side_effect = None
    notification_dag.http.get.return_value = response(supervisor_id=supervisor)

    result = notification_dag.tasks["check_and_notify"](TOKEN, [ticket(86400)])

    assert result["overdue_escalate"] == 1
    assert notification_dag.http.post.call_args_list == [notify_call(ASSIGNEE, "day1")]


@allure.title("调度接口返回 HTTP 失败或全部跳过时不统计为排程成功")
@pytest.mark.parametrize(("api_response", "skipped"), [
    (response(status_code=503), 0),
    (response(scheduled=[{"status": "skipped"}]), 1),
])
def test_does_not_count_rejected_scheduling(notification_dag, api_response, skipped):
    notification_dag.http.post.return_value = api_response

    result = notification_dag.tasks["check_and_notify"](TOKEN, [ticket(0)])

    assert result["overdue_assignee"] == 0
    assert result["overdue_skipped"] == skipped
    assert notification_dag.http.post.call_args_list == [notify_call(ASSIGNEE, "day0")]
