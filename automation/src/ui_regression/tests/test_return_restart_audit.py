"""Verify the return regression cannot use old or misattributed operation records."""

import pytest

from automation.tests.ui.test_service_account_ticket_return import _verify_restart_log


def _operations():
    return [
        {
            "id": 21,
            "operation_type": "status_change",
            "to_status": "in_progress",
            "detail": {"from": "new"},
            "operator": "test_reporter",
            "operator_name": "测试提单人",
        },
        {
            "id": 22,
            "operation_type": "assign",
            "detail": {"new_assignee": "42"},
            "operator": "test_reporter",
            "operator_name": "测试提单人",
        },
    ]


def _verify(logs, previous_ids, step):
    return _verify_restart_log(logs, previous_ids, "test_reporter", "测试提单人", "42", step)


def test_matches_both_current_operations():
    logs = _operations()
    step = {}
    assert _verify(logs, {1, 2}, step) == logs[1]
    assert step["startup_operator"] == step["assignment_operator"] == "测试提单人"


@pytest.mark.parametrize(
    ("previous_ids", "index", "changes", "reason"),
    [
        ({21}, 0, {}, "restart_event_missing"),
        ({22}, 1, {}, "assignment_event_missing"),
        (set(), 0, {"detail": {"from": "pending"}}, "restart_event_missing"),
        (set(), 0, {"operator": "another_login"}, "restart_actor_mismatch"),
        (set(), 1, {"operator_name": "另一位操作人"}, "assignment_actor_mismatch"),
        (set(), 1, {"detail": {"new_assignee": "99"}}, "assignment_recipient_mismatch"),
    ],
)
def test_rejects_old_unrelated_or_incorrect_operations(previous_ids, index, changes, reason):
    logs = _operations()
    logs[index].update(changes)
    step = {}
    with pytest.raises(AssertionError):
        _verify(logs, previous_ids, step)
    assert step["reason"] == reason
