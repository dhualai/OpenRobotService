from pathlib import Path

import yaml


WORKFLOWS = Path(__file__).resolve().parents[4] / ".github/workflows"
TECHNICAL_ARTIFACTS = {
    "quality-gate": "quality",
    "real-smoke": "real",
    "ticket-acceptance": "scenarios",
    "db-integration": "db",
    "gate_backend": "backend-unit",
    "gate_frontend": "frontend-unit",
    "ai-tests": "ai-unit",
}


def _workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def test_deploy_collects_test_only_evidence_for_current_attempt_and_commit():
    jobs = _workflow("deploy-split.yml")["jobs"]
    for job_id, suite in TECHNICAL_ARTIFACTS.items():
        job = jobs[job_id]
        checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
        ref = checkout["with"]["ref"]
        assert "needs.plan.outputs.git_sha" in ref, job_id
        if job_id != "db-integration":
            assert "needs.plan.outputs.environment == 'test'" in ref, job_id
            assert "needs.plan.outputs.git_ref" in ref, job_id
        if job_id == "ticket-acceptance":
            assert "inputs.action == 'acceptance'" in ref and "github.sha" in ref

        expected_name = f"deploy-technical-${{{{ github.run_attempt }}}}-{suite}"
        evidence = next(
            step for step in job["steps"]
            if step.get("uses", "").startswith("actions/upload-artifact@")
            and step["with"]["name"] == expected_name
        )
        upload_condition = evidence.get("if", "")
        assert "outputs.environment == 'test'" in f"{job.get('if', '')} {upload_condition}", job_id
        assert "always()" in upload_condition or "!cancelled()" in upload_condition, job_id
        publisher = next(
            step for step in job["steps"]
            if "deploy_technical_evidence publish" in step.get("run", "")
        )
        if " -P " in publisher["run"]:
            assert publisher["env"].get("PYTHONPATH") == "${{ github.workspace }}", job_id
        if job_id in {"gate_backend", "gate_frontend"}:
            assert publisher["continue-on-error"] is True, job_id
            assert evidence["continue-on-error"] is True, job_id

    db = jobs["db-integration"]
    assert "outputs.environment == 'test'" in db["if"]
    assert "outputs.action == 'deploy'" in db["if"]


def test_technical_evidence_does_not_add_deployment_or_dispatch_dependencies():
    jobs = _workflow("deploy-split.yml")["jobs"]

    assert set(jobs["deploy"]["needs"]) == {"plan", "gate_backend", "gate_frontend", "build"}
    assert set(jobs["queue-test-report-notification"]["needs"]) == {"plan", "deploy"}
    assert "outputs.environment == 'test'" in jobs["queue-test-report-notification"]["if"]


def test_standalone_gate_runs_technical_jobs_and_deployment_gate_runs_browser():
    jobs = _workflow("test-gate.yml")["jobs"]
    prepare = "prepare-deployment-report"
    guard = jobs["structure-guard"]
    assert guard["needs"] == prepare
    assert f"needs.{prepare}.result == 'skipped'" in guard["if"]
    assert f"needs.{prepare}.result == 'success'" not in guard["if"]
    for key in ("quality-gate", "real-smoke", "scenarios", "db-integration"):
        assert "structure-guard" in jobs[key]["needs"]
        assert "needs.structure-guard.result == 'success'" in jobs[key]["if"]

    browser = jobs["test-site-ui"]
    assert browser["needs"] == prepare
    assert f"needs.{prepare}.result == 'success'" in browser["if"]
    assert browser["with"]["direct_test_site"] is True
    assert browser["with"]["report_suite"] is True


def test_deployment_gate_fetches_evidence_from_original_deploy_run_and_attempt():
    gate = _workflow("test-gate.yml")
    report = gate["jobs"]["allure-report"]
    downloads = [
        step for step in report["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    ]
    deploy_download = next(
        step for step in downloads
        if step["with"].get("pattern") == "deploy-technical-${{ inputs.deployment_run_attempt }}-*"
    )
    assert deploy_download["with"]["run-id"] == "${{ inputs.deployment_run_id }}"
    assert "inputs.deployment_run_id" in deploy_download["if"]
    assert deploy_download["with"]["merge-multiple"] is False
    assert {"allure-results-*", "gate-junit-*"} <= {
        step["with"].get("pattern") for step in downloads
    }

    importer = next(
        step for step in report["steps"]
        if "deploy_technical_evidence import" in step.get("run", "")
    )
    assert importer["env"]["DEPLOYMENT_RUN_ID"] == "${{ inputs.deployment_run_id }}"
    assert importer["env"]["DEPLOYMENT_RUN_ATTEMPT"] == "${{ inputs.deployment_run_attempt }}"
    assert "inputs.deployment_sha" in gate["env"]["TEST_GATE_SHA"]

    verifier = next(step for step in report["steps"] if step.get("id") == "gate-verdict")
    assert report["steps"].index(deploy_download) < report["steps"].index(importer)
    assert report["steps"].index(importer) < report["steps"].index(verifier)
    assert f"steps.{importer['id']}.outputs.quality_job" in verifier["env"]["QUALITY_JOB_RESULT"]
    assert f"steps.{importer['id']}.outputs.real_job" in verifier["env"]["REAL_JOB_RESULT"]
