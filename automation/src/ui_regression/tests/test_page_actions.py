"""Unit tests for page-action helpers."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from playwright.sync_api import Error as PlaywrightError, sync_playwright

from automation.src.ui_regression.page_actions import (
    UiPageActions,
    _calendar_month_direction,
    default_end_time,
)
from automation.tests.ui.test_service_account_ticket_transfer import _read_ticket


def test_default_end_time_is_future_and_formatted():
    value = default_end_time(days=3)
    parsed = datetime.strptime(value, "%Y-%m-%d %H:%M")

    assert parsed > datetime.now()


def test_date_picker_moves_from_displayed_month():
    shown = ["2026-11-30", "2026-12-01", "2027-01-03"]
    assert _calendar_month_direction(date(2026, 11, 27), shown) == "prev"
    assert _calendar_month_direction(date(2027, 1, 10), shown) == "next"


def test_draft_modal_wait_ignores_hidden_dom_before_project_choice():
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except PlaywrightError as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        try:
            page = browser.new_page()
            page.set_content("""
                <div data-testid="chat-ticket-draft-modal" id="draft" hidden>工单草稿</div>
                <button data-testid="chat-transfer-ticket"
                        onclick="document.querySelector('#project').hidden = false">
                    转工单
                </button>
                <button id="project" class="chat-proj-choices__btn" hidden
                        onclick="document.querySelector('#draft').hidden = false; this.disabled = true">
                    摇人吧服务号-测试
                </button>
            """)
            UiPageActions(page, "http://localhost").ensure_ticket_draft_modal(
                project_name="摇人吧服务号-测试",
            )
            assert page.get_by_test_id("chat-ticket-draft-modal").is_visible()
            assert page.locator("#project").is_disabled()
        finally:
            browser.close()


def test_date_picker_waits_for_calendar_cells():
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except PlaywrightError as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        try:
            page = browser.new_page()
            page.set_content("""
                <button id="open">选择日期</button>
                <div id="popup" class="ant-picker-dropdown" hidden>
                    <table><tbody id="days"></tbody></table>
                    <div class="ant-picker-ok"><button disabled>确定</button></div>
                </div>
                <script>
                    document.querySelector('#open').onclick = () => {
                        document.querySelector('#popup').hidden = false;
                        setTimeout(() => {
                            const cell = document.querySelector('#days').insertRow().insertCell();
                            cell.className = 'ant-picker-cell';
                            cell.title = '2026-12-07';
                            cell.textContent = '7';
                            cell.onclick = () => {
                                document.querySelector('.ant-picker-ok button').disabled = false;
                            };
                        }, 350);
                    };
                    document.querySelector('.ant-picker-ok button').onclick = () => {
                        document.querySelector('#popup').hidden = true;
                    };
                </script>
            """)
            UiPageActions(page, "http://localhost")._select_date(page.locator("#open"), "2026-12-07 12:00")
            assert page.locator("#popup").is_hidden()
        finally:
            browser.close()


@pytest.mark.parametrize(
    ("status", "detail_id", "expected_error"),
    [
        (200, 42, None),
        (403, 42, "HTTP 403"),
        (200, 41, "本次工单号不一致"),
    ],
)
def test_open_ticket_fresh_requires_the_requested_detail(status, detail_id, expected_error):
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except PlaywrightError as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        try:
            page = browser.new_page()
            base_url = "https://ui-fixture.test/t/app"
            seen = []

            def serve_detail(route):
                seen.append(route.request.url)
                if route.request.url.endswith("/42?load_comments=true"):
                    route.fulfill(status=status, json={"id": detail_id})
                else:
                    route.fulfill(json={"id": 41})

            page.route("**/api/tasks/*", serve_detail)
            page.route(f"{base_url}/start", lambda route: route.fulfill(
                content_type="text/html; charset=utf-8",
                body="""
                    <button data-testid="nav-item-tasks"
                            onclick="document.querySelector('#list').hidden = false">
                        系统任务
                    </button>
                    <section id="list" hidden>
                        <input data-testid="tasks-search"
                               oninput="document.querySelector('#card').hidden = this.value !== '42'">
                        <button id="card" data-testid="task-card-42" hidden>工单 42</button>
                    </section>
                    <div id="preview" data-testid="task-status" hidden>处理中</div>
                    <script>
                        document.querySelector('#card').onclick = async () => {
                            history.pushState(null, '', '/t/app/tasks/42');
                            document.querySelector('#preview').hidden = false;
                            await fetch('/t/api/tasks/41?load_comments=true');
                            await fetch('/t/api/tasks/42?load_comments=false');
                            await fetch('/t/api/tasks/42?load_comments=true');
                        };
                    </script>
                """,
            ))
            page.goto(f"{base_url}/start")
            actions = UiPageActions(page, base_url)
            if expected_error:
                with pytest.raises(AssertionError, match=expected_error):
                    actions.open_ticket_fresh(42)
            else:
                actions.open_ticket_fresh(42)
            assert page.get_by_test_id("task-status").is_visible()
            assert seen[-1].endswith("/42?load_comments=true")
        finally:
            browser.close()


@pytest.mark.parametrize(
    ("status", "detail_id", "expected_error"),
    [(200, 42, None), (403, 42, None), (404, 42, None), (200, 41, "工单号"), (500, 42, "HTTP 500")],
)
def test_transfer_readback_starts_after_the_old_document_has_closed(status, detail_id, expected_error):
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except PlaywrightError as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        try:
            page = browser.new_page()
            base_url = "https://ui-fixture.test/t/app"
            target = f"{base_url}/tasks/42"
            navigations = []
            page.on("framenavigated", lambda frame: navigations.append(frame.url))

            def serve_detail(route):
                if route.request.url.endswith("/42?load_comments=true"):
                    route.fulfill(status=status, json={"id": detail_id})
                else:
                    route.fulfill(json={"id": 41})

            page.route("**/api/tasks/*", serve_detail)
            page.route(target, lambda route: route.fulfill(
                content_type="text/html; charset=utf-8",
                body="""
                    <div data-testid="task-status" hidden>处理中</div>
                    <script>
                        (async () => {
                            await fetch('/t/api/tasks/42?load_comments=false');
                            const result = await fetch('/t/api/tasks/42?load_comments=true');
                            if (result.ok) document.querySelector('[data-testid=task-status]').hidden = false;
                        })();
                    </script>
                """,
            ))
            page.goto(target)
            user = UiPageActions(page, base_url)
            if expected_error:
                with pytest.raises(AssertionError, match=expected_error):
                    _read_ticket(user, 42, refresh=True)
            else:
                expected = {"id": 42} if status == 200 else None
                assert _read_ticket(user, 42, refresh=True) == expected
            assert navigations[-2:] == ["about:blank", target]
        finally:
            browser.close()
