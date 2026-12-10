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
