"""前端页面触发的权限可见性验证（P0-07 的 UI 侧）。

整条链路都走页面：提单人在「我要摇人」生成并提交工单 → 处理人在「待我处理」接单
→ 两个角色分别打开同一张工单，核对各自看到的操作按钮。

断言依据来自 `frontend/src/pages/tasks/TaskDetailPage.tsx` 的 `getActionButtons()`：
- `in_progress` 的「处理完成」「无法解决」只对处理人（或被授予 operate 权限的人）可见
- 「暂停工单」只对有 `backend:tasks:operate` 权限的人可见
"""

from __future__ import annotations

import os
import re
import secrets
from datetime import datetime

import allure
import pytest
from playwright.sync_api import expect

from automation.src.ui_regression.cleanup import CleanupManager
from automation.src.ui_regression.db_cleanup import DatabaseCleanup
from automation.src.ui_regression.page_actions import UiPageActions

from .conftest import UiRegressionRuntime

pytestmark = [pytest.mark.ui, pytest.mark.e2e]

PROJECT = "摇人吧服务号-测试"
HANDLER_ONLY = ("处理完成", "无法解决")
ADMIN_ONLY = ("暂停工单",)


def _prepare_draft(page, title: str, description: str) -> None:
    """填工单草稿：项目、类型、阶段、标题、描述。"""
    modal = page.get_by_test_id("chat-ticket-draft-modal")
    project = modal.get_by_role("button", name=re.compile(rf"^{re.escape(PROJECT)}\s*▾?$"))
    expect(project).to_be_visible(timeout=20_000)
    expect(modal.get_by_role("checkbox", name=re.compile("我的项目不在"))).not_to_be_checked()

    ticket_type = modal.get_by_role("combobox").filter(
        has=page.locator('option[value="problem"]'),
    )
    ticket_type.select_option("problem")
    stage = modal.get_by_role("combobox").filter(
        has=page.locator("option").filter(has_text=re.compile(r"^初步诊断$")),
    )
    stage.select_option(label="初步诊断", timeout=20_000)

    modal.get_by_test_id("chat-ticket-title").fill(title)
    modal.get_by_test_id("chat-ticket-description").fill(description)
    expect(stage.locator("option:checked")).to_have_text("初步诊断")


def _action_button(page, name: str):
    """工单顶部操作区里一个具体按钮（精确匹配，避免「处理完成」撞「完成阶段」）。"""
    return page.get_by_role("button", name=re.compile(rf"^{re.escape(name)}$"))


def _open_ticket(page, base_url: str, ticket_id: int) -> None:
    page.goto(f"{base_url}/tasks/{ticket_id}", wait_until="domcontentloaded")
    expect(page.get_by_test_id("task-status")).to_be_visible(timeout=20_000)


def _expect_status(page, status: str) -> None:
    expect(page.get_by_test_id("task-status")).to_have_attribute(
        "data-status", status, timeout=20_000,
    )


@allure.feature("系统任务")
@allure.title("权限：处理人与提单人在同一工单上看到的操作按钮不同")
def test_action_buttons_follow_role(ui_regression_runtime: UiRegressionRuntime):
    runtime = ui_regression_runtime
    assignee = os.getenv("UI_REGRESSION_U2_DISPLAY_NAME")
    if not assignee:
        pytest.skip("UI_REGRESSION_U2_DISPLAY_NAME is required")

    run_id = f"ui-perm-{datetime.now():%Y%m%d%H%M%S}-{secrets.token_hex(3)}"
    title = f"自动化链路验证-权限可见性-{run_id}"
    description = (
        f"[指定处理人：{assignee}]\n"
        "USP 使用问题。仅用于权限可见性验证，无现场设备。"
    )
    question = (
        f"请为项目 Leo_test（{PROJECT}）生成报障（problem）工单草稿。"
        f"标题：{title}。{description} 请直接生成工单草稿。"
    )

    reporter = UiPageActions(runtime.u1_page, runtime.gateway_url)
    handler = UiPageActions(runtime.u2_page, runtime.gateway_url)
    ticket_id = None
    checks_passed = False

    try:
        with allure.step("提单人在「我要摇人」生成并提交工单"):
            reporter.login(runtime.u1_username, runtime.u1_password)
            reporter.start_new_conversation()
            reporter.send_question(question)
            reporter.ensure_ticket_draft_modal(project_name=PROJECT)
            _prepare_draft(reporter.page, title, description)
            ticket_id = reporter.confirm_ticket(title)
            allure.attach(str(ticket_id), name="本次测试工单 ID")

        with allure.step("处理人在「待我处理」打开工单并接单"):
            handler.login(runtime.u2_username, runtime.u2_password)
            handler.open_system_tasks()
            handler.page.get_by_role(
                "button", name=re.compile(r"^待我处理(?:\s*\d+)?$"),
            ).click()
            handler.search_ticket(ticket_id, timeout_ms=45_000)
            handler.open_ticket(ticket_id)
            _expect_status(handler.page, "new")
            handler.accept_current_step()
            _expect_status(handler.page, "in_progress")

        with allure.step("处理人可见「处理完成」「无法解决」"):
            for name in HANDLER_ONLY:
                expect(_action_button(handler.page, name)).to_be_visible(timeout=20_000)

        with allure.step("处理人不可见管理员专属的「暂停工单」"):
            for name in ADMIN_ONLY:
                expect(_action_button(handler.page, name)).to_have_count(0)

        with allure.step("提单人打开同一工单，看不到处理人的操作按钮"):
            _open_ticket(reporter.page, reporter.base_url, ticket_id)
            _expect_status(reporter.page, "in_progress")
            expect(reporter.page.get_by_test_id("task-current-step")).to_be_visible(
                timeout=20_000,
            )
            for name in (*HANDLER_ONLY, *ADMIN_ONLY):
                expect(_action_button(reporter.page, name)).to_have_count(0)
        checks_passed = True

    finally:
        if ticket_id is not None or reporter.conversation_id is not None:
            cleanup = CleanupManager(
                runtime.backend_url,
                admin_username=runtime.cleanup_username,
                admin_password=runtime.cleanup_password,
                u1_username=runtime.u1_username,
                u1_password=runtime.u1_password,
                db_cleanup=DatabaseCleanup(runtime.db_cleanup_config)
                if runtime.db_cleanup_config else None,
            )
            try:
                with allure.step("清理本次测试数据"):
                    result = cleanup.cleanup(
                        ticket_id=ticket_id,
                        conversation_id=reporter.conversation_id,
                        close_as_reporter=os.getenv("UI_REGRESSION_DEPLOYED") == "1",
                    )
                    if result.warnings:
                        allure.attach("部分测试数据待清理", name="清理告警")
                    if checks_passed and ticket_id is not None and not result.ticket_cleaned:
                        pytest.fail(f"未确认测试工单 #{ticket_id} 已清理，请查看 Allure 清理结果")
            finally:
                cleanup.client.close()
