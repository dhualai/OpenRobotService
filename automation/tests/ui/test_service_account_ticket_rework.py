"""P0 test-station flow: reject the first resolution and close the same ticket."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

import allure
import pytest
from playwright.sync_api import expect

from automation.src.reporting.business_scenarios import SCENARIOS
from automation.src.ui_regression.cleanup import CleanupManager
from automation.src.ui_regression.page_actions import default_end_time

from .conftest import UiRegressionRuntime
from .test_service_account_ticket_lifecycle import (
    SCENARIO_ID,
    _expect_stage,
    _expect_status,
    _reopen,
    resolved_ticket,
)


pytestmark = [pytest.mark.ui, pytest.mark.e2e]
INITIAL_STEP_GROUPS = {
    "submit": ("S01", "S02", "S03", "S04", "S05", "S06"),
    "accept": ("S07", "S08", "S09", "S10"),
    "resolve": ("S11", "S12", "S13", "S14", "S15", "S16"),
}
INITIAL_STEPS = {
    step: (group, step == step_ids[-1])
    for group, step_ids in INITIAL_STEP_GROUPS.items()
    for step in step_ids
}
REWORK_STAGE = "最终解决"
SECOND_RESOLUTION = "自动化验收：验收打回后重新核对，已再次解决。"


@contextmanager
def _record_step(evidence, key, label, *, complete=True):
    with allure.step(label):
        result = evidence["steps"].setdefault(key, {})
        try:
            yield result
        except AssertionError:
            result["outcome"] = "failed"
            raise
        except Exception:
            result["outcome"] = "broken"
            raise
        else:
            if complete:
                result["outcome"] = "passed"


def _write_evidence(path, evidence):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    pending.replace(path)


@allure.feature("摇人吧服务号")
@allure.title("P0：提单 → 首次解决 → 验收打回 → 再次解决 → 关闭回查")
@pytest.mark.deployment_acceptance
def test_service_account_ticket_rework(ui_regression_runtime: UiRegressionRuntime):
    runtime = ui_regression_runtime
    output = os.getenv("UI_TICKET_REWORK_RESULT")
    if os.getenv("UI_REGRESSION_DEPLOYED") != "1" or not output:
        pytest.skip("验收打回需要直连已部署的测试站并启用证据输出")

    evidence = {"steps": {}, "cleanup": "not_created"}

    def initial_step(step_id):
        group, complete = INITIAL_STEPS[step_id]
        step = SCENARIOS[SCENARIO_ID].steps[step_id]
        return _record_step(evidence, group, f"{step_id} [{step.role}] {step.action}", complete=complete)

    def clean_test_data(reporter, ticket_id, title):
        if ticket_id is not None:
            evidence["ticket_id"] = ticket_id
        if ticket_id is None and reporter.conversation_id is None:
            return
        manager = CleanupManager(
            runtime.backend_url,
            u1_username=runtime.u1_username,
            u1_password=runtime.u1_password,
        )
        try:
            with allure.step("独立清理本次测试数据"):
                if ticket_id is not None and evidence["cleanup"] != "not_needed":
                    evidence["cleanup"] = "failed"
                    result = manager.close_created_ticket(ticket_id, title)
                    evidence["cleanup"] = result.outcome
                    if result.previous_status:
                        evidence["status_before_cleanup"] = result.previous_status
                if reporter.conversation_id is not None:
                    manager.cleanup(conversation_id=reporter.conversation_id)
        finally:
            manager.client.close()

    try:
        with resolved_ticket(
            runtime, step=initial_step, on_cleanup=clean_test_data,
            problem="USP 使用问题，仅用于测试，无现场设备。",
        ) as (reporter, handler, ticket_id):
            with _record_step(evidence, "reopen", "提单人在同一工单上标记未解决") as step:
                response = reporter.reopen_ticket(ticket_id, REWORK_STAGE, default_end_time(4))
                step["http_status"] = response.status
                assert response.status == 200, f"确认打回失败: HTTP {response.status}"
                detail = response.json()
                assert detail["id"] == ticket_id and detail["status"] == "in_progress"
                assert detail["curr_step_agreed"] is False
                _expect_status(reporter, "in_progress")
                _expect_stage(reporter, REWORK_STAGE, "待对方确认")

            with _record_step(evidence, "resolve_again", "原处理人确认重开的阶段并再次完成"):
                _reopen(handler, ticket_id)
                _expect_status(handler, "in_progress")
                _expect_stage(handler, REWORK_STAGE, "待你确认")
                handler.accept_current_step()
                _expect_stage(handler, REWORK_STAGE, "已达成一致")
                handler.resolve_ticket(SECOND_RESOLUTION)
                _expect_status(handler, "resolved")

            with _record_step(evidence, "close", "提单人验收第二次处理结果并关闭"):
                _reopen(reporter, ticket_id)
                _expect_status(reporter, "resolved")
                expect(reporter.page.get_by_text(SECOND_RESOLUTION, exact=True).first).to_be_visible()
                reporter.close_ticket()
                _expect_status(reporter, "closed")

            with _record_step(evidence, "readback", "刷新确认同一工单仍为已关闭"):
                reporter.page.reload(wait_until="domcontentloaded")
                expect(reporter.page).to_have_url(f"{reporter.base_url}/tasks/{ticket_id}")
                _expect_status(reporter, "closed")
                evidence["cleanup"] = "not_needed"
    finally:
        _write_evidence(Path(output), evidence)
