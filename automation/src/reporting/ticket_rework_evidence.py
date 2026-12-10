"""Read current-deployment evidence for reopening and reclosing one ticket."""

from pathlib import Path

if __package__:
    from .business_scenarios import BusinessStep
    from .report_data import read_object
    from .ticket_return_evidence import parse_ticket_flow_evidence
else:
    from business_scenarios import BusinessStep
    from report_data import read_object
    from ticket_return_evidence import parse_ticket_flow_evidence


TICKET_REWORK_ID = "p0-ticket-rework"
TICKET_REWORK_TITLE = "验收打回后重新关闭"
TICKET_REWORK_STEPS = {
    "submit": BusinessStep("提单人", "提交测试工单", "创建工单并派给处理人"),
    "accept": BusinessStep("处理人", "打开同一张工单并接单", "工单进入处理中"),
    "resolve": BusinessStep("处理人与提单人", "完成首次处理并回查", "同一张工单已解决，提单人可见处理结果"),
    "reopen": BusinessStep("提单人", "标记未解决并打回最终解决阶段", "同一张工单恢复处理中，等待原处理人确认"),
    "resolve_again": BusinessStep("原处理人", "确认打回阶段并再次解决", "同一张工单再次进入已解决"),
    "close": BusinessStep("提单人", "核对第二次处理结果并关闭", "同一张工单进入已关闭"),
    "readback": BusinessStep("提单人", "刷新并回查工单", "工单号一致，仍为已关闭"),
}


def load_ticket_rework_evidence(path: Path, *, commit: str, environment: str = "service-account-test"):
    return parse_ticket_flow_evidence(
        read_object(path), TICKET_REWORK_STEPS, commit=commit, environment=environment,
    )
