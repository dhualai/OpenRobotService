"""_input_target 必须在容器里存在隐藏文件上传框时仍选中文本控件。

回归背景：`task-resolution-summary` 容器里加入了图片上传（`input type=file`），
`locator("input, textarea").first` 会命中这个隐藏控件，`fill()` 等不到可编辑而超时，
导致 `test_service_account_ticket_lifecycle` 在「解决工单」步骤挂掉。
"""

from __future__ import annotations

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="需要 playwright")

from automation.src.ui_regression.page_actions import UiPageActions  # noqa: E402

HTML = """
<html><body>
  <div data-testid="task-resolution-summary">
    <input type="file" multiple hidden accept="image/*">
    <input type="hidden" name="token" value="x">
    <div class="editor"><textarea placeholder="处理说明"></textarea></div>
  </div>
  <div data-testid="rich-resolution-summary">
    <input type="file" multiple hidden>
    <div class="tiptap ProseMirror" contenteditable="true"></div>
  </div>
  <div data-testid="chat-input"><textarea></textarea></div>
  <div data-testid="task-step-endtime"><input type="text"></div>
</body></html>
"""


@pytest.fixture(scope="module")
def page():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"chromium 不可用: {exc}")
        try:
            page = browser.new_page()
            page.set_content(HTML)
            yield page
        finally:
            browser.close()


def _actions(page):
    actions = object.__new__(UiPageActions)
    actions.page = page
    return actions


def test_picks_textarea_not_file_input(page):
    target = _actions(page)._input_target("task-resolution-summary")
    assert target.evaluate("(el) => el.tagName.toLowerCase()") == "textarea"


def test_can_fill_the_resolved_summary(page):
    actions = _actions(page)
    actions._fill_test_id("task-resolution-summary", "已远程处理完成")
    assert actions._input_target("task-resolution-summary").input_value() == "已远程处理完成"


def test_can_fill_the_rich_text_summary(page):
    actions = _actions(page)
    actions._fill_test_id("rich-resolution-summary", "已重新排查并处理")
    editor = page.get_by_test_id("rich-resolution-summary").locator('[contenteditable="true"]')
    assert editor.inner_text() == "已重新排查并处理"


def test_legacy_selector_would_pick_the_file_input(page):
    """证明这个用例能抓住原 bug：旧选择器命中的是 input[type=file]。"""
    legacy = page.get_by_test_id("task-resolution-summary").first.locator("input, textarea").first
    assert legacy.evaluate("(el) => el.tagName.toLowerCase()") == "input"
    assert legacy.get_attribute("type") == "file"


@pytest.mark.parametrize(("test_id", "expected"), [("chat-input", "textarea"), ("task-step-endtime", "input")])
def test_other_call_sites_unchanged(page, test_id, expected):
    target = _actions(page)._input_target(test_id)
    assert target.evaluate("(el) => el.tagName.toLowerCase()") == expected
