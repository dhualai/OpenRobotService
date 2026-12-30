"""Load scoped evidence from the P0 ticket-return workflow."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

if __package__:
    from .business_scenarios import BUSINESS_VALUES, BusinessStep
    from .report_data import read_object
else:
    from business_scenarios import BUSINESS_VALUES, BusinessStep
    from report_data import read_object


TICKET_RETURN_FLOW = "工单退回闭环"
TICKET_RETURN_ID = "p0-ticket-return"
TICKET_RETURN_CASE_ID = "UI-TICKET-RETURN-001"
TICKET_RETURN_SCREENSHOT_DIR = TICKET_RETURN_ID
_RETURN_TO_REPORTER_STEPS = {
    "submit": BusinessStep("提单人", "提交测试工单", "系统创建待处理工单并返回工单号"),
    "accept": BusinessStep("普通处理人", "打开同一张工单并接单", "工单进入处理中"),
    "return": BusinessStep("普通处理人", "填写原因并确认退回", "系统接受退回请求"),
    "receive": BusinessStep("提单人", "回查退回状态、处理人与原因", "工单回到待处理，退回给提单人，原因可查"),
}
_RETURN_READBACK = {
    "readback": BusinessStep("提单人", "刷新并回查工单", "工单号一致，仍为已关闭"),
}
_LEGACY_RETURN_STEPS = {
    **_RETURN_TO_REPORTER_STEPS,
    "close": BusinessStep("提单人", "重新启动并关闭退回的工单", "同一张工单进入已关闭"),
    **_RETURN_READBACK,
}
TICKET_RETURN_STEPS = {
    **_RETURN_TO_REPORTER_STEPS,
    "restart": BusinessStep("提单人", "重新启动并指派给指定处理人", "同一张工单启动成功，处理人为本次指定的账号"),
    "restart_audit": BusinessStep(
        "提单人", "在完整动态中核对本次启动和指派记录",
        "本次启动和指派各有一条记录，均显示提单人为操作人，指派记录显示本次处理人",
    ),
    "close": BusinessStep("处理人与提单人", "处理人完成工单，提单人确认关闭", "同一张工单进入已关闭"),
    **_RETURN_READBACK,
}
STEP_OUTCOMES = ("passed", "failed", "broken")
UI_FAILURE_REASONS = {
    "date_options_missing": "日期控件未显示可选日期",
    "ticket_status_not_visible": "重新打开工单后未显示工单状态",
}
_RESTART_FAILURE_REASONS = {
    "restart_request": "重新启动或指派请求失败",
    "restart_status": "重新启动后工单状态不符合预期",
    "restart_assignee": "重新启动后处理人与指定账号不一致",
    "restart_event_missing": "完整动态缺少本次启动记录",
    "restart_actor_mismatch": "本次启动记录的操作人与实际账号不一致",
    "assignment_event_missing": "完整动态缺少本次指派记录",
    "assignment_actor_mismatch": "本次指派记录的操作人与实际账号不一致",
    "assignment_recipient_mismatch": "本次指派记录的接收人与指定处理人不一致",
}
_RESTART_ACTUAL_FIELDS = {
    "restart": {"assignee": "处理人"},
    "restart_audit": {
        "startup_operator": "启动操作人",
        "assignment_operator": "指派操作人",
        "assignee": "指派给",
    },
}
CLEANUP_RESULTS = {
    "closed": "已清理关闭",
    "removed": "已移除",
    "failed": "清理未确认",
    "not_created": "未创建工单",
    "not_needed": "流程已完成，无需额外关闭",
}
_COMMIT_PATTERN = re.compile(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})")


def ui_failure_code(message: str) -> str:
    """Keep known failure categories without publishing assertion text or payloads."""
    assertion = message.removeprefix("AssertionError: ").strip()
    if assertion == UI_FAILURE_REASONS["date_options_missing"]:
        return "date_options_missing"
    if assertion.startswith("Locator expected to be visible") and re.search(
        r"""get_by_test_id\(['"]task-status['"]\)""", assertion,
    ):
        return "ticket_status_not_visible"
    return ""


@dataclass(frozen=True)
class TicketReturnStepResult:
    outcome: str
    http_status: int | None
    reason: str = ""
    detail: str = ""
    screenshots: tuple[str, ...] = ()


@dataclass(frozen=True)
class TicketReturnEvidence:
    run_id: str
    run_url: str
    deployment_commit: str
    ticket_id: int | None
    steps: dict[str, TicketReturnStepResult]
    cleanup: str
    status_before_cleanup: str
    restart_audit_version: int = field(default=0, kw_only=True)
    screenshot_artifact_url: str = field(default="", kw_only=True)


def ticket_return_steps(evidence: TicketReturnEvidence | None):
    """Keep the meaning of the close step for stored evidence from earlier runs."""
    return _LEGACY_RETURN_STEPS if evidence and not evidence.restart_audit_version else TICKET_RETURN_STEPS


def load_ticket_return_evidence(
    path: Path, *, commit: str = "", environment: str = "service-account-test",
) -> TicketReturnEvidence | None:
    """Accept evidence tied to both the report revision and the test deployment."""
    payload = read_object(path)
    flow = payload.get("flow")
    version = flow.get("restart_audit_version") if isinstance(flow, dict) else None
    has_restart_audit = type(version) is int and version == 1
    definitions = TICKET_RETURN_STEPS if has_restart_audit else _LEGACY_RETURN_STEPS
    return parse_ticket_flow_evidence(
        payload, definitions, commit=commit, environment=environment, include_return_audit=has_restart_audit,
    )


def _operator_detail(key, result):
    values = []
    for field_name, label in _RESTART_ACTUAL_FIELDS.get(key, {}).items():
        name = result.get(field_name)
        if isinstance(name, str) and re.fullmatch(r"[\w .-]{1,48}", name.strip()):
            values.append(f"{label}「{name.strip()}」")
    return " · ".join(values)


def _screenshot_names(key, result, ticket_id):
    raw_paths = result.get("screenshots")
    if ticket_id is None or not isinstance(raw_paths, list):
        return ()
    file_name = rf"工单{ticket_id}-{re.escape(key.replace('_', '-'))}-[0-9]{{2}}\.png"
    return tuple(dict.fromkeys(
        path.rsplit("/", 1)[1] for path in raw_paths[:6]
        if isinstance(path, str) and re.fullmatch(rf"{TICKET_RETURN_SCREENSHOT_DIR}/{file_name}", path)
    ))


def ticket_return_screenshot_files(path: Path, evidence: TicketReturnEvidence | None):
    """Find only existing PNG files described by the accepted evidence."""
    if evidence is None:
        return {}
    root = path.parent / TICKET_RETURN_SCREENSHOT_DIR
    files = {}
    for step in evidence.steps.values():
        for name in step.screenshots:
            image = root / name
            if image.is_file() and not image.is_symlink():
                try:
                    with image.open("rb") as stream:
                        if stream.read(8) == b"\x89PNG\r\n\x1a\n":
                            files[name] = image
                except OSError:
                    continue
    return files


def parse_ticket_flow_evidence(
    payload: dict, step_keys, *, commit: str, environment: str, include_return_audit: bool = False,
) -> TicketReturnEvidence | None:
    run, flow = payload.get("run"), payload.get("flow")
    if not isinstance(run, dict) or not isinstance(flow, dict):
        return None
    revision = run.get("commit")
    deployment = run.get("deployment_commit")
    if not all(isinstance(sha, str) and _COMMIT_PATTERN.fullmatch(sha)
               for sha in (commit, revision, deployment)):
        return None
    if (commit not in (revision, deployment)
            or (revision != deployment and run.get("application_trees_match") is not True)
            or run.get("deployment_drift") is True
            or not environment or run.get("environment") != environment):
        return None
    run_id = run.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id):
        return None
    run_url = run.get("run_url", "")
    if not isinstance(run_url, str) or not re.fullmatch(
        rf"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/{run_id}", run_url,
    ):
        run_url = ""
    artifact_url = payload.get("screenshot_artifact_url")
    if not (include_return_audit and run_url and isinstance(artifact_url, str)
            and re.fullmatch(rf"{re.escape(run_url)}/artifacts/[1-9][0-9]*", artifact_url)):
        artifact_url = ""

    ticket_id = flow.get("ticket_id")
    if type(ticket_id) is not int or ticket_id <= 0:
        ticket_id = None
    raw_steps = flow.get("steps")
    steps = {}
    for key in step_keys:
        result = raw_steps.get(key) if isinstance(raw_steps, dict) else None
        if not isinstance(result, dict) or result.get("outcome") not in STEP_OUTCOMES:
            break
        outcome = result["outcome"]
        http_status = result.get("http_status")
        if type(http_status) is not int or not 100 <= http_status <= 599:
            http_status = None
        if outcome == "passed" and (ticket_id is None or (http_status is not None and http_status >= 400)):
            outcome = "broken"
        raw_reason = result.get("reason")
        reason = UI_FAILURE_REASONS.get(raw_reason, "") if outcome == "failed" and isinstance(raw_reason, str) else ""
        if (key == "return" and outcome == "failed" and http_status == 403
                and raw_reason == "suspend_permission"):
            reason = "仅管理员可直接暂停工单"
        detail = ""
        screenshots = ()
        if include_return_audit:
            if key in _RESTART_ACTUAL_FIELDS and outcome != "passed" and isinstance(raw_reason, str):
                reason = _RESTART_FAILURE_REASONS.get(raw_reason, reason)
            detail = _operator_detail(key, result)
            screenshots = _screenshot_names(key, result, ticket_id)
        steps[key] = TicketReturnStepResult(outcome, http_status, reason, detail, screenshots)
        if outcome != "passed":
            break
    cleanup = flow.get("cleanup")
    if not isinstance(cleanup, str) or cleanup not in CLEANUP_RESULTS:
        cleanup = ""
    status = flow.get("status_before_cleanup")
    status_before_cleanup = BUSINESS_VALUES.get(status, "") if isinstance(status, str) else ""
    return TicketReturnEvidence(
        run_id, run_url, deployment, ticket_id, steps, cleanup, status_before_cleanup,
        restart_audit_version=int(include_return_audit), screenshot_artifact_url=artifact_url,
    )
