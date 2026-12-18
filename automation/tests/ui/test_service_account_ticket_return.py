"""Test-station P0: create, accept, return, close, and reload the same ticket."""

from __future__ import annotations

import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import allure
import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect

from automation.src.ui_regression.cleanup import CleanupManager
from automation.src.ui_regression.page_actions import UiPageActions

from .conftest import UiRegressionRuntime
from .test_service_account_ticket_lifecycle import (
    PROJECT,
    _expect_status,
    _prepare_draft,
    _reopen,
)

pytestmark = [pytest.mark.ui, pytest.mark.e2e]
RETURN_REASON = "自动化验收：请补充问题现场信息。"
SUSPEND_PERMISSION_ERROR = "仅管理员可直接暂停工单"


@contextmanager
def _step(evidence, key, label):
    with allure.step(label):
        step = evidence["steps"].setdefault(key, {})
        try:
            yield step
        except AssertionError:
            step["outcome"] = "failed"
            raise
        except Exception:
            step["outcome"] = "broken"
            raise
        else:
            step["outcome"] = "passed"


def _status_update(ticket_id):
    def matches(response):
        return response.request.method == "PATCH" and urlsplit(response.url).path.endswith(
            f"/api/tasks/{ticket_id}/status"
        )

    return matches


def _record_http_result(response, evidence, action):
    evidence["http_status"] = response.status
    if action == "退回工单" and response.status == 403:
        try:
            body = response.json()
        except (ValueError, PlaywrightError):
            body = {}
        if isinstance(body, dict) and body.get("detail") == SUSPEND_PERMISSION_ERROR:
            evidence["reason"] = "suspend_permission"
    assert response.ok, f"{action}失败: HTTP {response.status}"


def _write_evidence(path, evidence):
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_suffix(".tmp")
    staged.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    staged.replace(path)


