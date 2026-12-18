"""Load scoped evidence from the P0 ticket-return workflow."""

from __future__ import annotations

import re
from dataclasses import dataclass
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
TICKET_RETURN_STEPS = {
    "submit": BusinessStep("提单人", "提交测试工单", "系统创建待处理工单并返回工单号"),
    "accept": BusinessStep("普通处理人", "打开同一张工单并接单", "工单进入处理中"),
    "return": BusinessStep("普通处理人", "填写原因并确认退回", "系统接受退回请求"),
    "receive": BusinessStep("提单人", "回查退回状态、处理人与原因", "工单回到待处理，退回给提单人，原因可查"),
    "close": BusinessStep("提单人", "重新启动并关闭退回的工单", "同一张工单进入已关闭"),
    "readback": BusinessStep("提单人", "刷新并回查工单", "工单号一致，仍为已关闭"),
}
STEP_OUTCOMES = ("passed", "failed", "broken")
UI_FAILURE_REASONS = {
    "date_options_missing": "日期控件未显示可选日期",
    "ticket_status_not_visible": "重新打开工单后未显示工单状态",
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


@dataclass(frozen=True)
class TicketReturnEvidence:
    run_id: str
    run_url: str
    deployment_commit: str
    ticket_id: int | None
    steps: dict[str, TicketReturnStepResult]
    cleanup: str
    status_before_cleanup: str


def load_ticket_return_evidence(
    path: Path, *, commit: str = "", environment: str = "service-account-test",
) -> TicketReturnEvidence | None:
    """Accept evidence tied to both the report revision and the test deployment."""
    return parse_ticket_flow_evidence(
        read_object(path), TICKET_RETURN_STEPS, commit=commit, environment=environment,
    )


def parse_ticket_flow_evidence(
    payload: dict, step_keys, *, commit: str, environment: str,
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
        steps[key] = TicketReturnStepResult(outcome, http_status, reason)
        if outcome != "passed":
            break
    cleanup = flow.get("cleanup")
    if not isinstance(cleanup, str) or cleanup not in CLEANUP_RESULTS:
        cleanup = ""
    status = flow.get("status_before_cleanup")
    status_before_cleanup = BUSINESS_VALUES.get(status, "") if isinstance(status, str) else ""
    return TicketReturnEvidence(
        run_id, run_url, deployment, ticket_id, steps, cleanup, status_before_cleanup,
    )
