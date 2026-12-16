import json

from automation.src.reporting.business_report import load_service_account_ui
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
    lifecycle = source / "service-account-ui-run.json"
    case = {
        "fullName": "tests.ui.test_service_account_ticket_lifecycle#test_service_account_ticket_lifecycle",
        "status": "failed",
        "evidence": {"S03": {"outcome": "passed"}, "S04": {"outcome": "failed"}},
    }
    lifecycle.write_text(json.dumps({**metadata, "case": case}), encoding="utf-8")
    write("learner-course-run.json", deployment_run_attempt="1")
    write("p0-ticket-return-evidence.json", attempt="4")
    write("p0-ticket-transfer-evidence.json", deployment_run_id="14")

    assert stage_deployment_ui_results(tmp_path, **identity) == ["service-account-ui-run.json"]
    staged = load_service_account_ui(
        tmp_path / "ui-business-evidence", commit=identity["commit"], environment="service-account-test",
    )
    assert staged["current"] is True
    assert staged["evidence"] == case["evidence"]
    assert not (tmp_path / "ui-learner-evidence").exists()
    assert not (tmp_path / "ui-ticket-return-evidence").exists()
    assert not (tmp_path / "ui-ticket-transfer-evidence").exists()

    write("learner-course-run.json", deployment_drift=True)
    write("p0-ticket-return-evidence.json", deployment_commit="b" * 40)
    assert stage_deployment_ui_results(tmp_path, **identity) == ["service-account-ui-run.json"]

    lifecycle.write_text(
        json.dumps({**metadata, "deployment_run_attempt": "1", "case": case}), encoding="utf-8",
    )
    assert stage_deployment_ui_results(tmp_path, **identity) == []
    lifecycle.write_text(json.dumps({**metadata, "case": case}), encoding="utf-8")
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
    assert "--show-ticket-transfer" in build_report and "--ticket-transfer-evidence" in build_report
    assert "--ticket-transfer-reference" not in build_report
    assert "p0-ticket-transfer-960.json" not in stage_report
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
