import json
import os
import subprocess
import sys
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


def test_deploy_allure_collection_keeps_results_with_duplicate_suite_metadata(tmp_path):
    steps = _workflow("deploy-split.yml")["jobs"]["allure-report"]["steps"]
    download = next(step["with"] for step in steps if step.get("name") == "Download Allure results")
    assert download["merge-multiple"] == "${{ needs.plan.outputs.environment != 'test' }}"
    assert "'automation/output/allure-artifacts' || 'automation/output/allure-results'" in download["path"]
    collect = next(step for step in steps if step.get("name") == "Collect suite results for the Deploy report")
    assert collect["if"] == "${{ needs.plan.outputs.environment == 'test' }}"
    assert collect["env"]["DEPLOYMENT_SHA"] == "${{ needs.plan.outputs.git_sha }}"
    assert collect["env"]["DEPLOYMENT_REF"] == "${{ needs.plan.outputs.git_ref }}"
    assert 'GITHUB_SHA="$DEPLOYMENT_SHA" GITHUB_REF_NAME="$DEPLOYMENT_REF"' in collect["run"]

    output = tmp_path / "automation/output"
    artifacts = output / "allure-artifacts"
    suites = {
        "quality-api": artifacts / "allure-results-quality/quality-api",
        "quality-detail": artifacts / "allure-results-quality/quality-detail",
        "real": artifacts / "allure-results-real-smoke/real",
        "contract": artifacts / "allure-results-real-smoke/contract",
    }
    categories = [{"name": "Product defects", "matchedStatuses": ["failed"]}]
    for key, directory in suites.items():
        directory.mkdir(parents=True)
        (directory / "environment.properties").write_text(f"Suite={key}\n", encoding="utf-8")
        (directory / "executor.json").write_text(json.dumps({"name": key}), encoding="utf-8")
        (directory / "categories.json").write_text(json.dumps(categories), encoding="utf-8")
        result = {"uuid": key, "name": key, "status": "passed",
                  "attachments": [{"source": f"{key}-attachment.txt"}]}
        (directory / f"{key}-result.json").write_text(json.dumps(result), encoding="utf-8")
        (directory / f"{key}-attachment.txt").write_text(key, encoding="utf-8")

    # Run the same Python body as Deploy with the environment of its command.
    code = collect["run"].split("\n", 1)[1].removesuffix("PY\n")
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(WORKFLOWS.parents[1]),
            "GITHUB_SHA": "216768d4",
            "GITHUB_REF_NAME": "test",
            "GITHUB_RUN_ID": "48479491307",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "dhualai/OpenRobotService",
        },
        check=True,
    )

    merged = output / "allure-results"
    assert {path.name for path in merged.glob("*-result.json")} == {
        f"{key}-result.json" for key in suites
    }
    for key in suites:
        result = json.loads((merged / f"{key}-result.json").read_text(encoding="utf-8"))
        source = result["attachments"][0]["source"]
        assert (merged / source).read_text(encoding="utf-8") == key
    assert json.loads((merged / "categories.json").read_text(encoding="utf-8")) == categories
    properties = (merged / "environment.properties").read_text(encoding="utf-8")
    assert "Git.Branch=test\n" in properties and "Git.Commit=216768d4\n" in properties
    assert "Actions.Run=48479491307\n" in properties
    executor = json.loads((merged / "executor.json").read_text(encoding="utf-8"))
    assert executor["buildUrl"].endswith("/actions/runs/48479491307")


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
