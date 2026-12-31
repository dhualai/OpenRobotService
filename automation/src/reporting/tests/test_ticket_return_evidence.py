"""验收摘要只展示本次服务号退回实跑的可核对证据。"""

import ast
import base64
import json
from pathlib import Path
import re
from urllib.parse import quote

import pytest

from automation.src.reporting.business_report import (
    business_summary_markdown,
    business_summary_page,
    main,
)
from automation.src.reporting.ticket_return_evidence import (
    TICKET_RETURN_CASE_ID,
    TICKET_RETURN_STEPS,
    load_ticket_return_evidence,
)


RUN_SHA = "a" * 40
DEPLOY_SHA = "b" * 40
RUN_URL = "https://github.com/dhualai/OpenRobotService/actions/runs/123"
SCREENSHOT_URL = f"{RUN_URL}/artifacts/987"


@pytest.fixture()
def artifact(tmp_path):
    path = tmp_path / "p0-ticket-return-evidence.json"
    payload = {
        "run": {
            "commit": RUN_SHA,
            "deployment_commit": DEPLOY_SHA,
            "application_trees_match": True,
            "environment": "service-account-test",
            "run_id": "123",
            "run_url": RUN_URL,
        },
        "flow": {
            "ticket_id": 456,
            "restart_audit_version": 1,
            "steps": {key: {"outcome": "passed", "http_status": 200} for key in TICKET_RETURN_STEPS},
            "cleanup": "not_needed",
            "reason": "SHOULD_NOT_REACH_THE_REPORT",
        },
    }
    return path, payload


