import json

import pytest

from automation.src.reporting.business_report import main as build_business_report
from automation.src.reporting.deployment_ui_evidence import stage_deployment_ui_results
from automation.src.reporting.ticket_rework_evidence import TICKET_REWORK_STEPS


@pytest.mark.parametrize("failure", ["", "resolve_again", "stale"])
def test_rework_deployment_results_in_business_reports(tmp_path, monkeypatch, failure):
    commit = "a" * 40
    binding = {
        "commit": commit, "deployment_run_id": "15", "deployment_run_attempt": "2",
        "run_id": "18", "run_attempt": "5",
    }
    meta = {
        "commit": commit, "deployment_commit": commit,
        "deployment_run_id": "15", "deployment_run_attempt": "2",
        "run_id": "18", "attempt": "4" if failure == "stale" else "5",
        "environment": "service-account-test", "application_trees_match": True, "deployment_drift": False,
        "run_url": "https://github.com/dhualai/OpenRobotService/actions/runs/18",
    }
    steps = {key: {"outcome": "passed"} for key in TICKET_REWORK_STEPS}
    steps["reopen"]["http_status"] = 200
    if failure == "resolve_again":
        steps[failure] = {"outcome": "failed", "http_status": 409}
    flow = {"ticket_id": 9600, "steps": steps, "cleanup": "closed" if failure else "not_needed"}

    source = tmp_path / "ui-deployment-evidence"
    source.mkdir()
    filename = "p0-ticket-rework-evidence.json"
    (source / filename).write_text(json.dumps({"run": meta, "flow": flow}), encoding="utf-8")
    accepted = stage_deployment_ui_results(tmp_path, **binding)
    assert accepted == ([] if failure == "stale" else [filename])
    results = tmp_path / "allure"
    results.mkdir()
    outputs = [tmp_path / name for name in ("business.html", "summary.md", "summary.html")]
    monkeypatch.setenv("GITHUB_SHA", commit)
    build_business_report([
        "--results", str(results), "--out", str(outputs[0]), "--summary-out", str(outputs[1]),
        "--summary-html-out", str(outputs[2]), "--show-ticket-rework",
        "--ticket-rework-evidence", str(tmp_path / "ui-ticket-rework-evidence" / filename),
    ])
    for report in outputs:
        summary = report.read_text(encoding="utf-8")
        assert 'id="flow-p0-ticket-rework"' in summary
        block = summary.split('id="flow-p0-ticket-rework"', 1)[1].split("</details>", 1)[0]
        assert "验收打回后重新关闭" in block
        assert block.count("<tr>") == 8
        if failure == "stale":
            assert "测试工单 #9600" not in block
            assert block.count("本次未验证") == 7
        else:
            assert "测试工单 #9600" in block
            assert "HTTP 200" in block
            assert "工单号一致，仍为已关闭" in block
            if failure:
                assert "未通过 · HTTP 409" in block
                assert "已清理关闭" in block
                assert block.count("<td>通过 · ") == 4
                assert block.count("本次未验证") == 2
            else:
                assert block.count("<td>通过 · ") == 7
