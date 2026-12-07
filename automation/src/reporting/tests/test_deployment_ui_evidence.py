import json

import pytest

from automation.src.reporting.business_report import main as build_business_report
from automation.src.reporting.ticket_rework_evidence import TICKET_REWORK_STEPS
from automation.src.reporting.deployment_ui_evidence import stage_deployment_ui_results


def test_only_this_deployment_and_attempt_can_contribute_ui_evidence(tmp_path):
    identity = {
        "commit": "a" * 40, "deployment_run_id": "15", "deployment_run_attempt": "2",
        "run_id": "18", "run_attempt": "5",
    }
    metadata = {
        "commit": identity["commit"], "deployment_commit": identity["commit"],
        "deployment_run_id": "15", "deployment_run_attempt": "2", "run_id": "18", "attempt": "5",
        "environment": "service-account-test", "application_trees_match": True,
        "deployment_drift": False,
    }
    source = tmp_path / "ui-deployment-evidence"
    source.mkdir()
    write = lambda filename, **changes: (source / filename).write_text(
        json.dumps({"run": {**metadata, **changes}}), encoding="utf-8",
    )
    write("service-account-ui-run.json")
    write("learner-course-run.json", deployment_run_attempt="1")
    write("p0-ticket-return-evidence.json", attempt="4")
    write("p0-ticket-transfer-evidence.json", deployment_run_id="14")

    assert stage_deployment_ui_results(tmp_path, **identity) == ["service-account-ui-run.json"]
    assert (tmp_path / "ui-business-evidence/service-account-ui-run.json").is_file()
    assert not (tmp_path / "ui-learner-evidence").exists()
    assert not (tmp_path / "ui-ticket-return-evidence").exists()
    assert not (tmp_path / "ui-ticket-transfer-evidence").exists()

    write("learner-course-run.json", deployment_drift=True)
    write("p0-ticket-return-evidence.json", deployment_commit="b" * 40)
    assert stage_deployment_ui_results(tmp_path, **identity) == ["service-account-ui-run.json"]

    write("learner-course-run.json")
    write("p0-ticket-return-evidence.json")
    write("p0-ticket-transfer-evidence.json")
    assert set(stage_deployment_ui_results(tmp_path, **identity)) == {
        "service-account-ui-run.json", "learner-course-run.json", "p0-ticket-return-evidence.json",
        "p0-ticket-transfer-evidence.json",
    }


def test_deployment_report_workflow_waits_for_browser_evidence_and_upload():
    from pathlib import Path

    import yaml

    workflow_dir = Path(__file__).resolve().parents[4] / ".github/workflows"
    gate = yaml.safe_load((workflow_dir / "test-gate.yml").read_text(encoding="utf-8"))["jobs"]
    deploy = yaml.safe_load((workflow_dir / "deploy-split.yml").read_text(encoding="utf-8"))["jobs"]
    ui = yaml.safe_load((workflow_dir / "ui-regression.yml").read_text(encoding="utf-8"))

    queue = next(job for job in deploy.values() if job.get("name") == "Queue test report notification")
    assert queue.get("continue-on-error") is True
    assert queue["needs"] == ["plan", "deploy"]
    assert "needs.deploy.result == 'success'" in queue["if"]
    assert "outputs.environment == 'test'" in queue["if"]
    assert "outputs.action == 'deploy'" in queue["if"]

    ui_job = gate["test-site-ui"]
    assert ui_job["needs"] == "prepare-deployment-report"
    assert ui_job["uses"] == "./.github/workflows/ui-regression.yml"
    assert ui_job["with"]["direct_test_site"] is True and ui_job["with"]["report_suite"] is True
    assert set(ui_job["secrets"]) == set(ui[True]["workflow_call"]["secrets"])
    assert set(ui_job["permissions"].values()) == {"read"}

    report = gate["allure-report"]
    assert "test-site-ui" in report["needs"]
    assert "always()" in report["if"]
    assert "report_run_id" not in gate["prepare-deployment-report"]["outputs"]
    assert "report_run_id" not in gate["structure-guard"]["if"]
    steps = {step.get("name"): index for index, step in enumerate(report["steps"])}
    assert steps["Download this deployment's browser results"] < steps[
        "Accept UI evidence for this deployment and report attempt"
    ] < steps["Build business report"] < steps["Stage report for Pages"]

    build_report = report["steps"][steps["Build business report"]]["run"]
    stage_report = report["steps"][steps["Stage report for Pages"]]["run"]
    assert "--ticket-transfer-reference" in build_report and "--ticket-transfer-evidence" in build_report
    assert "ticket_transfer_reference=transfer_reference" in stage_report
    assert "ticket_transfer_evidence=ticket_transfer" in stage_report
    assert "--ticket-rework-evidence" in build_report and "--show-ticket-rework" in build_report
    assert "ticket_rework_evidence=ticket_rework" in stage_report
    assert "show_ticket_rework=bool(deployment_run)" in stage_report

    browser_steps = ui["jobs"]["ui-regression"]["steps"]
    run_ui = next(step for step in browser_steps if step.get("name") == "Run UI regression")
    assert "inputs.report_suite || inputs.ticket_rework_only" in run_ui["env"]["UI_TICKET_REWORK_RESULT"]
    assert "marker=deployment_acceptance" in run_ui["run"]

    notify = gate["notify-test-deployment"]
    assert notify["needs"] == ["prepare-deployment-report", "allure-report"]
    assert "needs.prepare-deployment-report.result == 'success'" in notify["if"]
    assert "$BUSINESS_REPORT_ATTEMPT" in notify["steps"][0]["run"]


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
                assert block.count("通过 · ") == 5  # Four passed steps and the failed HTTP result.
                assert block.count("本次未验证") == 2
            else:
                assert block.count("通过 · ") == 7
