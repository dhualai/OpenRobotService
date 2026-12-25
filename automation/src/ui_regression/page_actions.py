"""High-level browser actions for the UI business-chain scenario."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import (
    Error as PlaywrightError,
    Locator,
    Page,
    Response,
    TimeoutError as PlaywrightTimeoutError,
    expect,
)


def default_end_time(days: int = 7) -> str:
    """Return the date format accepted by the stage DatePicker."""

    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M")


def _calendar_month_direction(target: date, visible_dates: list[str]) -> str:
    first_shown = min(date.fromisoformat(value) for value in visible_dates)
    return "prev" if target < first_shown else "next"


class StepAdvanceError(AssertionError):
    """An HTTP failure during the stage transition initiated by the browser."""

    def __init__(self, response: Response):
        super().__init__(f"推进阶段失败: HTTP {response.status}")
        self.response = response


class UiPageActions:
    """Wrap real page interactions without bypassing the frontend."""

    def __init__(self, page: Page, base_url: str):
        self.page = page
        self.base_url = base_url.rstrip("/")
        self.conversation_id: int | None = None

    def login(self, username: str, password: str) -> None:
        self.page.goto(f"{self.base_url}/login?debug=true", wait_until="domcontentloaded")
        if not self.page.url.startswith(f"{self.base_url}/"):
            raise AssertionError("登录页跳出了已配置的测试站")
        self.page.get_by_test_id("login-username").fill(username)
        try:
            self.page.get_by_test_id("login-password").fill(password)
        except PlaywrightError:
            raise AssertionError("无法填写测试站口令输入框") from None
        self.page.get_by_test_id("login-submit").click()
        self.page.wait_for_url(
            lambda url: url.startswith(f"{self.base_url}/") and "/login" not in url,
            timeout=20_000,
        )
        self._wait_for_login_success_toast()

    def start_new_conversation(self) -> None:
        self.conversation_id = None
        self.page.get_by_test_id("chat-new-conversation").click()

    def send_question(self, question: str) -> None:
        self._fill_test_id("chat-input", question)
        with self.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.rstrip("/").endswith("/api/call/conversations")
            )
        ) as response_info:
            self.page.get_by_test_id("chat-send").first.click()
        response = response_info.value
        if not response.ok:
            raise AssertionError(f"创建会话失败: HTTP {response.status}")
        body = response.json()
        conversation_id = body.get("id") or (body.get("data") or {}).get("id")
        if conversation_id is not None:
            self.conversation_id = int(conversation_id)
        expect(self.page.get_by_test_id("chat-transfer-ticket")).to_be_visible(
            timeout=30_000
        )

    def ensure_ticket_draft_modal(self, *, project_name: str | None = None) -> None:
        modal = self.page.locator('[data-testid="chat-ticket-draft-modal"]:visible')
        spinner = self.page.locator(".chat-send-btn__spinner:visible")
        expect(spinner).to_be_hidden(timeout=60_000)
        try:
            modal.wait_for(state="visible", timeout=5_000)
            return
        except PlaywrightTimeoutError:
            pass
        transfer = self.page.get_by_test_id("chat-transfer-ticket")
        transfer.click()
        if project_name:
            choice = self.page.locator("button.chat-proj-choices__btn:enabled:visible").filter(
                has=self.page.get_by_text(project_name, exact=True),
            ).last
            missing_info = self.page.locator(".chat-ticket-missing:visible")
            expect(modal.or_(choice).or_(missing_info).first).to_be_visible(timeout=35_000)
            if not modal.is_visible() and not choice.is_visible() and missing_info.is_visible():
                raise AssertionError("转工单后页面提示工单信息不足，未生成草稿")
            if not modal.is_visible() and choice.is_visible():
                choice.click()
                expect(spinner).to_be_hidden(timeout=60_000)
                if not modal.is_visible():
                    transfer.click()
        expect(modal).to_be_visible(timeout=35_000)

    def confirm_ticket(self, expected_title: str) -> int:
        expect(self.page.get_by_test_id("chat-ticket-title")).to_have_value(
            expected_title,
            timeout=20_000,
        )
        confirm_button = self.page.get_by_test_id("chat-ticket-confirm")
        expect(confirm_button).to_be_enabled(timeout=10_000)
        with self.page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and response.url.split("?", 1)[0].endswith("/api/ai/qa/ticket/confirm")
            ),
            timeout=45_000,
        ) as response_info:
            confirm_button.click()
        response = response_info.value
        if response.status != 200:
            raise AssertionError(f"确认提单失败: HTTP {response.status}")
        data = response.json().get("data") or {}
        ticket_id = data.get("db_id")
        if not ticket_id:
            raise AssertionError("确认提单响应缺少 db_id")
        return int(ticket_id)

    def open_system_tasks(self) -> None:
        self.page.get_by_test_id("nav-item-tasks").click()
        expect(self.page.get_by_test_id("tasks-search")).to_be_visible(
            timeout=20_000
        )

    def search_ticket(self, ticket_id: int, timeout_ms: int = 20_000) -> None:
        self.page.get_by_test_id("tasks-search").fill(str(ticket_id))
        expect(self.page.get_by_test_id(f"task-card-{ticket_id}")).to_be_visible(
            timeout=timeout_ms
        )

    def open_ticket(self, ticket_id: int) -> None:
        self.page.get_by_test_id(f"task-card-{ticket_id}").click()
        expect(self.page.get_by_test_id("task-status")).to_be_visible(
            timeout=20_000
        )

    def open_ticket_fresh(self, ticket_id: int) -> None:
        self.open_system_tasks()
        self.search_ticket(ticket_id)

        def is_ticket_detail(response: Response) -> bool:
            url = urlsplit(response.url)
            return (
                response.request.method == "GET"
                and url.path.endswith(f"/api/tasks/{ticket_id}")
                and parse_qs(url.query).get("load_comments") == ["true"]
            )

        # The list can render a preview before the detail request completes.
        with self.page.expect_response(is_ticket_detail, timeout=20_000) as detail_result:
            self.page.get_by_test_id(f"task-card-{ticket_id}").click()

        detail = detail_result.value
        assert detail.ok, f"重新打开工单详情失败: HTTP {detail.status}"
        assert detail.json().get("id") == ticket_id, "重新打开的详情与本次工单号不一致"
        expect(self.page).to_have_url(f"{self.base_url}/tasks/{ticket_id}")
        expect(self.page.get_by_test_id("task-status")).to_be_visible(timeout=20_000)

    def accept_current_step(self) -> None:
        with self.page.expect_response(
            lambda response: "/respond" in response.url
        ) as response_info:
            self._click_test_id("task-accept")
        if response_info.value.status != 200:
            raise AssertionError(
                f"确认接单失败: HTTP {response_info.value.status}"
            )

    def open_next_step_picker(self) -> Locator:
        self._click_test_id("task-complete-step")
        picker = self.page.get_by_test_id("task-step-next")
        expect(picker).to_be_visible(timeout=10_000)
        return picker

    def reassign_ticket(self, ticket_id: int, username: str, display_name: str) -> Response:
        """Assign an active ticket through its detail-page dialog."""
        page = self.page
        dialog = page.locator(".ticket-edit").filter(
            has=page.get_by_role("heading", name="重新指派", exact=True),
        )
        page.get_by_role("button", name="重新指派", exact=True).click()
        expect(dialog).to_be_visible()
        dialog.get_by_role("button", name="请选择处理人").click()

        picker = dialog.locator(".user-select__panel")
        picker.get_by_role("textbox").fill(username)
        option = picker.locator(".user-select__item").filter(
            has=page.locator(".user-select__item-name").get_by_text(display_name, exact=True),
        )
        expect(option).to_have_count(1)
        option.click()
        dialog.get_by_role("button").filter(
            has=page.get_by_text("阶段转派", exact=True),
        ).click()
        with page.expect_response(
            lambda response: response.request.method == "PUT"
            and urlsplit(response.url).path.endswith(f"/api/tasks/{ticket_id}"),
        ) as transfer_result:
            dialog.get_by_role("button", name="确认指派", exact=True).click()
        return transfer_result.value

    def complete_current_step(
        self,
        *,
        next_step_name: str | None = None,
        end_time: str | None = None,
        ticket_id: int | None = None,
        picker_open: bool = False,
    ) -> None:
        step_select = self.page.get_by_test_id("task-step-next") if picker_open else self.open_next_step_picker()
        if next_step_name:
            matching_options = step_select.locator("option").filter(
                has_text=next_step_name
            )
            if matching_options.count() == 0:
                available = step_select.locator("option").all_inner_texts()
                raise AssertionError(
                    f"未找到下一阶段「{next_step_name}」，可选阶段：{available}"
                )
            option_value = matching_options.first.get_attribute("value")
            if not option_value:
                raise AssertionError(f"下一阶段「{next_step_name}」缺少 option value")
            step_select.select_option(value=option_value)
        else:
            options = step_select.locator("option:not([disabled])")
            values = options.evaluate_all(
                "(nodes) => nodes.map((node) => node.value).filter(Boolean)"
            )
            if not values:
                raise AssertionError("没有可选的下一阶段")
            step_select.select_option(value=values[0])

        self._fill_date_picker("task-step-endtime", end_time or default_end_time())
        expect(self._click_target("task-step-submit")).to_be_enabled(timeout=10_000)
        path = f"/api/tasks/{ticket_id}/complete-step" if ticket_id is not None else "/complete-step"
        with self.page.expect_response(
            lambda response: response.request.method == "POST"
            and urlsplit(response.url).path.endswith(path),
        ) as response_info:
            self._click_test_id("task-step-submit")
        response = response_info.value
        if response.status != 200:
            raise StepAdvanceError(response)

    def resolve_ticket(self, summary: str, *, button_name: str | None = None) -> None:
        if button_name is None:
            self._click_test_id("task-resolve")
        else:
            self.page.get_by_role("button", name=button_name, exact=True).click()
        self._fill_test_id("task-resolution-summary", summary)
        with self.page.expect_response(
            lambda response: "/status" in response.url
        ) as response_info:
            self._click_test_id("task-resolve-confirm")
        if response_info.value.status != 200:
            raise AssertionError(
                f"提交已解决失败: HTTP {response_info.value.status}"
            )

    def reopen_ticket(self, ticket_id: int, stage: str, end_time: str) -> Response:
        self.page.get_by_role("button", name="未解决", exact=True).click()
        popup = self.page.locator(".ticket-edit").filter(
            has=self.page.get_by_role("heading", name="标记未解决", exact=True),
        )
        expect(popup).to_be_visible(timeout=20_000)
        stages = popup.get_by_role("combobox")
        option = stages.locator("option").filter(has_text=re.compile(rf"·\s*{re.escape(stage)}$"))
        expect(option).to_have_count(1)
        value = option.get_attribute("value")
        assert value, f"打回阶段「{stage}」没有可选值"
        stages.select_option(value=value)
        self._select_date(popup.get_by_placeholder("点击选择节点结束时间"), end_time)

        with self.page.expect_response(
            lambda response: response.request.method == "POST"
            and urlsplit(response.url).path.endswith(f"/api/tasks/{ticket_id}/reopen-step"),
        ) as result:
            popup.get_by_role("button", name="确认打回", exact=True).click()
        return result.value

    def close_ticket(self) -> None:
        with self.page.expect_response(
            lambda response: "/status" in response.url
        ) as response_info:
            self._click_test_id("task-close")
        if response_info.value.status != 200:
            raise AssertionError(
                f"确认关闭失败: HTTP {response_info.value.status}"
            )

    def status_text(self) -> str:
        return self.page.get_by_test_id("task-status").inner_text().strip()

    def _fill_test_id(self, test_id: str, value: str) -> None:
        target = self._input_target(test_id)
        target.fill(value)

    def _fill_date_picker(self, test_id: str, value: str) -> None:
        self._select_date(self._input_target(test_id), value)

    def _select_date(self, target: Locator, value: str) -> None:
        target.click()

        days = self.page.locator("td.ant-picker-cell[title]")
        popup = self.page.locator(".ant-picker-dropdown:not(.ant-picker-dropdown-hidden)").filter(has=days).last
        day_cells = popup.locator("td.ant-picker-cell[title]")

        target_date = datetime.strptime(value, "%Y-%m-%d %H:%M").date()
        date_cell = popup.locator(f'td[title="{target_date.isoformat()}"]')
        for _ in range(24):
            expect(day_cells.first).to_be_visible(timeout=10_000)
            if date_cell.count():
                break
            visible_dates = day_cells.evaluate_all(
                r"(cells) => cells.map(cell => cell.title).filter(value => /^\d{4}-\d{2}-\d{2}$/.test(value))"
            )
            if not visible_dates:
                self.page.wait_for_timeout(300)
                visible_dates = day_cells.evaluate_all(
                    r"(cells) => cells.map(cell => cell.title).filter(value => /^\d{4}-\d{2}-\d{2}$/.test(value))"
                )
            if not visible_dates:
                raise AssertionError("日期控件未显示可选日期")
            direction = _calendar_month_direction(target_date, visible_dates)
            popup.locator(f"button.ant-picker-header-{direction}-btn").click()
            self.page.wait_for_timeout(300)
        if not date_cell.count():
            raise AssertionError(f"日期控件中找不到目标日期：{target_date.isoformat()}")

        date_cell.first.click()
        ok_button = popup.locator(".ant-picker-ok button")
        expect(ok_button).to_be_enabled(timeout=10_000)
        ok_button.click()
        expect(popup).to_be_hidden(timeout=10_000)

    def _input_target(self, test_id: str) -> Locator:
        locator = self.page.get_by_test_id(test_id).first
        is_text_control = locator.evaluate(
            '(element) => ["INPUT", "TEXTAREA"].includes(element.tagName) || element.isContentEditable'
        )
        if is_text_control:
            return locator
        # 解决方式的富文本编辑器与旧文本框共用容器标识，容器也可能含隐藏上传框。
        return locator.locator(
            'input:not([type="file"]):not([type="hidden"]):visible, textarea:visible, '
            '[contenteditable="true"]:visible, [contenteditable="plaintext-only"]:visible'
        ).first

    def _wait_for_login_success_toast(self) -> None:
        toast = self.page.get_by_text("登录成功", exact=True).last
        try:
            expect(toast).to_be_visible(timeout=5_000)
        except AssertionError:
            return
        expect(toast).to_be_hidden(timeout=10_000)

    def _click_test_id(self, test_id: str) -> None:
        target = self._click_target(test_id)
        target.click()

    def _click_target(self, test_id: str) -> Locator:
        marker = self.page.get_by_test_id(test_id).first
        tag_name = marker.evaluate("(element) => element.tagName.toLowerCase()")
        target: Locator = marker
        if tag_name != "button":
            target = marker.locator("xpath=following-sibling::button[1]")
            if target.count() == 0:
                target = marker.locator("xpath=.//button[1]")
        expect(target).to_be_visible(timeout=20_000)
        return target