def _write(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_return_case_steps_match_the_markdown_and_script():
    automation = Path(__file__).resolve().parents[3]
    case_path = automation / "docs/testing/cases" / f"{TICKET_RETURN_CASE_ID}.md"
    script_path = automation / "tests/ui/test_service_account_ticket_return.py"
    document = case_path.read_text(encoding="utf-8")
    script = ast.parse(script_path.read_text(encoding="utf-8"))
    step_calls = (
        node for node in ast.walk(script)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_step"
    )
    script_keys = [ast.literal_eval(node.args[1]) for node in sorted(step_calls, key=lambda node: node.lineno)]
    regression = document.split("## #1247 回归步骤", 1)[1].split("## 历史验收记录", 1)[0]
    documented_steps = re.findall(r"^\| `(S[0-9]+)`（`([^`]+)`） \|", regression, re.MULTILINE)

    assert f"\n| 用例编号 | `{TICKET_RETURN_CASE_ID}` |" in document
    assert f"(../../../{script_path.relative_to(automation).as_posix()})" in document
    assert script_keys == list(TICKET_RETURN_STEPS)
    assert documented_steps == [(f"S{number:02d}", key) for number, key in enumerate(script_keys, 1)]


def test_complete_return_flow_in_both_report_forms(artifact):
    path, payload = artifact
    _write(path, payload)

    loaded = load_ticket_return_evidence(path, commit=DEPLOY_SHA)
    assert loaded is not None
    for render in (business_summary_page, business_summary_markdown):
        report = render("", ticket_return_evidence=loaded)
        assert 'id="flow-p0-ticket-return"' in report
        assert f"用例编号 · {TICKET_RETURN_CASE_ID}" in report
        for number in range(1, 9):
            assert f'<th scope="row">S{number:02d}. ' in report
        assert "测试站页面 · 8/8 步通过" in report
        assert "测试工单 #456" in report
        assert "刷新并回查工单" in report
        assert RUN_URL in report
        assert "SHOULD_NOT_REACH_THE_REPORT" not in report


@pytest.mark.parametrize("known_response", (False, True))
def test_rejected_return_does_not_mark_cleanup_or_later_steps_as_passed(artifact, known_response):
    path, payload = artifact
    payload["flow"]["steps"]["return"] = {
        "outcome": "failed", "http_status": 403,
        "reason": "suspend_permission" if known_response else "UNVERIFIED_REASON",
    }
    payload["flow"]["status_before_cleanup"] = "in_progress" if known_response else "UNVERIFIED_STATUS"
    payload["flow"]["cleanup"] = "closed"
    _write(path, payload)

    loaded = load_ticket_return_evidence(path, commit=RUN_SHA)
    assert loaded is not None
    report = business_summary_page("", ticket_return_evidence=loaded)
    assert "<td>我要摇人</td><td>工单退回闭环</td>" in report
    assert "测试站页面 · 2/8 步通过" in report
    assert "退回返回 HTTP 403" in report
    assert report.count("<td>本次未验证</td>") == 5
    assert "测试数据清理 · 已清理关闭" in report
    assert ("仅管理员可直接暂停工单" in report) == known_response
    assert ("清理前回查 · 处理中" in report) == known_response
    assert "UNVERIFIED_REASON" not in report and "UNVERIFIED_STATUS" not in report


@pytest.mark.parametrize(
    ("report_sha", "changes"),
    [
        ("c" * 40, {}),
        (RUN_SHA, {"environment": "production"}),
        (RUN_SHA, {"deployment_drift": True}),
        (DEPLOY_SHA, {"application_trees_match": False}),
        (RUN_SHA, {"deployment_commit": "unknown"}),
        (RUN_SHA, {"run_id": ""}),
    ],
)
def test_return_evidence_ignores_stale_or_unscoped_runs(artifact, report_sha, changes):
    path, payload = artifact
    payload["run"].update(changes)
    _write(path, payload)

    loaded = load_ticket_return_evidence(path, commit=report_sha)
    assert loaded is None
    for render in (business_summary_page, business_summary_markdown):
        report = render("", results=[], ticket_return_evidence=loaded)
        flow = report.split('id="flow-p0-ticket-return"', 1)[1].split("</details>", 1)[0]
        assert flow.count("<td>本次未验证</td>") == 8
        assert "本次无对应版本的实跑证据" in report
        assert "测试工单 #456" not in report and RUN_URL not in report


def test_report_cli_can_append_scoped_evidence(artifact, monkeypatch):
    path, payload = artifact
    _write(path, payload)
    monkeypatch.setenv("GITHUB_SHA", DEPLOY_SHA)
    summary = path.with_name("summary.html")
    markdown = path.with_name("summary.md")
    main([
        "--results", str(path.parent / "allure-results"),
        "--out", str(path.with_name("complete.html")),
        "--summary-out", str(markdown),
        "--summary-html-out", str(summary),
        "--ticket-return-evidence", str(path),
    ])

    assert "测试站页面 · 8/8 步通过" in summary.read_text(encoding="utf-8")
    assert "测试站页面 · 8/8 步通过" in markdown.read_text(encoding="utf-8")


def test_legacy_return_results_keep_the_original_six_steps(artifact):
    path, payload = artifact
    del payload["flow"]["restart_audit_version"]
    del payload["flow"]["steps"]["restart"]
    del payload["flow"]["steps"]["restart_audit"]
    _write(path, payload)

    evidence = load_ticket_return_evidence(path, commit=DEPLOY_SHA)
    report = business_summary_page("", ticket_return_evidence=evidence)
    assert "测试站页面 · 6/6 步通过" in report
    assert "重新启动并关闭退回的工单" in report
    assert "在完整动态中核对本次启动和指派记录" not in report


@pytest.mark.parametrize("passed", (True, False))
def test_restart_audit_report_shows_observed_operators_and_step_screenshot(artifact, passed):
    path, payload = artifact
    payload["screenshot_artifact_url"] = SCREENSHOT_URL
    payload["flow"]["steps"]["restart"].update(
        assignee="自动化处理人", screenshots=["p0-ticket-return/工单456-restart-01.png"],
    )
    payload["flow"]["steps"]["restart_audit"].update(
        outcome="passed" if passed else "failed",
        reason="" if passed else "assignment_actor_mismatch",
        startup_operator="自动化提单人",
        assignment_operator="自动化提单人" if passed else "系统",
        assignee="自动化处理人",
        screenshots=[
            "p0-ticket-return/工单456-restart-audit-01.png",
            "p0-ticket-return/工单789-restart-audit-01.png",
            "../UNVERIFIED_SCREENSHOT.png",
        ],
    )
    _write(path, payload)

    evidence = load_ticket_return_evidence(path, commit=DEPLOY_SHA)
    for render in (business_summary_page, business_summary_markdown):
        report = render("", ticket_return_evidence=evidence)
        assert "下载步骤截图" in report
        assert f'href="{SCREENSHOT_URL}"' in report
        assert "工单456-restart-audit-01.png" in report
        assert "工单789-restart-audit-01.png" not in report
        assert "UNVERIFIED_SCREENSHOT" not in report
        assert "启动操作人「自动化提单人」" in report
        assert "指派给「自动化处理人」" in report
        assert ("下载失败截图" in report) is not passed
        if passed:
            assert "指派操作人「自动化提单人」" in report
            assert "测试站页面 · 8/8 步通过" in report
        else:
            assert "指派操作人「系统」" in report
            assert "本次指派记录的操作人与实际账号不一致" in report
            assert "测试站页面 · 5/8 步通过" in report


def test_restart_screenshots_require_the_artifact_url_from_this_run(artifact):
    path, payload = artifact
    payload["screenshot_artifact_url"] = SCREENSHOT_URL.replace("/runs/123/", "/runs/456/")
    payload["flow"]["steps"]["restart_audit"]["screenshots"] = ["p0-ticket-return/工单456-restart-audit-01.png"]
    _write(path, payload)

    evidence = load_ticket_return_evidence(path, commit=DEPLOY_SHA)
    report = business_summary_page("", ticket_return_evidence=evidence)
    assert "下载步骤截图" not in report
    assert payload["screenshot_artifact_url"] not in report


def test_downloaded_business_report_opens_png_and_falls_back_for_missing_screenshot(artifact, monkeypatch):
    path, payload = artifact
    folder = path.parent / "p0-ticket-return"
    folder.mkdir()
    first = "工单456-restart-audit-01.png"
    second = "工单456-restart-audit-02.png"
    third = "工单456-restart-audit-03.png"
    (folder / first).write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X1XcAAAAASUVORK5CYII="
    ))
    (folder / third).write_bytes(b"not a PNG")
    payload["screenshot_artifact_url"] = SCREENSHOT_URL
    payload["flow"]["steps"]["restart_audit"].update(
        outcome="failed", reason="assignment_event_missing",
        screenshots=[f"p0-ticket-return/{name}" for name in (first, second, third)],
    )
    _write(path, payload)
    monkeypatch.setenv("GITHUB_SHA", DEPLOY_SHA)
    full_report = path.with_name("test-report-business.html")
    online_report = path.with_name("summary.html")
    main([
        "--out", str(full_report), "--summary-html-out", str(online_report),
        "--results", str(path.parent / "allure-results"), "--ticket-return-evidence", str(path),
    ])

    downloaded = full_report.read_text(encoding="utf-8")
    online = online_report.read_text(encoding="utf-8")
    relative_href = f'href="{quote(f"p0-ticket-return/{first}")}"'
    assert relative_href in downloaded
    assert relative_href not in online
    assert f'href="{SCREENSHOT_URL}"' in downloaded
    assert f'href="{SCREENSHOT_URL}"' in online
    assert quote(second) not in downloaded and quote(third) not in downloaded
