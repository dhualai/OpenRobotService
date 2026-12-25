"""Pause a feature ticket with a test operator, then resume as its assignee."""

import os
import re

import allure
import pytest
from playwright.sync_api import expect

from automation.src.reporting.feature_flow_evidence import FeatureFlowEvidence
from automation.src.ui_regression.page_actions import UiPageActions

from .test_service_account_feature_ticket_lifecycle import (
    accepted_feature_ticket,
    expect_feature_stage,
    expect_feature_status,
    expect_timeline_status,
    login_feature_actor,
    open_feature_ticket,
    open_feature_timeline,
)

pytestmark = [pytest.mark.ui, pytest.mark.e2e]
PREFLIGHT = ("P00", "暂停操作人", "登录测试站并核对独立账号", "已配置独立的暂停操作账号")
PREPARE = ("P01", "提单人与处理人", "建立并接单，确认当前状态", "需求澄清已达成一致，普通账号无暂停入口")
TRANSFER = ("P01B", "普通处理人", "接单后重新指派给提单人", "提单人兼任同一张工单的处理人")
PAUSE = ("P02", "暂停操作人", "暂停并打开完整动态", "已挂起，记录暂停操作人和时间")
RESUME = ("P03", "普通处理人", "继续处理并保留原处理人", "回到进行中，原处理人、阶段、时间和协商状态均保留")
AUDIT = ("P04", "普通处理人", "核对当前恢复操作在讨论区和完整动态中的记录", "两处均显示真实的恢复操作人")
SAME_ACTOR = ("P05", "提单人兼处理人", "重新发起、确认继续，核对状态与本次操作记录", "回到原阶段，两处记录真实操作人")


def _change_status(actor, ticket_id, button):
    with actor.page.expect_response(
        lambda response: response.request.method == "PATCH"
        and response.url.split("?", 1)[0].endswith(f"/api/tasks/{ticket_id}/status"),
        timeout=20_000,
    ) as changed:
        actor.page.get_by_role("button", name=button, exact=True).click()
    assert changed.value.ok, f"「{button}」失败，HTTP {changed.value.status}"


def _pause(operator, ticket_id, display_name, evidence):
    with evidence.step("P02", page=operator.page, screenshot=True) as result:
        open_feature_ticket(operator, ticket_id)
        expect_feature_status(operator, "in_progress")
        _change_status(operator, ticket_id, "暂停工单")
        expect_feature_status(operator, "pending")
        evidence.capture("P02", operator.page, "已挂起")
        open_feature_timeline(operator, ticket_id)
        expect_timeline_status(operator, "已挂起", display_name)
        result["actual"] = f"#{ticket_id} 已挂起，动态记录「{display_name}」及操作时间"


def _resume(handler, ticket_id, *, self_assigned):
    paused = open_feature_ticket(handler, ticket_id)
    expect_feature_status(handler, "pending")
    label = "重新发起" if self_assigned else "继续处理"
    handler.page.get_by_role("button", name=label, exact=True).click()
    expect(handler.page.get_by_role("heading", name="继续处理", exact=True)).to_be_visible()
    expect(handler.page.get_by_text(re.compile("直接确认则保持原处理人"))).to_be_visible()
    _change_status(handler, ticket_id, "确认继续")
    expect_feature_status(handler, "in_progress")
    resumed = open_feature_ticket(handler, ticket_id)
    expect_feature_status(handler, "in_progress")
    expect_feature_stage(handler, "需求澄清", "已达成一致")
    for key, caption in (
        ("assigned_to", "处理人"), ("curr_step_id", "原阶段"), ("curr_step_endtime", "阶段截止时间"),
    ):
        assert resumed.get(key) == paused.get(key), f"恢复后{caption}与挂起前不一致"


