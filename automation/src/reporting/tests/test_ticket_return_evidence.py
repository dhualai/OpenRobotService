"""验收摘要只展示本次服务号退回实跑的可核对证据。"""

import json

import pytest

from automation.src.reporting.business_report import (
    business_summary_markdown,
    business_summary_page,
    main,
)
from automation.src.reporting.ticket_return_evidence import (
    TICKET_RETURN_STEPS,
    load_ticket_return_evidence,
)


RUN_SHA = "a" * 40
DEPLOY_SHA = "b" * 40
RUN_URL = "https://github.com/dhualai/OpenRobotService/actions/runs/123"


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
            "steps": {key: {"outcome": "passed", "http_status": 200} for key in TICKET_RETURN_STEPS},
            "cleanup": "not_needed",
            "reason": "SHOULD_NOT_REACH_THE_REPORT",
        },
    }
    return path, payload


def _write(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_complete_return_flow_in_both_report_forms(artifact):
    path, payload = artifact
    _write(path, payload)

    loaded = load_ticket_return_evidence(path, commit=DEPLOY_SHA)
    assert loaded is not None
    for render in (business_summary_page, business_summary_markdown):
        report = render("", ticket_return_evidence=loaded)
        assert 'id="flow-p0-ticket-return"' in report
        assert "P0 页面实跑 6/6 步通过" in report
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
    assert "P0 页面实跑 2/6 步通过" in report
    assert "退回返回 HTTP 403" in report
    assert report.count("<td>本次未验证</td>") == 3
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
        assert flow.count("<td>本次未验证</td>") == 6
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

    assert "P0 页面实跑 6/6 步通过" in summary.read_text(encoding="utf-8")
    assert "P0 页面实跑 6/6 步通过" in markdown.read_text(encoding="utf-8")
