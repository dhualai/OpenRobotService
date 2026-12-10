import json

import pytest

from automation.src.reporting.business_report import business_summary_markdown, business_summary_page, main
from automation.src.reporting.ticket_transfer_evidence import (
    TICKET_TRANSFER_STEPS, load_ticket_transfer_evidence, load_ticket_transfer_reference,
)


DEPLOY_SHA = "a" * 40
RUN_SHA = "b" * 40
RUN_URL = "https://github.com/dhualai/OpenRobotService/actions/runs/123"

CURRENT_ID = 'id="flow-p0-ticket-transfer"'
REFERENCE_ID = 'id="reference-p0-ticket-transfer"'


@pytest.fixture
def artifact(tmp_path):
    path = tmp_path / "p0-ticket-transfer-evidence.json"
    payload = {
        "run": {
            "commit": RUN_SHA, "deployment_commit": DEPLOY_SHA,
            "application_trees_match": True, "deployment_drift": False,
            "environment": "service-account-test", "run_id": "123", "run_url": RUN_URL,
        },
        "flow": {
            "ticket_id": 960, "cleanup": "not_needed",
            "steps": {key: {"outcome": "passed"} for key in TICKET_TRANSFER_STEPS},
        },
        "account": {"temporary_actor": "disabled"},
    }
    payload["flow"]["steps"]["transfer"]["http_status"] = 200
    return path, payload


def _write(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def _card(report, card_id):
    return report.split(card_id, 1)[1].split("</details>", 1)[0]


@pytest.mark.parametrize("render", [business_summary_page, business_summary_markdown])
def test_report_hides_historical_steps_and_marks_missing_current_evidence(artifact, render):
    path, payload = artifact
    _write(path, payload)
    reference = load_ticket_transfer_reference(path)
    assert reference is not None
    report = render("", show_ticket_transfer=True)
    current = _card(report, CURRENT_ID)
    assert current.count("<td>本次未验证</td>") == 8
    assert REFERENCE_ID not in report
    assert "测试工单 #960" not in report
    assert "测试站页面 · 8/8 步通过" not in report


def test_current_failure_is_visible_without_historical_pass(artifact):
    path, payload = artifact
    _write(path, payload)
    payload["flow"]["steps"]["transfer"] = {"outcome": "failed", "http_status": 403}
    payload["flow"]["cleanup"] = "closed"
    _write(path, payload)
    current = load_ticket_transfer_evidence(path, commit=DEPLOY_SHA)
    assert current is not None
    report = business_summary_page("", ticket_transfer_evidence=current)
    assert "测试站页面 · 3/8 步通过" in report
    assert "确认重新指派返回 HTTP 403" in report
    assert "测试数据清理 · 已清理关闭" in _card(report, CURRENT_ID)
    assert _card(report, CURRENT_ID).count("<td>本次未验证</td>") == 4
    assert REFERENCE_ID not in report


@pytest.mark.parametrize(
    ("commit", "changes"),
    [
        (RUN_SHA, {}),
        (DEPLOY_SHA, {"deployment_drift": True}),
        (DEPLOY_SHA, {"application_trees_match": False}),
        (DEPLOY_SHA, {"environment": "production"}),
    ],
)
def test_current_evidence_requires_the_verified_deployment(artifact, commit, changes):
    path, payload = artifact
    payload["run"].update(changes)
    _write(path, payload)
    assert load_ticket_transfer_evidence(path, commit=commit) is None


def test_account_deactivation_has_separate_outcome(artifact):
    path, payload = artifact
    payload["account"]["temporary_actor"] = "unconfirmed"
    _write(path, payload)
    current = load_ticket_transfer_evidence(path, commit=DEPLOY_SHA)
    report = business_summary_page("", ticket_transfer_evidence=current)
    assert "测试站页面 · 8/8 步通过" in report
    assert "有流程受阻" in report
    assert "临时转派账号停用未确认" in report


def test_cli_outputs_only_current_transfer(artifact, monkeypatch):
    path, payload = artifact
    _write(path, payload)
    monkeypatch.setenv("GITHUB_SHA", DEPLOY_SHA)
    summary_html = path.with_name("summary.html")
    summary_markdown = path.with_name("summary.md")
    report_html = path.with_name("report.html")
    main([
        "--results", str(path.parent / "allure-results"), "--out", str(report_html),
        "--summary-out", str(summary_markdown), "--summary-html-out", str(summary_html),
        "--ticket-transfer-evidence", str(path),
        "--show-ticket-transfer",
    ])
    for name in (summary_html, summary_markdown, report_html):
        report = name.read_text(encoding="utf-8")
        assert "原处理人不再可操作，新处理人可以处理" in _card(report, CURRENT_ID)
        assert REFERENCE_ID not in report
