import json

import pytest

from automation.src.reporting import api_acceptance_evidence
from automation.src.reporting.deploy_technical_evidence import ALLURE_PATHS, BUNDLES


DEPLOY = {"run_id": "101", "attempt": "2", "commit": "e" * 40}


def _bundle(root, name, *, outcomes=None, **changes):
    folder = root / "deploy-technical-downloads" / f"deploy-technical-2-{name}"
    folder.mkdir(parents=True)
    manifest = {
        **DEPLOY, "bundle": name, "outcomes": {
            key: (outcomes or {}).get(key, "success") for key in BUNDLES[name]
        }, **changes,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


def _result(folder, suite, stem, full_name, status="passed", **payload):
    directory = folder / "allure-artifacts" / ALLURE_PATHS[suite][1]
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stem}-result.json"
    path.write_text(json.dumps({"fullName": full_name, "status": status, **payload}), encoding="utf-8")
    return path


def _collect(root, **kwargs):
    report = api_acceptance_evidence.collect_api_evidence(root, **DEPLOY, **kwargs)
    assert {key: report[key] for key in DEPLOY} == DEPLOY
    assert [row["key"] for row in report["suites"]] == ["quality-api", "quality-detail", "real", "contract", "scenarios"]
    return {row["key"]: row for row in report["suites"]}


def test_exact_deploy_counts_by_runner_and_preserves_genuine_skips(tmp_path):
    quality = _bundle(tmp_path, "quality")
    real = _bundle(tmp_path, "real")
    scenarios = _bundle(tmp_path, "scenarios")
    _result(quality, "quality-api", "main", "automation.tests.auth.test_login.TestLogin#test_main")
    _result(quality, "quality-detail", "pass", "tests.call.test_call_code.TestQa#test_answer")
    _result(quality, "quality-detail", "skip", "tests.call.test_call_code.TestQa#test_rate_limit", "skipped")
    _result(real, "real", "r", "tests.real.test_real_backend_smoke#test_health")
    _result(real, "contract", "c", "tests.contract.test_openapi_contract#test_openapi_contract_smoke")
    _result(scenarios, "scenarios", "s", "tests.real.test_ticket_scenarios.TestPause#test_pause")
    for kind, name in enumerate((
        "tests.real.test_real_backend_smoke#test_health",
        "tests.real.test_ticket_scenarios.TestPause#test_pause",
        "tests.contract.test_openapi_contract#test_openapi_contract_smoke",
        "automation.tests.ui.test_real_safe_api_smoke#test_health_smoke",
    )):
        _result(quality, "quality-detail", f"placeholder-{kind}", name, "skipped")

    suites = _collect(tmp_path)
    assert all(row["counts"]["passed"] == 1 and not row["incomplete"] for row in suites.values())
    assert suites["quality-detail"]["counts"] == {"passed": 1, "failed": 0, "skipped": 1, "unverified": 0}
    assert {case["status"] for case in suites["quality-detail"]["cases"]} == {"passed", "skipped"}


@pytest.mark.parametrize("mismatch", [
    {"run_id": "100"}, {"attempt": "1"}, {"commit": "a" * 40}, {"bundle": "db"},
])
def test_wrong_manifest_rejects_all_results_and_marks_known_main_nodes_missing(tmp_path, mismatch):
    quality = _bundle(tmp_path, "quality", **mismatch)
    _result(quality, "quality-api", "old", "tests.auth.test_auth_code.TestLogin#test_login")
    flow = tmp_path / "flow-tests.txt"
    flow.write_text("automation/tests/auth/test_auth_code.py::TestLogin::test_login\n", encoding="utf-8")

    suites = _collect(tmp_path, flow_inventory=flow)
    assert all(row["incomplete"] for row in suites.values())
    assert suites["quality-api"]["counts"] == {"passed": 0, "failed": 0, "skipped": 0, "unverified": 1}
    assert suites["quality-api"]["cases"][0]["status"] == "unverified"
    assert suites["quality-detail"]["cases"] == []


def test_read_inventory_fills_known_missing_case_without_replacing_current_result(tmp_path):
    quality = _bundle(tmp_path, "quality")
    _result(quality, "quality-api", "current", "tests.auth.test_auth_code.TestLogin#test_login")
    flow = tmp_path / "flow-tests.txt"
    flow.write_text(
        "automation/tests/auth/test_auth_code.py::TestLogin::test_login\n"
        "automation/tests/auth/test_auth_code.py::TestLogin::test_unauthorized\n",
        encoding="utf-8",
    )
    suite = _collect(tmp_path, flow_inventory=flow)["quality-api"]
    assert suite["counts"] == {"passed": 1, "failed": 0, "skipped": 0, "unverified": 1}
    assert suite["incomplete"]


def test_deduplicates_results_preserves_parameter_variants_and_never_exports_raw_data(tmp_path):
    real = _bundle(tmp_path, "real", outcomes={"real": "failure"})
    name = "tests.real.test_real_backend_smoke#test_ticket"
    payload = {"parameters": [{"name": "auth", "value": "private_data"}], "historyId": "a" * 32}
    _result(real, "real", "first", name, **payload)
    _result(real, "real", "duplicate", name, **payload)
    _result(real, "real", "conflict", name, "broken", **payload, statusDetails={"message": "stack trace"})
    _result(real, "real", "variant", name, **{**payload, "historyId": "b" * 32})
    suite = _collect(tmp_path)["real"]
    assert suite["counts"] == {"passed": 1, "failed": 1, "skipped": 0, "unverified": 0}
    assert suite["incomplete"]
    assert len({case["name"] for case in suite["cases"]}) == 2
    display = json.dumps(suite)
    assert "private_data" not in display and "stack trace" not in display and "a" * 32 not in display


def test_bad_result_keeps_known_evidence_and_makes_suite_incomplete(tmp_path):
    quality = _bundle(tmp_path, "quality")
    _result(quality, "quality-detail", "pass", "tests.tasks.test_tasks_code.TestTask#test_create")
    _result(quality, "quality-detail", "status", "tests.tasks.test_tasks_code.TestTask#test_delete", "unknown")
    path = _result(quality, "quality-detail", "broken-json", "tests.tasks.test_tasks_code.TestTask#test_filter")
    path.write_text("not a JSON object", encoding="utf-8")
    suite = _collect(tmp_path)["quality-detail"]
    assert suite["counts"] == {"passed": 1, "failed": 0, "skipped": 0, "unverified": 1}
    assert suite["incomplete"]
    assert "not a JSON object" not in json.dumps(suite)


def test_skipped_suite_does_not_borrow_results_and_keeps_recorded_skips(tmp_path):
    real = _bundle(tmp_path, "real", outcomes={"contract": "skipped"})
    _result(real, "real", "skip", "tests.real.test_real_backend_smoke#test_health", "skipped")
    _result(real, "contract", "stale", "tests.contract.test_openapi_contract#test_contract")
    suites = _collect(tmp_path)
    assert suites["real"]["counts"]["skipped"] == 1 and not suites["real"]["incomplete"]
    assert suites["contract"]["cases"] == [] and suites["contract"]["incomplete"]
