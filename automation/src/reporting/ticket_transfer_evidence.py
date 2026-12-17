"""Read version-bound evidence for the P0 ticket-transfer flow."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .business_scenarios import BusinessStep
    from .report_data import read_object
    from .ticket_return_evidence import TicketReturnEvidence, parse_ticket_flow_evidence
else:
    from business_scenarios import BusinessStep
    from report_data import read_object
    from ticket_return_evidence import TicketReturnEvidence, parse_ticket_flow_evidence


TICKET_TRANSFER_ID = "p0-ticket-transfer"
TICKET_TRANSFER_TITLE = "转派后由新处理人完成、提单人关闭"
TICKET_TRANSFER_STEPS = {
    "submit": BusinessStep("提单人", "提交测试工单", "创建同一张工单，派给原处理人"),
    "accept": BusinessStep("原处理人", "接单", "同一张工单进入处理中"),
    "permissions_before": BusinessStep(
        "原处理人与新处理人", "核对转派前操作权限", "原处理人可以处理，新处理人尚不可操作",
    ),
    "transfer": BusinessStep("原处理人", "确认重新指派", "同一张工单改派给新处理人"),
    "permissions_after": BusinessStep(
        "原处理人与新处理人", "刷新并核对转派后操作权限", "原处理人不再可操作，新处理人可以处理",
    ),
    "resolve": BusinessStep("新处理人", "完成处理", "同一张工单进入已解决"),
    "close": BusinessStep("提单人", "核对新处理结果并关闭", "同一张工单进入已关闭"),
    "readback": BusinessStep(
        "提单人", "刷新并回查工单", "工单号一致，仍为已关闭，处理人仍为新处理人",
    ),
}


TEMPORARY_ACTOR_RESULTS = {
    "disabled": "已停用并回查",
    "not_created": "未创建账号",
    "unconfirmed": "停用未确认",
}


@dataclass(frozen=True)
class TicketTransferEvidence(TicketReturnEvidence):
    temporary_actor: str = ""


def _load_transfer(payload: dict, *, commit: str, environment: str) -> TicketTransferEvidence | None:
    run = payload.get("run")
    if (
        not isinstance(run, dict) or run.get("deployment_commit") != commit
        or run.get("application_trees_match") is not True or run.get("deployment_drift") is not False
    ):
        return None
    flow = parse_ticket_flow_evidence(payload, TICKET_TRANSFER_STEPS, commit=commit, environment=environment)
    if flow is None:
        return None
    account = payload.get("account")
    actor_status = account.get("temporary_actor") if isinstance(account, dict) else None
    status = actor_status if isinstance(actor_status, str) and actor_status in TEMPORARY_ACTOR_RESULTS else ""
    return TicketTransferEvidence(
        flow.run_id, flow.run_url, flow.deployment_commit, flow.ticket_id,
        flow.steps, flow.cleanup, flow.status_before_cleanup, status,
    )


def load_ticket_transfer_evidence(
    path: Path, *, commit: str = "", environment: str = "service-account-test",
) -> TicketTransferEvidence | None:
    """Use only results whose deployment SHA matches the current report."""
    return _load_transfer(read_object(path), commit=commit, environment=environment)


def load_ticket_transfer_reference(path: Path) -> TicketTransferEvidence | None:
    """Load an independent run for the explicitly labelled historical section."""
    payload = read_object(path)
    run = payload.get("run")
    commit = run.get("deployment_commit") if isinstance(run, dict) else None
    if not isinstance(commit, str):
        return None
    return _load_transfer(payload, commit=commit, environment="service-account-test")
