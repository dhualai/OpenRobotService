"""Transfer technical test evidence between one Deploy attempt and its Test Gate."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
from shutil import copyfile
import subprocess
import xml.etree.ElementTree as ET

from .gate_junit import export_junit


BUNDLES = {
    "quality": ("quality-infra", "quality-api", "quality-detail"),
    "real": ("real", "contract"),
    "scenarios": ("scenarios", "service-account-rules"),
    "db": ("db",),
    "backend-unit": ("backend-unit",),
    "frontend-unit": ("frontend-unit",),
    "ai-unit": ("ai-unit",),
}

ALLURE_PATHS = {
    "quality-infra": ("allure-results/quality-infra", "allure-results-quality/quality-infra"),
    "quality-api": ("allure-results/quality-api", "allure-results-quality/quality-api"),
    "quality-detail": ("allure-results/quality-detail", "allure-results-quality/quality-detail"),
    "real": ("allure-results/real", "allure-results-real-smoke/real"),
    "contract": ("allure-results/contract", "allure-results-real-smoke/contract"),
    "scenarios": ("allure-results-scenarios", "allure-results-scenarios"),
    "service-account-rules": ("allure-results-service-account-rules", "allure-results-service-account-rules"),
    "db": ("allure-results-db", "allure-results-db"),
}

JUNIT_SUITES = {"quality-infra", "quality-api", "real", "contract", "scenarios"}
EXECUTED = {"success", "failure"}
OUTCOMES = {"", "success", "failure", "skipped", "cancelled"}
REQUIRED = {
    "quality": ("quality_job", ("quality-infra", "quality-api")),
    "real": ("real_job", ("real", "contract")),
}

SUITE_LABELS = {
    "quality-infra": "框架与基础设施",
    "quality-api": "主流程接口",
    "quality-detail": "接口明细",
    "real": "真实后端冒烟",
    "contract": "OpenAPI 契约",
    "scenarios": "固定工单场景",
    "service-account-rules": "服务号后台规则",
    "db": "知识库数据库检查",
    "backend-unit": "后端单测",
    "frontend-unit": "前端单测",
    "ai-unit": "AI 单测",
}


def _identity(run_id: str, attempt: str, commit: str) -> dict[str, str]:
    if (
        not re.fullmatch(r"[1-9][0-9]*", run_id)
        or not re.fullmatch(r"[1-9][0-9]*", attempt)
        or not re.fullmatch(r"[0-9a-f]{40}", commit)
    ):
        raise ValueError("技术测试证据要求有效的部署运行号、尝试次数和完整提交")
    return {"run_id": run_id, "attempt": attempt, "commit": commit}


def _allure_files(folder: Path) -> list[Path]:
    if not folder.is_dir() or folder.is_symlink():
        return []
    return [
        path for path in folder.iterdir()
        if path.is_file()
        and not path.is_symlink()
        and (
            path.name.endswith(("-result.json", "-container.json"))
            or "-attachment." in path.name
        )
    ]


def _copy_allure(source: Path, target: Path) -> bool:
    files = _allure_files(source)
    if not any(path.name.endswith("-result.json") for path in files):
        return False
    target.mkdir(parents=True, exist_ok=True)
    for path in files:
        copyfile(path, target / path.name)
    return True


def publish(
    output: Path, *, bundle: str, run_id: str, attempt: str, commit: str,
    outcomes: dict[str, str],
) -> Path:
    identity = _identity(run_id, attempt, commit)
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != commit:
        raise ValueError("技术测试证据的检出提交与部署提交不一致")

    suites = BUNDLES[bundle]
    explicit_outcomes = {suite: outcomes.get(suite, "") for suite in suites}
    if any(outcome not in OUTCOMES for outcome in explicit_outcomes.values()):
        raise ValueError("技术测试证据包含无效的执行状态")

    target = output / "deploy-technical-evidence"
    target.mkdir(parents=True, exist_ok=False)
    for suite, outcome in explicit_outcomes.items():
        if outcome not in EXECUTED:
            continue
        if suite in ALLURE_PATHS:
            source, destination = ALLURE_PATHS[suite]
            _copy_allure(output / source, target / "allure-artifacts" / destination)
        if suite in JUNIT_SUITES:
            filename = f"junit-{suite}.xml"
            try:
                export_junit(output / filename, target / "gate-junit" / filename)
            except (OSError, ET.ParseError, LookupError, ValueError):
                print(f"::warning::未能导出技术测试的 JUnit 证据：{suite}")

    manifest = {**identity, "bundle": bundle, "outcomes": explicit_outcomes}
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return target


def _read_outcomes(
    folder: Path, *, bundle: str, identity: dict[str, str],
) -> dict[str, str] | None:
    manifest = folder / "manifest.json"
    if folder.is_symlink() or manifest.is_symlink():
        return None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None

    expected = {**identity, "bundle": bundle}
    if not isinstance(data, dict) or set(data) != {*expected, "outcomes"} or any(
        data[key] != value for key, value in expected.items()
    ):
        return None

    outcomes = data["outcomes"]
    if not isinstance(outcomes, dict) or set(outcomes) != set(BUNDLES[bundle]) or any(
        not isinstance(value, str) or value not in OUTCOMES for value in outcomes.values()
    ):
        return None
    return outcomes


def import_evidence(
    output: Path, *, run_id: str, attempt: str, commit: str,
) -> tuple[dict[str, str], str]:
    identity = _identity(run_id, attempt, commit)
    job_outputs = {key: "" for key, _ in REQUIRED.values()}
    rows = []
    for bundle, suites in BUNDLES.items():
        source = output / "deploy-technical-downloads" / f"deploy-technical-{attempt}-{bundle}"
        outcomes = _read_outcomes(source, bundle=bundle, identity=identity)
        if outcomes is not None and bundle in REQUIRED:
            key, required_suites = REQUIRED[bundle]
            job_outputs[key] = (
                "failure" if any(outcomes[suite] == "failure" for suite in required_suites) else "success"
            )

        for suite in suites:
            outcome = outcomes[suite] if outcomes is not None else ""
            present = []
            expected = []
            if suite in ALLURE_PATHS:
                expected.append("Allure")
                target = Path("allure-artifacts") / ALLURE_PATHS[suite][1]
                for file in _allure_files(output / target):
                    file.unlink()
                original = source / target
                if (
                    outcome in EXECUTED
                    and original.resolve().is_relative_to(source.resolve())
                    and _copy_allure(original, output / target)
                ):
                    present.append("Allure")
            if suite in JUNIT_SUITES:
                expected.append("JUnit")
                evidence = Path("gate-junit") / f"junit-{suite}.xml"
                (output / evidence).unlink(missing_ok=True)
                staged = source / evidence
                if (
                    outcome in EXECUTED
                    and staged.resolve().is_relative_to(source.resolve())
                    and staged.is_file() and not staged.is_symlink()
                ):
                    (output / evidence).parent.mkdir(parents=True, exist_ok=True)
                    copyfile(staged, output / evidence)
                    present.append("JUnit")

            evidence_text = "、".join(present) if present else "无"
            if outcome in EXECUTED and not expected:
                evidence_text = "已核对运行状态"
            elif outcome in EXECUTED and present != expected:
                evidence_text += "（证据不完整）"
            rows.append((
                SUITE_LABELS[suite],
                {
                    "success": "通过" if present == expected else "未验证（执行成功）",
                    "failure": "失败",
                    "cancelled": "未验证（已取消）",
                    "skipped": "未验证（已跳过）",
                }.get(outcome, "未验证"),
                evidence_text,
            ))

    lines = [
        "### 构建时技术测试证据",
        "",
        f"部署运行 `{run_id}` / 第 `{attempt}` 次 · 提交 `{commit}`",
        "",
        "| 套件 | 执行状态 | 已接受证据 |",
        "| --- | --- | --- |",
        *(f"| {label} | {status} | {present} |" for label, status, present in rows),
        "",
    ]
    return job_outputs, "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    exporter = commands.add_parser("publish")
    exporter.add_argument("bundle", choices=BUNDLES)
    commands.add_parser("import")
    args = parser.parse_args()
    output = Path("automation/output")

    if args.command == "publish":
        publish(
            output, bundle=args.bundle, run_id=os.environ["GITHUB_RUN_ID"],
            attempt=os.environ["GITHUB_RUN_ATTEMPT"], commit=os.environ["DEPLOYMENT_SHA"],
            outcomes={
                suite: os.environ.get("OUTCOME_" + suite.upper().replace("-", "_"), "")
                for suite in BUNDLES[args.bundle]
            },
        )
        return

    job_outputs, summary = import_evidence(
        output, run_id=os.environ["DEPLOYMENT_RUN_ID"],
        attempt=os.environ["DEPLOYMENT_RUN_ATTEMPT"], commit=os.environ["TEST_GATE_SHA"],
    )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        for key, value in job_outputs.items():
            stream.write(f"{key}={value}\n")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        stream.write(summary)


if __name__ == "__main__":
    main()
