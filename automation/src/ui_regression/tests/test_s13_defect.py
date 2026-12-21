"""Test the S13 test-site evidence contract independently of a browser."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from automation.src.ui_regression.s13_defect import (
    S13_ERROR_DETAIL,
    initial_observations,
    load_confirmed_s13,
    read_s13_observations,
    record_s13_failure,
)


def observation(ticket_id, *, phase="initial", scenario="lifecycle"):
    return {
        "scenario": scenario,
        "phase": phase,
        "ticket_id": ticket_id,
        "http_status": 400,
        "detail": S13_ERROR_DETAIL,
    }


@pytest.fixture
def evidence_path(monkeypatch, tmp_path):
    path = tmp_path / "output" / "s13.jsonl"
    monkeypatch.setenv("UI_S13_EVIDENCE_FILE", str(path))
    monkeypatch.setenv("UI_REGRESSION_DEPLOYED", "1")
    monkeypatch.setenv("UI_S13_PHASE", "initial")
    return path


def response(
    *,
    url="https://usp.ep-zl.com/t/api/tasks/42/complete-step",
    status=400,
    method="POST",
    detail=S13_ERROR_DETAIL,
):
    return SimpleNamespace(
        url=url,
        status=status,
        request=SimpleNamespace(method=method),
        json=lambda: {"detail": detail, "other_data": "must never be included in evidence"},
    )


def test_capture_preserves_only_allowlisted_fields_and_appends(evidence_path, monkeypatch):
    record_s13_failure(response(), 42, "transfer")
    monkeypatch.setenv("UI_S13_PHASE", "recheck")
    replay = response(url="https://usp.ep-zl.com/t/api/tasks/43/complete-step")
    record_s13_failure(replay, 43, "lifecycle")

    received = read_s13_observations(evidence_path)
    initial = observation(42, scenario="transfer")
    assert received == [initial, observation(43, phase="recheck")]
    assert "other_data" not in evidence_path.read_text(encoding="utf-8")
    assert initial_observations(received) == [initial]
    assert load_confirmed_s13({"observations": received}) == [initial]


@pytest.mark.parametrize("changes", [
    {"url": "https://usp.ep-zl.com/p/api/tasks/42/complete-step"},
    {"url": "https://usp.ep-zl.com/t/api/tasks/420/complete-step"},
    {"url": "https://localhost/t/api/tasks/42/complete-step"},
    {"method": "GET"},
    {"status": 403},
    {"detail": "仅处理中的工单可完成当前阶段"},
])
def test_capture_rejects_other_errors_and_destinations(evidence_path, changes):
    record_s13_failure(response(**changes), 42, "lifecycle")
    assert not evidence_path.exists()


def test_capture_is_opt_in_for_direct_test_site(evidence_path, monkeypatch):
    monkeypatch.delenv("UI_REGRESSION_DEPLOYED")
    record_s13_failure(response(), 42, "lifecycle")
    assert not evidence_path.exists()


@pytest.mark.parametrize("rows", [
    [observation(42)],
    [observation(42), observation(42, phase="recheck")],
    [observation(42), observation(43, phase="recheck", scenario="transfer")],
    [observation(42), observation(43, phase="recheck"), observation(44, phase="recheck")],
    [observation(43, phase="recheck"), observation(42)],
    [observation(42), {**observation(43, phase="recheck"), "http_status": "400"}],
    [observation(42), {**observation(43, phase="recheck"), "detail": "页面打开失败"}],
    [observation(42), {**observation(43, phase="recheck"), "extra": "unexpected"}],
])
def test_confirmation_rejects_unverified_replays(rows):
    assert load_confirmed_s13({"observations": rows}) is None


def test_one_fresh_ticket_replay_confirms_the_shared_defect_across_three_flows():
    initial = [observation(i, scenario=scenario) for i, scenario in enumerate(
        ("lifecycle", "rework", "transfer"), start=42,
    )]
    rows = [*initial, observation(45, phase="recheck")]
    assert load_confirmed_s13({"observations": rows}) == initial


def test_malformed_file_cannot_trigger_recheck(tmp_path):
    path = tmp_path / "s13.jsonl"
    path.write_text('{"scenario": "lifecycle"}\n{', encoding="utf-8")
    assert read_s13_observations(path) == []

@pytest.mark.parametrize("failed_stage", ["临时解决", "最终解决"])
def test_only_the_shared_s13_assertion_records_evidence(evidence_path, monkeypatch, failed_stage):
    from contextlib import nullcontext

    from automation.src.ui_regression.page_actions import StepAdvanceError
    from automation.tests.ui import test_service_account_ticket_lifecycle as lifecycle

    def advance(*, next_step_name, **kwargs):
        if next_step_name == failed_stage:
            raise StepAdvanceError(response())

    reporter = SimpleNamespace(accept_current_step=lambda: None)
    handler = SimpleNamespace(complete_current_step=advance, open_ticket_fresh=lambda _: None)
    monkeypatch.setattr(lifecycle, "_expect_stage", lambda *_: None)
    monkeypatch.setattr(lifecycle, "_reopen", lambda *_: None)

    with pytest.raises(AssertionError, match="HTTP 400"):
        lifecycle.resolve_accepted_ticket(
            reporter, handler, 42, "测试验证", step=nullcontext, scenario="rework",
        )
    expected = [observation(42, scenario="rework")] if failed_stage == "最终解决" else []
    assert read_s13_observations(evidence_path) == expected
