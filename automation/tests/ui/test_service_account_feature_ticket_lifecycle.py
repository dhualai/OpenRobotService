"""Real UI acceptance for the eight-stage feature ticket."""

import os
import re
from contextlib import contextmanager
from datetime import datetime
from uuid import uuid4

import allure
import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, expect

from automation.src.reporting.feature_flow_evidence import FeatureFlowEvidence
from automation.src.ui_regression.cleanup import CleanupManager
from automation.src.ui_regression.page_actions import StepAdvanceError, UiPageActions, default_end_time

from .test_service_account_ticket_lifecycle import PROJECT, PROJECT_ID, _prepare_draft

pytestmark = [pytest.mark.ui, pytest.mark.e2e]
STAGES = ("需求澄清", "评审", "排期", "设计", "开发", "测试", "验收", "发布")
RESOLUTION = "自动化验收：功能工单八阶段流转已验证，本单为测试数据。"
MISSING_ASSIGNEE = "所选下一阶段处理人不存在"

CREATE = ("提单人", "提交功能工单并核对自动派单", "返回工单号，派给指定的测试处理人")
ACCEPT = ("处理人", "找到同一工单并接单", "需求澄清进入进行中且已达成一致")
TAIL_STEPS = (
    ("F10", "处理人", "完成发布并提交解决说明", "工单进入已解决"),
    ("F11", "处理人", "刷新并查看关闭入口", "已解决，处理人无确认关闭入口"),
    ("F12", "提单人", "核对解决说明并确认关闭", "解决说明一致，工单进入已关闭"),
    ("F13", "提单人", "刷新详情并查看完整动态", "状态保持已关闭，解决和关闭记录包含正确操作人与时间"),
)


def expect_feature_status(actor, status):
    expect(actor.page.get_by_test_id("task-status")).to_have_attribute(
        "data-status", status, timeout=20_000,
    )


def expect_feature_stage(actor, name, agreement=None):
    expect(actor.page.get_by_test_id("task-current-step")).to_contain_text(name, timeout=20_000)
    if agreement:
        expect(actor.page.get_by_text(agreement, exact=True)).to_be_visible(timeout=20_000)


def login_feature_actor(actor, username, password):
    """Verify the visible account identity before using this browser session."""
    actor.login(username, password)
    actor.page.get_by_role("button", name="个人信息中心", exact=True).click()
    panel = actor.page.locator(".user-panel__info")
    expect(panel.get_by_text(f"ID: {username}", exact=True)).to_be_visible(timeout=20_000)
    display_name = panel.locator(".user-panel__name").inner_text().strip()
    actor.page.goto(f"{actor.base_url}/call", wait_until="domcontentloaded")
    return display_name or username


def open_feature_ticket(actor, ticket_id):
    page = actor.page
    url = f"{actor.base_url}/tasks/{ticket_id}"
    with page.expect_response(
        lambda response: response.request.method == "GET"
        and response.url.split("?", 1)[0].endswith(f"/api/tasks/{ticket_id}")
        and "load_comments=true" in response.url,
        timeout=20_000,
    ) as result:
        if page.url == url:
            page.reload(wait_until="domcontentloaded")
        else:
            page.goto(url, wait_until="domcontentloaded")
    assert result.value.ok, f"读取工单详情失败，HTTP {result.value.status}"
    detail = result.value.json()
    assert detail.get("id") == ticket_id, "重新打开的工单编号不一致"
    expect(page.get_by_test_id("task-status")).to_be_visible(timeout=20_000)
    return detail


def expect_timeline_status(actor, status, display_name):
    event = actor.page.locator(".op-segment__end").filter(
        has=actor.page.get_by_text(f"进入「{status}」状态", exact=True),
    ).first
    expect(event).to_be_visible(timeout=20_000)
    expect(event.get_by_text(f"由 {display_name} 操作", exact=True)).to_be_visible()
    timestamp = event.locator(".op-segment__time")
    expect(timestamp).to_have_text(re.compile(r"\d{1,2}:\d{2}"))
    return event