def _resume_logs(handler, ticket_id, evidence, step, display_name):
    discussion = handler.page.get_by_text(
        f"{display_name} 将工单状态变更为「处理中」", exact=True,
    ).last
    expect(discussion).to_be_visible(timeout=20_000)
    discussion.scroll_into_view_if_needed()
    evidence.capture(step, handler.page, "讨论区恢复记录")
    open_feature_timeline(handler, ticket_id)
    expect_timeline_status(handler, "处理中", display_name)


@allure.feature("摇人吧功能工单")
@allure.title("工单挂起与恢复")
@pytest.mark.parametrize("self_assigned", [False, True], ids=["ordinary-assignee", "reporter-assignee"])
def test_ticket_suspend_resume(ui_regression_runtime, self_assigned):
    runtime = ui_regression_runtime
    variant = "-P05" if self_assigned else ""
    evidence = FeatureFlowEvidence(
        f"UI-TICKET-SUSPEND-RESUME-001{variant}",
        "提单人兼处理人重新发起" if self_assigned else "有权限账号暂停，普通处理人恢复",
        (PREFLIGHT, PREPARE, TRANSFER, PAUSE, SAME_ACTOR) if self_assigned else (PREFLIGHT, PREPARE, PAUSE, RESUME, AUDIT),
    )
    try:
        assert runtime.gateway_url.rstrip("/") == "https://usp.ep-zl.com/t/app", "本用例要求直连摇人吧测试站"
        with runtime.browser.new_context(
            viewport={"width": 430, "height": 932}, locale="zh-CN", timezone_id="Asia/Shanghai",
        ) as context:
            operator = UiPageActions(context.new_page(), runtime.gateway_url)
            with evidence.step("P00", page=operator.page) as result:
                username = os.getenv("UI_REGRESSION_PAUSE_USERNAME", "").strip()
                password = os.getenv("UI_REGRESSION_PAUSE_PASSWORD")
                if not username or not password:
                    pytest.skip("缺少测试站暂停操作账号或口令，暂停恢复本次未验证")
                assert username not in {runtime.u1_username, runtime.u2_username}, "暂停操作账号须与普通账号独立"
                operator_name = login_feature_actor(operator, username, password)
                result["actual"] = f"暂停操作人 {operator_name} 登录成功并核对身份"
            with accepted_feature_ticket(
                runtime, evidence, submit_step="P01", check_pause_permission=True,
            ) as (reporter, handler, ticket_id):
                name = evidence.data["handler_name"]
                if self_assigned:
                    with evidence.step("P01B", page=handler.page, screenshot=True) as result:
                        name = evidence.data["reporter_name"]
                        changed = handler.reassign_ticket(ticket_id, runtime.u1_username, name)
                        assert changed.ok, f"重新指派失败，HTTP {changed.status}"
                        open_feature_ticket(reporter, ticket_id)
                        expect(reporter.page.get_by_test_id("task-assignee")).to_have_text(name)
                        expect_feature_status(reporter, "in_progress")
                        expect_feature_stage(reporter, "需求澄清", "已达成一致")
                        result["actual"] = f"#{ticket_id} 已重新指派给提单人 {name}"
                        handler = reporter
                _pause(operator, ticket_id, operator_name, evidence)
                if self_assigned:
                    with evidence.step("P05", page=handler.page, screenshot=True) as result:
                        _resume(handler, ticket_id, self_assigned=True)
                        evidence.capture("P05", handler.page, "恢复后进行中")
                        _resume_logs(handler, ticket_id, evidence, "P05", name)
                        result["actual"] = f"「重新发起」打开「继续处理」，恢复成功，两处记录均为 {name}"
                else:
                    with evidence.step("P03", page=handler.page, screenshot=True) as result:
                        _resume(handler, ticket_id, self_assigned=False)
                        result["actual"] = "原处理人恢复到「进行中」，阶段、时间和协商结果保持一致"
                    with evidence.step("P04", page=handler.page, screenshot=True) as result:
                        _resume_logs(handler, ticket_id, evidence, "P04", name)
                        result["actual"] = f"讨论区和完整动态记录的恢复操作人均为 {name}"
    finally:
        evidence.write()
