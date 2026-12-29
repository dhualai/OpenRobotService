"""Verify core navigation by role on the deployed test site."""

from dataclasses import dataclass
import os
import re

import pytest
from playwright.sync_api import Error as PlaywrightError, expect

from automation.src.reporting.feature_flow_evidence import FeatureFlowEvidence
from automation.src.ui_regression.page_actions import UiPageActions

from .conftest import TEST_SITE


pytestmark = [pytest.mark.ui, pytest.mark.e2e]
TIMEOUT = 8_000


@dataclass(frozen=True)
class Entry:
    key: str
    route: str
    menu: tuple[tuple[str, str], ...]
    ready: str
    expected: str


CALL = Entry("call", "/call", (("nav-item-call", "我要摇人"),),
             '[data-testid="chat-input"]', "显示对话输入框")
TASKS = Entry("tasks", "/tasks", (("nav-item-tasks", "系统任务"),),
              '[data-testid="tasks-search"]', "显示工单搜索框")
HANDLER_TASKS = Entry("tasks", TASKS.route, TASKS.menu,
                      "button:has-text('待我处理')", "显示待我处理入口")
LEARNING = Entry("learning", "/tasks/learning", (*TASKS.menu, ("tab", "学习任务")),
                 "h2:text-is('可用课程')", "显示可用课程区域")
ADMIN = Entry("admin", "/admin", (("nav-item-admin", "后台管理"),),
              "h2:text-is('跨项目看板')", "显示后台跨项目看板")
ADMIN_USERS = (*ADMIN.menu, (".dashboard-more-card__label", "其他"),
               (".admin-entries-card__label", "用户与权限"))
ENTRIES_BY_ROLE = {
    "reporter": ("提单人", (CALL, TASKS, LEARNING)),
    "handler": ("处理人", (CALL, HANDLER_TASKS, LEARNING)),
    "admin": ("测试管理员", (
        ADMIN,
        Entry("projects", "/admin/project-manage", (*ADMIN.menu, (".dashboard-more-card__label", "项目管理")),
              'input[placeholder="输入项目名称关键词模糊查找"]', "显示项目搜索框"),
        Entry("knowledge", "/admin/kb", (*ADMIN.menu, (".dashboard-more-card__label", "数据资源"), ("span", "知识库")),
              ".kb-item, .kb-empty:text-is('这个目录下没有内容')", "加载知识库列表或空目录提示"),
        Entry("users", "/admin/users", (*ADMIN_USERS, (".admin-entries-card__label", "用户管理")),
              'input[placeholder="搜索用户名/姓名/部门…"]', "显示用户搜索框"),
        Entry("roles", "/admin/roles", (*ADMIN_USERS, (".admin-entries-card__label", "角色管理")),
              "button:text-is('新建角色')", "显示角色管理操作入口"),
    )),
}


def _open_entry(page, base_url, entry, row):
    row["actual"] = "未能打开测试站工作台"
    page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=TIMEOUT)
    for selector, label in entry.menu:
        row["actual"] = f"菜单入口「{label}」不可见"
        if selector.startswith("nav-item-"):
            control = page.get_by_test_id(selector)
            expect(control).to_contain_text(label, timeout=TIMEOUT)
        elif selector == "tab":
            control = page.get_by_role("tab").filter(has_text=label)
        else:
            control = page.locator(selector).and_(page.get_by_text(label, exact=True))
        expect(control).to_be_visible(timeout=TIMEOUT)
        row["actual"] = f"菜单入口「{label}」可见，点击未成功"
        control.click(timeout=TIMEOUT)
    row["actual"] = f"菜单可见，但未进入预期页面 {entry.route}"
    expect(page).to_have_url(re.compile(rf"^{re.escape(base_url + entry.route)}(?:[?#].*)?$"), timeout=TIMEOUT)
    row["actual"] = f"已进入 {entry.route}，但未能确认{entry.expected}"
    expect(page.locator(entry.ready).first).to_be_visible(timeout=TIMEOUT)
    row["actual"] = f"菜单可见，到达 {entry.route}，{entry.expected}"


@pytest.mark.parametrize("role_id", ENTRIES_BY_ROLE)
def test_service_account_module_entries(ui_regression_runtime, role_id):
    runtime = ui_regression_runtime
    output = os.getenv("UI_MODULE_ENTRY_OUTPUT")
    if not output or os.getenv("UI_REGRESSION_DEPLOYED") != "1" or runtime.gateway_url != f"{TEST_SITE}/app":
        pytest.skip("入口验收仅对已部署的测试站启用")
    role, entries = ENTRIES_BY_ROLE[role_id]
    checks = [("login", role, "登录测试站", "显示工作台导航")]
    checks.extend((entry.key, role, " → ".join(label for _, label in entry.menu), entry.expected) for entry in entries)
    evidence = FeatureFlowEvidence(f"module-entry-{role_id}", role, checks, output_dir=output)
    account = {
        "reporter": (runtime.u1_username, runtime.u1_password),
        "handler": (runtime.u2_username, runtime.u2_password),
        "admin": (os.getenv("UI_REGRESSION_PAUSE_USERNAME", ""), os.getenv("UI_REGRESSION_PAUSE_PASSWORD", "")),
    }[role_id]
    failed = []
    try:
        with runtime.browser.new_context(viewport=runtime.u1_page.viewport_size, locale="zh-CN") as context:
            page = context.new_page()
            try:
                with evidence.step("login", page=page) as row:
                    row["actual"] = "未能登录或工作台导航不可见"
                    if not all(account):
                        row["actual"] = "此角色的测试账号未配置"
                        raise AssertionError(row["actual"])
                    UiPageActions(page, runtime.gateway_url).login(*account)
                    expect(page.get_by_test_id("app-bottom-nav")).to_be_visible(timeout=TIMEOUT)
                    row["actual"] = "已登录并显示工作台导航"
            except (AssertionError, PlaywrightError):
                pytest.fail(f"{role}：{row['actual']}", pytrace=False)
            for entry in entries:
                try:
                    with evidence.step(entry.key, page=page) as row:
                        _open_entry(page, runtime.gateway_url, entry, row)
                except (AssertionError, PlaywrightError):
                    failed.append(row["actual"])
    finally:
        evidence.write()
    if failed:
        pytest.fail(f"{role}：{'；'.join(failed)}", pytrace=False)
