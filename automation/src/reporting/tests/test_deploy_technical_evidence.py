import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from automation.src.reporting import deploy_technical_evidence as evidence
from automation.src.reporting.gate_verdict import evaluate_gate


DEPLOYMENT = {"run_id": "642", "attempt": "2", "commit": "a" * 40}


def write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def write_allure(path: Path, status: str) -> Path:
    return write(path, json.dumps({"uuid": path.stem, "name": path.stem, "status": status}))


def stage_bundle(output: Path, bundle_name: str, suite_outcomes: dict[str, str], **override) -> Path:
    target = output / "deploy-technical-downloads" / f"deploy-technical-2-{bundle_name}"
    manifest = {"bundle": bundle_name, "outcomes": suite_outcomes, **DEPLOYMENT, **override}
    write(target / "manifest.json", json.dumps(manifest))
    return target


def test_publish_and_import_same_attempt_preserve_failed_junit_without_raw_details(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(
        evidence.subprocess, "check_output", lambda *_args, **_kw: DEPLOYMENT["commit"] + "\n",
    )
    write_allure(tmp_path / "allure-results/quality-infra/infra-result.json", "passed")
    write_allure(tmp_path / "allure-results/quality-api/api-result.json", "failed")
    write_allure(tmp_path / "allure-results/quality-detail/detail-result.json", "passed")
    write(tmp_path / "junit-quality-infra.xml", '<testsuite><testcase name="infra"/></testsuite>')
    write(
        tmp_path / "junit-quality-api.xml",
        '<testsuite><testcase name="private_parameter"><failure>private_message</failure>'
        '<system-out>private_stdout</system-out></testcase></testsuite>',
    )
    quality = evidence.publish(
        tmp_path, bundle="quality",
        outcomes={"quality-infra": "success", "quality-api": "failure"},
        **DEPLOYMENT,
    )
    assert not (quality / "allure-artifacts/allure-results-quality/quality-detail").exists()
    junit = quality / "gate-junit/junit-quality-api.xml"
    assert "private_" not in junit.read_text(encoding="utf-8")
    assert ET.parse(junit).getroot().find("testcase/failure") is not None
    received = tmp_path / "deploy-technical-downloads/deploy-technical-2-quality"
    received.parent.mkdir()
    quality.rename(received)

    real = stage_bundle(tmp_path, "real", {"real": "success", "contract": "success"})
    for suite in ("real", "contract"):
        write_allure(
            real / f"allure-artifacts/allure-results-real-smoke/{suite}/{suite}-result.json", "passed",
        )
        write(real / f"gate-junit/junit-{suite}.xml", '<testsuite><testcase name="one"/></testsuite>')

    jobs, summary = evidence.import_evidence(tmp_path, **DEPLOYMENT)
    assert jobs == {"quality_job": "failure", "real_job": "success"}
    assert "| 主流程接口 | 失败 | Allure、JUnit |" in summary
    assert "| 接口明细 | 未验证 | 无 |" in summary
    assert "部署运行 `642` / 第 `2` 次" in summary
    verdict, _, _ = evaluate_gate(
        tmp_path / "gate-junit", tmp_path / "allure-artifacts",
        {"quality-gate": jobs["quality_job"], "real-smoke": jobs["real_job"]},
    )
    assert verdict == "失败"


@pytest.mark.parametrize("override", [
    {"run_id": "641"},
    {"attempt": "1"},
    {"commit": "b" * 40},
    {"bundle": "real"},
    {"outcomes": {"quality-infra": "success", "quality-api": "success", "injected": "success"}},
])
def test_reject_mismatched_bundle_and_clear_stale_results(tmp_path, override):
    default = {"quality-infra": "success", "quality-api": "success", "quality-detail": ""}
    source = stage_bundle(tmp_path, "quality", default, **override)
    write(source / "gate-junit/junit-quality-api.xml", '<testsuite><testcase name="wrong"/></testsuite>')
    stale = write(tmp_path / "gate-junit/junit-quality-api.xml", "previous result")
    unrelated = write(tmp_path / "allure-artifacts/allure-results-ui/ui-result.json", "ui result")

    jobs, summary = evidence.import_evidence(tmp_path, **DEPLOYMENT)
    assert jobs == {"quality_job": "", "real_job": ""}
    assert "| 主流程接口 | 未验证 | 无 |" in summary
    assert not stale.exists()
    assert unrelated.read_text(encoding="utf-8") == "ui result"


def test_observer_metadata_and_allowlisted_partial_evidence(tmp_path):
    scenarios = stage_bundle(
        tmp_path, "scenarios", {"scenarios": "success", "service-account-rules": "skipped"},
    )
    write(
        scenarios / "allure-artifacts/allure-results-scenarios/sample-result.json",
        '{"status":"passed"}',
    )
    write(scenarios / "gate-junit/junit-scenarios.xml", "<testsuite/>")
    write(
        scenarios / "allure-artifacts/allure-results-service-account-rules/stale-result.json",
        '{"status":"passed"}',
    )
    write(scenarios / "gate-junit/junit-real.xml", "unexpected file")
    db = stage_bundle(tmp_path, "db", {"db": "success"})
    write(db / "allure-artifacts/allure-results-db/environment.properties", "private context")
    stage_bundle(tmp_path, "ai-unit", {"ai-unit": "failure"})
    stage_bundle(tmp_path, "backend-unit", {"backend-unit": "skipped"})

    jobs, summary = evidence.import_evidence(tmp_path, **DEPLOYMENT)
    assert jobs == {"quality_job": "", "real_job": ""}
    assert "| 固定工单场景 | 通过 | Allure、JUnit |" in summary
    assert "| 服务号后台规则 | 未验证（已跳过） | 无 |" in summary
    assert "| 知识库数据库检查 | 未验证（执行成功） | 无（证据不完整） |" in summary
    assert "| AI 单测 | 失败 | 已核对运行状态 |" in summary
    assert "| 后端单测 | 未验证（已跳过） | 无 |" in summary
    assert "| 前端单测 | 未验证 | 无 |" in summary
    assert (tmp_path / "gate-junit/junit-scenarios.xml").exists()
    assert not (tmp_path / "gate-junit/junit-real.xml").exists()
    assert not (tmp_path / "allure-artifacts/allure-results-service-account-rules").exists()
    assert not (tmp_path / "allure-artifacts/allure-results-db").exists()


def test_reject_wrong_producer_checkout_before_publishing(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence.subprocess, "check_output", lambda *_args, **_kw: "b" * 40)
    with pytest.raises(ValueError, match="检出提交与部署提交不一致"):
        evidence.publish(tmp_path, bundle="real", outcomes={"real": "success"}, **DEPLOYMENT)
    assert not (tmp_path / "deploy-technical-evidence").exists()


def test_partial_producer_result_remains_unverified(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence.subprocess, "check_output", lambda *_args, **_kw: DEPLOYMENT["commit"])
    output = evidence.publish(
        tmp_path, bundle="real", outcomes={"real": "success", "contract": "skipped"}, **DEPLOYMENT,
    )
    received = tmp_path / "deploy-technical-downloads/deploy-technical-2-real"
    received.parent.mkdir()
    output.rename(received)
    jobs, summary = evidence.import_evidence(tmp_path, **DEPLOYMENT)
    assert jobs == {"quality_job": "", "real_job": "success"}
    assert "| 真实后端冒烟 | 未验证（执行成功） | 无（证据不完整） |" in summary
    assert "| OpenAPI 契约 | 未验证（已跳过） | 无 |" in summary