def open_feature_timeline(actor, ticket_id):
    actor.page.get_by_role("heading", name=re.compile(r"^工单动态\s*查看全部")).click()
    expect(actor.page).to_have_url(f"{actor.base_url}/tasks/{ticket_id}/operations")


def _cleanup(runtime, evidence, reporter, ticket_id, title):
    if not (ticket_id or reporter.conversation_id):
        return
    manager = CleanupManager(
        runtime.backend_url, u1_username=runtime.u1_username, u1_password=runtime.u1_password,
    )
    try:
        with allure.step("清理本次创建的测试数据"):
            if ticket_id:
                close = manager.close_created_ticket(ticket_id, title, expected_project_id=PROJECT_ID)
                evidence.data["status_before_cleanup"] = close.previous_status
                evidence.data["cleanup"] = (
                    "not_needed" if close.previous_status == close.outcome == "closed" else close.outcome
                )
            if reporter.conversation_id:
                result = manager.cleanup(conversation_id=reporter.conversation_id)
                if result.warnings:
                    evidence.data["cleanup_warning"] = "本轮会话可能未清理"
    except Exception:
        evidence.data["cleanup"] = "failed"
    finally:
        manager.client.close()


@contextmanager
def accepted_feature_ticket(
    runtime, evidence, *, submit_step, accept_step=None, assigned_to_reporter=False, check_pause_permission=False,
):
    """Create a fresh feature ticket and accept it using the configured browser sessions."""
    reporter = UiPageActions(runtime.u1_page, runtime.gateway_url)
    handler = reporter if assigned_to_reporter else UiPageActions(runtime.u2_page, runtime.gateway_url)
    title = f"自动化链路验证-功能-{datetime.now():%Y%m%d%H%M%S}-{uuid4().hex[:8]}"
    ticket_id = None
    evidence.data["cleanup"] = "not_created"

    def accept(assignee):
        handler.open_system_tasks()
        handler.page.get_by_role("button", name=re.compile(r"^待我处理(?:\s*\d+)?$")).click()
        handler.search_ticket(ticket_id, timeout_ms=45_000)
        handler.open_ticket(ticket_id)
        expect(handler.page.get_by_test_id("task-assignee")).to_have_text(assignee)
        expect_feature_status(handler, "new")
        expect_feature_stage(handler, STAGES[0])
        handler.accept_current_step()
        expect_feature_status(handler, "in_progress")
        expect_feature_stage(handler, STAGES[0], "已达成一致")
        if check_pause_permission:
            expect(handler.page.get_by_role("button", name="暂停工单", exact=True)).to_have_count(0)
        return f"#{ticket_id} 已由 {assignee} 接单，需求澄清已达成一致"

    try:
        with evidence.step(submit_step, page=reporter.page) as result:
            assert runtime.gateway_url.rstrip("/") == "https://usp.ep-zl.com/t/app", "本用例要求直连摇人吧测试站"
            reporter_name = login_feature_actor(reporter, runtime.u1_username, runtime.u1_password)
            assignee = reporter_name
            if not assigned_to_reporter:
                assignee = login_feature_actor(handler, runtime.u2_username, runtime.u2_password)
                expected = os.getenv("UI_REGRESSION_U2_DISPLAY_NAME")
                assert not expected or assignee == expected, "处理人显示名与测试配置不符，无法安全指定派单"
            evidence.data.update(reporter_name=reporter_name, handler_name=assignee)
            description = f"[指定处理人：{assignee}]\n测试工单。模拟业务希望工单列表显示当前阶段，用于自动化验收。"
            reporter.start_new_conversation()
            reporter.send_question(
                f"在 {PROJECT_ID}（{PROJECT}）提功能需求（feature）工单，标题：{title}。"
                f"指定处理人：{assignee}。问题：希望工单列表显示当前处理阶段。仅用于测试。请生成工单草稿。"
            )
            reporter.ensure_ticket_draft_modal(project_name=PROJECT)
            _prepare_draft(reporter.page, title, description, ticket_type="feature", initial_stage=STAGES[0])
            ticket_id = reporter.confirm_ticket(title)
            evidence.data.update(ticket_id=ticket_id, cleanup="failed")
            overview = reporter.page.get_by_test_id(f"chat-ticket-overview-{ticket_id}")
            expect(overview.get_by_text(f"已派单 · {assignee}", exact=True)).to_be_visible(timeout=90_000)
            result["actual"] = f"新建 #{ticket_id}，已派给 {assignee}"
            if accept_step is None:
                result["actual"] = accept(assignee)
        if accept_step is not None:
            with evidence.step(accept_step, page=handler.page, screenshot=True) as result:
                result["actual"] = accept(assignee)
        yield reporter, handler, ticket_id
    finally:
        if runtime.gateway_url.rstrip("/") == "https://usp.ep-zl.com/t/app":
            _cleanup(runtime, evidence, reporter, ticket_id, title)