@allure.feature("摇人吧服务号")
@allure.title("P0：提单 → 接单 → 退回 → 提单人重新启动并关闭 → 刷新回查")
@pytest.mark.deployment_acceptance
def test_service_account_ticket_return(ui_regression_runtime: UiRegressionRuntime):
    runtime = ui_regression_runtime
    if os.getenv("UI_REGRESSION_DEPLOYED") != "1":
        pytest.skip("工单退回专项需要直连已部署的测试站")
    assignee = os.getenv("UI_REGRESSION_U2_DISPLAY_NAME")
    if not assignee:
        pytest.fail("UI_REGRESSION_U2_DISPLAY_NAME is required", pytrace=False)

    run_id = f"{datetime.now(timezone.utc):%Y%m%d%H%M%S}-{secrets.token_hex(3)}"
    title = f"自动化链路验证-退回关闭-{run_id}"
    description = f"[指定处理人：{assignee}]\nUSP 使用问题，仅用于测试，无现场设备。"
    question = (
        f"请为项目 Leo_test（{PROJECT}）生成报障（problem）工单草稿。"
        f"标题：{title}。{description} 请直接生成工单草稿。"
    )
    reporter = UiPageActions(runtime.u1_page, runtime.gateway_url)
    handler = UiPageActions(runtime.u2_page, runtime.gateway_url)
    output = os.getenv("UI_TICKET_RETURN_RESULT")
    evidence = {"steps": {}, "cleanup": "not_created"}
    ticket_id = None

    try:
        with _step(evidence, "submit", "提单人创建并确认工单"):
            reporter.login(runtime.u1_username, runtime.u1_password)
            reporter.start_new_conversation()
            reporter.send_question(question)
            reporter.ensure_ticket_draft_modal(project_name=PROJECT)
            _prepare_draft(reporter.page, title, description)
            ticket_id = reporter.confirm_ticket(title)
            evidence["ticket_id"] = ticket_id
            overview = reporter.page.get_by_test_id(f"chat-ticket-overview-{ticket_id}")
            expect(overview.get_by_text(f"已派单 · {assignee}", exact=True)).to_be_visible(
                timeout=90_000,
            )

        with _step(evidence, "accept", "普通处理人接单并核对状态"):
            handler.login(runtime.u2_username, runtime.u2_password)
            handler.open_system_tasks()
            handler.page.get_by_role(
                "button", name=re.compile(r"^待我处理(?:\s*\d+)?$"),
            ).click()
            handler.search_ticket(ticket_id, timeout_ms=45_000)
            handler.open_ticket(ticket_id)
            expect(handler.page.get_by_test_id("task-assignee")).to_have_text(assignee)
            _expect_status(handler, "new")
            handler.accept_current_step()
            _expect_status(handler, "in_progress")
            expect(handler.page.get_by_role("button", name="暂停工单", exact=True)).to_have_count(0)

        with _step(evidence, "return", "普通处理人填写原因并确认退回") as step:
            handler.page.get_by_role("button", name="退回工单", exact=True).click()
            handler.page.get_by_placeholder("请输入退回原因（必填）").fill(RETURN_REASON)
            with handler.page.expect_response(_status_update(ticket_id)) as result:
                handler.page.get_by_role("button", name="确认退回", exact=True).click()
            _record_http_result(result.value, step, "退回工单")
            expect(handler.page.get_by_text(re.compile("^已退回工单"))).to_be_visible(
                timeout=20_000,
            )

        with _step(evidence, "receive", "提单人接回同一工单并回查退回原因"):
            _reopen(reporter, ticket_id)
            _expect_status(reporter, "new")
            expect(reporter.page.get_by_role("heading", name=title, exact=True)).to_be_visible()
            creator = reporter.page.locator(".detail-info-item").filter(
                has=reporter.page.get_by_text("创建人", exact=True),
            ).locator(".detail-info-item__value")
            creator_name = creator.inner_text().strip()
            assert creator_name and creator_name != "-"
            expect(reporter.page.get_by_test_id("task-assignee")).to_have_text(creator_name)
            expect(reporter.page.get_by_text(f"退回原因：{RETURN_REASON}", exact=True)).to_be_visible(
                timeout=20_000,
            )
            expect(reporter.page.get_by_role("button", name="启动工单", exact=True)).to_be_visible()

        with _step(evidence, "close", "提单人重新启动工单并关闭") as step:
            reporter.page.get_by_role("button", name="启动工单", exact=True).click()
            with reporter.page.expect_response(_status_update(ticket_id)) as result:
                reporter.page.get_by_role("button", name="跳过，自动派单", exact=True).click()
            _record_http_result(result.value, step, "启动工单")
            _expect_status(reporter, "in_progress")
            reporter.resolve_ticket("自动化验收：退回后创建人重新启动并关闭工单。")
            _expect_status(reporter, "resolved")
            with reporter.page.expect_response(_status_update(ticket_id)) as result:
                reporter.page.get_by_role("button", name="确认关闭", exact=True).click()
            _record_http_result(result.value, step, "关闭工单")
            _expect_status(reporter, "closed")

        with _step(evidence, "readback", "刷新核对同一工单仍为已关闭"):
            reporter.page.reload(wait_until="domcontentloaded")
            expect(reporter.page).to_have_url(f"{reporter.base_url}/tasks/{ticket_id}")
            expect(reporter.page.get_by_role("heading", name=title, exact=True)).to_be_visible()
            _expect_status(reporter, "closed")
            evidence["cleanup"] = "not_needed"
    finally:
        try:
            if ticket_id is not None or reporter.conversation_id is not None:
                cleanup = CleanupManager(
                    runtime.backend_url,
                    u1_username=runtime.u1_username,
                    u1_password=runtime.u1_password,
                )
                try:
                    with allure.step("独立清理测试数据"):
                        if ticket_id is not None and evidence["cleanup"] != "not_needed":
                            evidence["cleanup"] = "failed"
                            close = cleanup.close_created_ticket(ticket_id, title)
                            evidence["cleanup"] = close.outcome
                            if close.previous_status:
                                evidence["status_before_cleanup"] = close.previous_status
                        if reporter.conversation_id is not None:
                            cleanup.cleanup(conversation_id=reporter.conversation_id)
                finally:
                    cleanup.client.close()
        finally:
            if output:
                _write_evidence(Path(output), evidence)
