"""P0: transfer the same ticket, verify each actor's actions, then close it."""

import os
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import allure
import pytest
from playwright.sync_api import expect

from automation.src.reporting.business_scenarios import SCENARIOS
from automation.src.reporting.feature_flow_evidence import FeatureFlowEvidence
from automation.src.reporting.ticket_transfer_evidence import TICKET_TRANSFER_STEPS, TICKET_TRANSFER_TITLE
from automation.src.ui_regression.page_actions import UiPageActions

from .conftest import UiRegressionRuntime
from .test_service_account_ticket_lifecycle import (
    SCENARIO_ID,
    _expect_stage,
    _expect_status,
    accepted_ticket,
    resolve_accepted_ticket,
)
from .ticket_step_evidence import clean_recorded_ticket, record_step, write_evidence


pytestmark = [pytest.mark.ui, pytest.mark.e2e]
ACTION_NAMES = ("处理完成", "无法解决", "重新指派")
NEW_RESOLUTION = "自动化验收：新处理人已复核并解决工单。"
TASKS_OPERATE_PERMISSION = ("backend", "tasks", "operate")


def _login_new_handler(handler, username, password):
    with handler.page.expect_response(
        lambda response: response.request.method == "GET"
        and unquote(urlsplit(response.url).path).endswith(f"/api/admin/users/{username}/detail"),
    ) as profile_result:
        handler.login(username, password)
    profile = profile_result.value
    assert profile.ok, f"读取新处理人资料失败: HTTP {profile.status}"
    details = profile.json()
    user_id = str(details.get("id") or "").strip()
    assert user_id, "新处理人资料缺少账号 ID"
    roles = details.get("roles") or {}
    permissions = details.get("permissions") or ()
    grants = [permission.split(":") for permission in permissions]
    assert (
        "admin" not in (roles.get("project_backend") or ())
        and not {"admin", "*"}.intersection(permissions)
        and not any(
            len(grant) == len(TASKS_OPERATE_PERMISSION)
            and all(part in (required, "*") for part, required in zip(grant, TASKS_OPERATE_PERMISSION))
            for grant in grants
        )
    ), "新处理人必须使用普通测试账号"
    return user_id, (details.get("name") or username).strip()


def _expect_handler_actions(user, available):
    for action in ACTION_NAMES:
        button = user.page.get_by_role("button", name=action, exact=True)
        if available:
            expect(button).to_be_visible(timeout=20_000)
        else:
            expect(button).to_have_count(0)
    expect(user.page.get_by_role("button", name="暂停工单", exact=True)).to_have_count(0)


def _read_ticket(user, ticket_id, *, refresh=False):
    url = f"{user.base_url}/tasks/{ticket_id}"
    page = user.page
    if refresh:
        expect(page).to_have_url(url)

    # A reassign starts a detail refresh in the previous document. Its response
    # can match this ticket but lose its body as soon as that document unloads.
    page.goto("about:blank", wait_until="domcontentloaded")
    with page.expect_response(
        lambda response: response.request.method == "GET"
        and urlsplit(response.url).path.endswith(f"/api/tasks/{ticket_id}")
        and parse_qs(urlsplit(response.url).query).get("load_comments") == ["true"],
        timeout=20_000,
    ) as detail_result:
        page.goto(url, wait_until="domcontentloaded")
    response = detail_result.value
    if response.status in (403, 404):
        return None
    assert response.ok, f"回查工单失败: HTTP {response.status}"
    detail = response.json()
    assert detail.get("id") == ticket_id, "回查工单号与本次工单不一致"
    expect(page).to_have_url(url)
    expect(page.get_by_test_id("task-status")).to_be_visible(timeout=20_000)
    return detail