def _advance(handler, ticket_id, stage, result, *, picker_open=False):
    try:
        handler.complete_current_step(
            next_step_name=stage, end_time=default_end_time(2), ticket_id=ticket_id, picker_open=picker_open,
        )
    except StepAdvanceError as error:
        try:
            body = error.response.json()
        except ValueError:
            body = {}
        reason = body.get("detail") if isinstance(body, dict) else None
        result["http_status"] = error.response.status
        if reason == MISSING_ASSIGNEE and error.response.status == 400:
            result["actual"] = f"HTTP 400「{MISSING_ASSIGNEE}」，未进入「{stage}」"
            result["defect"] = "https://usp.ep-zl.com/p/app/tasks/1621"
            try:
                handler.page.get_by_text(f"操作失败: {MISSING_ASSIGNEE}", exact=True).wait_for(timeout=2_000)
            except PlaywrightTimeoutError:
                pass
            raise AssertionError(result["actual"]) from None
        raise
    expect_feature_status(handler, "in_progress")
    return open_feature_ticket(handler, ticket_id)


def _lifecycle_steps():
    steps = [("F01", *CREATE), ("F02", *ACCEPT)]
    for number, (current, target) in enumerate(zip(STAGES, STAGES[1:]), 3):
        steps.extend((
            (f"F{number:02}A", "处理人", f"完成{current}并提交{target}", f"{target}进入待确认，处理人保持不变"),
            (f"F{number:02}B", "提单人", f"确认{target}", f"{target}已达成一致"),
        ))
    return [*steps, *TAIL_STEPS]


