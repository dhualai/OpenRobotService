"""Summarize the API results produced by one verified test deployment attempt."""

from collections import Counter
import json
from pathlib import Path
import re

from .deploy_technical_evidence import (
    ALLURE_PATHS, BUNDLES, EXECUTED, SUITE_LABELS, _identity, _read_outcomes,
)


_SUITES = ("quality-api", "quality-detail", "real", "contract", "scenarios")
_MOCK_PACKAGES = {"admin", "auth", "call", "tasks", "business_chain"}
_OTHER_RUNNERS = {"contract", "real", "ui"}
_SUITE_MODULES = {
    "real": "tests.real.test_real_backend_smoke",
    "contract": "tests.contract",
    "scenarios": "tests.real.test_ticket_scenarios",
}
_FULL_NAME = re.compile(r"tests(?:\.[A-Za-z_][A-Za-z0-9_]*)+#test_[A-Za-z0-9_]+")
_RESULT = {
    "passed": ("passed", ""),
    "failed": ("failed", "断言未通过"),
    "broken": ("failed", "执行中断"),
    "skipped": ("skipped", "用例被跳过"),
}
_STATUS_PRIORITY = {"passed": 0, "skipped": 1, "unverified": 2, "failed": 3}
_MISSING = ("unverified", "缺少本次执行证据")


def _full_name(value: object) -> str:
    if isinstance(value, str):
        name = value.removeprefix("automation.")
        if len(name) <= 240 and _FULL_NAME.fullmatch(name):
            return name
    return ""


def _inventory(path: Path | None) -> tuple[Counter[str], bool]:
    expected: Counter[str] = Counter()
    if path is None:
        return expected, False
    try:
        nodes = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return expected, True

    seen = set()
    incomplete = False
    for line in nodes:
        node = line.strip()
        if not node or node.startswith("#"):
            continue
        base, parameter_start, parameter = node.partition("[")
        module, *classes, function = base.split("::") if "::" in base else ("", "")
        qualifier = ".".join((module.removesuffix(".py").replace("/", "."), *classes))
        name = _full_name(f"{qualifier}#{function}")
        if (
            not name or not module.endswith(".py") or node in seen
            or (parameter_start and not parameter.endswith("]"))
        ):
            incomplete = True
            continue
        expected[name] += 1
        seen.add(node)
    return expected, incomplete or not expected


def _variant(result: dict) -> str:
    # Allure uses historyId to distinguish parameter sets. Parameter values, when
    # needed as a fallback, are used only in memory for comparison.
    parameters = result.get("parameters") or []
    if not parameters:
        return ""
    history = result.get("historyId")
    if isinstance(history, str) and re.fullmatch(r"[a-fA-F0-9]{32,64}", history):
        return history.lower()
    if not isinstance(parameters, list) or not all(
        isinstance(item, dict) and isinstance(item.get("name"), str)
        and isinstance(item.get("value"), str) for item in parameters
    ):
        raise ValueError("Invalid Allure parameters")
    return json.dumps(sorted((item["name"], item["value"]) for item in parameters))


def _belongs_to_suite(suite: str, name: str) -> bool:
    module = _SUITE_MODULES.get(suite)
    if module:
        return name.startswith((module + ".", module + "#"))
    return name.split(".", 2)[1] in _MOCK_PACKAGES


def _collect_suite(
    directory: Path, bundle: Path, suite: str, outcome: str,
    expected: Counter[str], inventory_bad: bool,
) -> dict:
    results: dict[tuple[str, str], tuple[str, str]] = {}
    incomplete = inventory_bad
    if (
        outcome in EXECUTED and directory.is_dir() and not directory.is_symlink()
        and directory.resolve().is_relative_to(bundle.resolve())
    ):
        for path in sorted(directory.glob("*-result.json")):
            try:
                if path.is_symlink():
                    raise ValueError("Unexpected Allure path")
                raw = json.loads(path.read_text(encoding="utf-8"))
                name = _full_name(raw.get("fullName")) if isinstance(raw, dict) else ""
                if not name:
                    raise ValueError("Invalid Allure result identity")
                status = raw.get("status")
                if suite == "quality-detail" and name.split(".", 2)[1] in _OTHER_RUNNERS:
                    # The broad pytest selector collects those cases and skips them in Mock.
                    incomplete |= status != "skipped"
                    continue
                if not _belongs_to_suite(suite, name) or (expected and not inventory_bad and name not in expected):
                    raise ValueError("Result does not belong to this suite")
                key = (name, _variant(raw))
                result = _RESULT.get(status) if isinstance(status, str) else None
                if result is None:
                    result = ("unverified", "无法确认用例结果")
            except (OSError, UnicodeError, ValueError):
                incomplete = True
                continue

            previous = results.get(key)
            if previous and previous[0] != result[0]:
                incomplete = True
            if previous is None or _STATUS_PRIORITY[result[0]] > _STATUS_PRIORITY[previous[0]]:
                results[key] = result

    incomplete |= not results
    observed = Counter(name for name, _ in results)
    by_name: dict[str, list[tuple[str, str]]] = {}
    for (name, _), result in sorted(results.items()):
        by_name.setdefault(name, []).append(result)
    for name, count in expected.items():
        missing = count - observed[name]
        if missing > 0:
            by_name.setdefault(name, []).extend([_MISSING] * missing)

    cases = []
    counts = {"passed": 0, "failed": 0, "skipped": 0, "unverified": 0}
    for name, variants in sorted(by_name.items()):
        for index, (status, reason) in enumerate(variants, 1):
            label = name if len(variants) == 1 else f"{name}（变体 {index}）"
            cases.append({"name": label, "status": status, "reason": reason})
            counts[status] += 1
    incomplete |= bool(counts["unverified"])
    if (outcome == "failure" and not counts["failed"]) or (outcome == "success" and counts["failed"]):
        incomplete = True
    return {"key": suite, "label": SUITE_LABELS[suite], "counts": counts, "incomplete": incomplete, "cases": cases}


def collect_api_evidence(
    output: Path, *, run_id: str, attempt: str, commit: str, flow_inventory: Path | None = None,
) -> dict:
    identity = _identity(run_id, attempt, commit)
    expected, inventory_bad = _inventory(flow_inventory)
    downloads = output / "deploy-technical-downloads"
    suites = {}
    for bundle, keys in BUNDLES.items():
        relevant = [key for key in keys if key in _SUITES]
        if not relevant:
            continue
        source = downloads / f"deploy-technical-{attempt}-{bundle}"
        outcomes = None
        if source.resolve().is_relative_to(output.resolve()):
            outcomes = _read_outcomes(source, bundle=bundle, identity=identity)
        for suite in relevant:
            directory = source / "allure-artifacts" / ALLURE_PATHS[suite][1]
            suites[suite] = _collect_suite(
                directory, source, suite, outcomes[suite] if outcomes is not None else "",
                expected if suite == "quality-api" else Counter(),
                inventory_bad and suite == "quality-api",
            )
    return {**identity, "suites": [suites[key] for key in _SUITES]}