def _transfer_ticket(handler, ticket_id, username, target_id, display_name, assignable_choices):
    assert assignable_choices, "未读取到可指派用户列表响应"
    assert isinstance(assignable_choices, list), "可指派用户列表响应格式错误"
    matches = [
        choice for choice in assignable_choices
        if isinstance(choice, dict)
        and any(username.casefold() in str(choice.get(field) or "").casefold() for field in ("name", "username"))
        and (choice.get("name") or choice.get("username")) == display_name
    ]
    assert (
        len(matches) == 1
        and matches[0].get("username") == username
        and str(matches[0].get("id")) == target_id
    ), "无法唯一确认可指派列表中的新处理人"

    return handler.reassign_ticket(ticket_id, username, display_name)


@allure.feature("摇人吧服务号")
@allure.title("P0：提单 → 接单 → 转派 → 新处理人完成 → 提单人关闭")
def test_service_account_ticket_transfer(ui_regression_runtime: UiRegressionRuntime):
    runtime = ui_regression_runtime
    output = os.getenv("UI_TICKET_TRANSFER_RESULT")
    if os.getenv("UI_REGRESSION_DEPLOYED") != "1" or not output:
        pytest.skip("转派验收需要直连已部署的测试站并启用专项证据")

    evidence = {"steps": {}, "cleanup": "not_created"}
    report = FeatureFlowEvidence(
        "UI-TICKET-TRANSFER-001", TICKET_TRANSFER_TITLE,
        ((key, step.role, step.action, step.expected) for key, step in TICKET_TRANSFER_STEPS.items()),
        output_dir=Path(output).with_name("ticket-transfer-report"),
    )
    if run_id := os.getenv("GITHUB_RUN_ID"):
        report.data["run_id"] = f"{run_id}/{os.getenv('GITHUB_RUN_ATTEMPT', '1')}"
        report.data["trace_id"] = f"{report.data['run_id']}:{report.case_id}"

    @contextmanager
    def report_step(key, label, page, *, complete=True):
        with record_step(evidence, key, label, complete=complete) as result:
            try:
                yield result
            except Exception as error:
                report.data["steps"][key]["error"] = str(error)
                report.capture(key, page, "失败现场")
                raise
            else:
                if complete:
                    report.capture(key, page)

    def initial_step(step_id):
        number = int(step_id[1:])
        if number <= 6:
            group = "submit"
        elif number <= 10:
            group = "accept"
        else:
            group = "resolve"
        step = SCENARIOS[SCENARIO_ID].steps[step_id]
        page = runtime.u1_page
        if 7 <= number <= 10:
            page = runtime.u2_page
        elif number > 10 and step.role != "提单人":
            page = new_handler.page
        return report_step(
            group, f"{step_id} [{step.role}] {step.action}", page, complete=number in (6, 10, 16),
        )

    assignable_choices: list = []

    def capture_assignable(response):
        if (
            response.request.method == "GET"
            and response.ok
            and urlsplit(response.url).path.endswith("/api/tasks/assignable-users")
        ):
            try:
                payload = response.json()
            except Exception:
                return
            if isinstance(payload, list):
                assignable_choices[:] = payload

    try:
        username = os.getenv("UI_REGRESSION_U3_USERNAME", "").strip()
        password = os.getenv("UI_REGRESSION_U3_PASSWORD", "")
        if not username or not password:
            pytest.fail("未配置独立的新处理人测试账号", pytrace=False)
        assert username.casefold() not in {
            runtime.u1_username.casefold(), runtime.u2_username.casefold(),
        }, "新处理人、原处理人和提单人必须是不同账号"

        runtime.u2_page.on("response", capture_assignable)
        with runtime.browser.new_context(
            viewport=runtime.u2_page.viewport_size, locale="zh-CN", timezone_id="Asia/Shanghai",
        ) as new_context:
            new_handler = UiPageActions(new_context.new_page(), runtime.gateway_url)
            target_id, display_name = _login_new_handler(new_handler, username, password)

            with accepted_ticket(
                runtime, step=initial_step, on_cleanup=partial(clean_recorded_ticket, runtime, evidence),
                problem="USP 使用问题，仅用于测试，无现场设备。",
            ) as (reporter, handler, ticket_id):
                report.data["ticket_id"] = ticket_id
                with report_step("permissions_before", "转派前核对原处理人与新处理人的操作权限", new_handler.page):
                    _expect_handler_actions(handler, True)
                    _read_ticket(new_handler, ticket_id)
                    _expect_handler_actions(new_handler, False)

                with report_step("transfer", "原处理人将同一张工单阶段转派给新处理人", handler.page) as step:
                    response = _transfer_ticket(
                        handler, ticket_id, username, target_id, display_name, assignable_choices,
                    )
                    step["http_status"] = response.status
                    assert response.ok, f"确认转派失败: HTTP {response.status}"
                    request_data = response.request.post_data_json
                    assert str(request_data.get("assigned_to")) == target_id, "转派请求接收人与预设不符"
                    detail = response.json().get("ticket") or {}
                    assert detail.get("id") == ticket_id and str(detail.get("assigned_to")) == target_id, (
                        "转派后工单号或实际处理人不符"
                    )

                with report_step("permissions_after", "转派后重新打开工单，核对谁还能操作", new_handler.page):
                    _read_ticket(handler, ticket_id)
                    report.capture("permissions_after", handler.page, "原处理人页面")
                    _expect_handler_actions(handler, False)
                    detail = _read_ticket(new_handler, ticket_id)
                    assert detail and str(detail.get("assigned_to")) == target_id
                    _expect_handler_actions(new_handler, True)
                    _expect_status(new_handler, "in_progress")
                    _expect_stage(new_handler, "初步诊断", "已达成一致")

                resolve_accepted_ticket(
                    reporter, new_handler, ticket_id, NEW_RESOLUTION, step=initial_step, scenario="transfer",
                )

                with report_step("close", "提单人验收新处理人的结果并关闭", reporter.page):
                    detail = _read_ticket(new_handler, ticket_id, refresh=True)
                    assert detail and detail.get("status") == "resolved"
                    expect(new_handler.page.get_by_role("button", name="确认关闭", exact=True)).to_have_count(0)
                    expect(reporter.page.get_by_role("button", name="确认关闭", exact=True)).to_be_visible()
                    reporter.close_ticket()
                    _expect_status(reporter, "closed")

                with report_step("readback", "刷新回查同一工单已关闭且处理人是新处理人", reporter.page):
                    detail = _read_ticket(reporter, ticket_id, refresh=True)
                    assert detail and detail.get("status") == "closed"
                    assert str(detail.get("assigned_to")) == target_id, "刷新后最终处理人与新处理人不一致"
                    _expect_status(reporter, "closed")
                    evidence["cleanup"] = "not_needed"
    finally:
        try:
            runtime.u2_page.remove_listener("response", capture_assignable)
        except Exception:
            pass
        write_evidence(Path(output), evidence)
        for field in ("ticket_id", "cleanup", "status_before_cleanup"):
            if field in evidence:
                report.data[field] = evidence[field]
        actual = {
            "submit": "概览显示已派给本轮原处理人",
            "accept": "状态为处理中，初步诊断已达成一致",
            "permissions_before": "原处理人可处理、标记无法解决和重新指派，新处理人无这三个入口",
            "transfer": "HTTP 200，返回同一工单编号及新处理人 ID",
            "permissions_after": "原处理人的三个操作入口消失，新处理人可操作，初步诊断仍已达成一致",
            "resolve": "状态为已解决，提单人页面显示新处理人提交的解决说明",
            "close": "新处理人无确认关闭入口，提单人点击确认关闭后显示已关闭",
            "readback": "重新加载后工单号、已关闭状态与新处理人均一致",
        }
        for key, result in evidence["steps"].items():
            row = report.data["steps"][key]
            row.update(result)
            if row["outcome"] == "passed":
                row["actual"] = actual[key]
        report.write()