@allure.feature("摇人吧功能工单")
@allure.title("功能工单八阶段推进、解决和关闭")
def test_feature_ticket_lifecycle(ui_regression_runtime):
    runtime = ui_regression_runtime
    evidence = FeatureFlowEvidence("UI-TICKET-FEATURE-LIFECYCLE-001", "功能工单八阶段推进、解决和关闭", _lifecycle_steps())
    try:
        with accepted_feature_ticket(runtime, evidence, submit_step="F01", accept_step="F02") as (reporter, handler, ticket_id):
            handler_name = evidence.data["handler_name"]
            ticket = open_feature_ticket(handler, ticket_id)
            assigned_ids = {ticket["assigned_to"], runtime.u2_username}
            for number, (current, target) in enumerate(zip(STAGES, STAGES[1:]), 3):
                with evidence.step(f"F{number:02}A", page=handler.page, screenshot=target == "发布") as result:
                    expect_feature_stage(handler, current, "已达成一致")
                    new_ticket = _advance(handler, ticket_id, target, result)
                    expect_feature_stage(handler, target, "待对方确认")
                    expect(handler.page.get_by_test_id("task-assignee")).to_have_text(handler_name)
                    assert new_ticket["assigned_to"] in assigned_ids, "阶段推进后实际处理人发生变化"
                    assert new_ticket.get("curr_step_endtime"), "新阶段未保存截止时间"
                    result["actual"] = f"已进入「{target}」，等待提单人确认"
                with evidence.step(f"F{number:02}B", page=reporter.page) as result:
                    pending_ticket = open_feature_ticket(reporter, ticket_id)
                    assert pending_ticket["curr_step_endtime"] == new_ticket["curr_step_endtime"], "两角色看到的截止时间不一致"
                    expect_feature_stage(reporter, target, "待你确认")
                    reporter.accept_current_step()
                    expect_feature_stage(reporter, target, "已达成一致")
                    open_feature_ticket(handler, ticket_id)
                    expect_feature_stage(handler, target, "已达成一致")
                    result["actual"] = f"双方回查「{target}」均已达成一致"
            with evidence.step("F10", page=handler.page, screenshot=True) as result:
                handler.resolve_ticket(RESOLUTION, button_name="最末阶段结束，处理完成")
                expect_feature_status(handler, "resolved")
                result["actual"] = "提交解决说明后工单进入「已解决」"
            with evidence.step("F11", page=handler.page) as result:
                open_feature_ticket(handler, ticket_id)
                expect_feature_status(handler, "resolved")
                expect(handler.page.get_by_role("button", name="确认关闭", exact=True)).to_have_count(0)
                result["actual"] = "普通处理人看不到「确认关闭」入口"
            with evidence.step("F12", page=reporter.page, screenshot=True) as result:
                open_feature_ticket(reporter, ticket_id)
                expect_feature_status(reporter, "resolved")
                expect(reporter.page.get_by_text(RESOLUTION, exact=True).first).to_be_visible()
                reporter.close_ticket()
                expect_feature_status(reporter, "closed")
                result["actual"] = "提单人确认关闭，工单进入「已关闭」"
            with evidence.step("F13", page=reporter.page, screenshot=True) as result:
                persisted = open_feature_ticket(reporter, ticket_id)
                expect_feature_status(reporter, "closed")
                assert persisted["assigned_to"] in assigned_ids, "关闭回查的处理人不一致"
                open_feature_timeline(reporter, ticket_id)
                closed = expect_timeline_status(reporter, "已关闭", evidence.data["reporter_name"])
                resolved = expect_timeline_status(reporter, "已解决", handler_name)
                assert closed.evaluate(
                    "(el, other) => !!(el.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING)",
                    resolved.element_handle(),
                ), "动态未按最近操作优先展示"
                result["actual"] = "刷新仍为已关闭，完整动态按顺序记录处理人解决和提单人关闭"
    finally:
        evidence.write()


@allure.feature("摇人吧功能工单")
@allure.title("下一阶段选择与详情的序号一致")
def test_feature_ticket_stage_number(ui_regression_runtime):
    evidence = FeatureFlowEvidence("UI-TICKET-FEATURE-STAGE-NUMBER-001", "阶段选择和详情的编号一致", (
        ("N00", "提单人与处理人", "新建功能单并接单", "需求澄清已达成一致"),
        ("N01", "处理人", "记录选择弹窗中的评审编号", "可识别评审选项及编号"),
        ("N02", "处理人", "提交评审并对比详情编号", "两处均显示第 2 步"),
    ))
    try:
        with accepted_feature_ticket(ui_regression_runtime, evidence, submit_step="N00") as (_, handler, ticket_id):
            with evidence.step("N01", page=handler.page, screenshot=True) as result:
                picker = handler.open_next_step_picker()
                option = picker.locator("option").filter(has_text=re.compile(r"·\s*评审$"))
                expect(option).to_have_count(1)
                picker.select_option(label=option.text_content().strip())
                chosen = picker.locator("option:checked").inner_text().strip()
                number = re.search(r"第\s*(\d+)\s*步", chosen)
                assert number, "评审选项未显示可识别的阶段编号"
                result["actual"] = f"弹窗选项为「{chosen}」"
            with evidence.step("N02", page=handler.page, screenshot=True) as result:
                _advance(handler, ticket_id, "评审", result, picker_open=True)
                expect_feature_stage(handler, "评审")
                detail = handler.page.get_by_text(re.compile(r"^第\s*\d+\s*/\s*8\s*步$"))
                expect(detail).to_be_visible(timeout=20_000)
                shown = detail.inner_text().strip()
                actual_number = re.search(r"\d+", shown).group()
                result["actual"] = f"弹窗「{chosen}」，详情「评审」{shown}"
                if number.group(1) != actual_number:
                    result["defect"] = "https://usp.ep-zl.com/p/app/call/ticket/db_1634"
                assert number.group(1) == actual_number == "2", result["actual"]
    finally:
        evidence.write()
