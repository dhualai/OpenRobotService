"""Step0 / 双树共用的工单字段与产品知识。"""

from __future__ import annotations

from typing import List

from ai.agents.AiDiagnosisPlatform.assigner.schemas import (
    COLLECTED_TO_TICKET,
    TicketContext,
    collected_value,
    dispatch_hint_text,
)

# 已映射到工单栏的不再重复；指名/项目不进工单段。
_SKIP_COLLECTED_KEYS = frozenset(COLLECTED_TO_TICKET) | {
    "requested_assignee",
    "project",
    "project_id",
    "ticket_type",
}
_COLLECTED_LABELS = {
    "occurrence_time": "故障时间",
    "frequency": "出现频率",
    "page_module": "页面模块",
}


def ticket_type_key(ticket: TicketContext) -> str:
    return (ticket.ticket_type or "other").strip().lower()


def ticket_fields_block(ticket: TicketContext) -> str:
    """各 Step 共用的【工单】段落。提单 Agent 基础字段只在这里拼。"""
    hypotheses = ""
    if ticket.diagnosis_hypotheses:
        hypotheses = "；".join(ticket.diagnosis_hypotheses[:5])
    ruled_out = ""
    if ticket.diagnosis_ruled_out:
        ruled_out = "；".join(ticket.diagnosis_ruled_out[:5])

    extra: List[str] = []
    summary = (ticket.diagnosis_problem_summary or "").strip()
    title = (ticket.title or "").strip()
    desc = ticket.problem_description or ""
    if summary and summary != title and summary not in desc:
        extra.append(f"诊断摘要：{summary[:200]}")
    if ticket.priority:
        extra.append(f"优先级：{ticket.priority}")
    if ticket.location:
        extra.append(f"现场位置：{ticket.location}")
    if ticket.special_notes:
        extra.append(f"特殊说明：{ticket.special_notes}")
    if ticket.scenario or ticket.expected_effect:
        extra.append(f"需求场景：{ticket.scenario or '无'}")
        extra.append(f"预期效果：{ticket.expected_effect or '无'}")
    if ticket.support_type:
        extra.append(f"支持类型：{ticket.support_type}")
    if ticket.preferred_response:
        extra.append(f"期望响应：{ticket.preferred_response}")
    if ticket.severity or ticket.version:
        extra.append(f"严重程度：{ticket.severity or '无'}")
        extra.append(f"版本：{ticket.version or '无'}")
    if ticket.steps_to_reproduce:
        extra.append(f"复现步骤：{ticket.steps_to_reproduce}")
    if ticket.expected_result or ticket.actual_result:
        extra.append(f"预期结果：{ticket.expected_result or '无'}")
        extra.append(f"实际结果：{ticket.actual_result or '无'}")
    if (ticket.fault_code or "").strip():
        extra.append(f"故障码：{ticket.fault_code}")
    if (ticket.robot_type or "").strip():
        extra.append(f"车型：{ticket.robot_type}")
    leftover = 0
    info = ticket.diagnosis_collected_info if isinstance(ticket.diagnosis_collected_info, dict) else {}
    for key, raw in info.items():
        name = str(key).strip()
        if leftover >= 8 or name in _SKIP_COLLECTED_KEYS:
            continue
        value = collected_value(raw)
        if not value:
            continue
        extra.append(f"{_COLLECTED_LABELS.get(name, name)}：{value[:120]}")
        leftover += 1
    if ruled_out:
        extra.append(f"Agent已排除：{ruled_out}")
    hint = dispatch_hint_text(getattr(ticket, "dispatch_hint", None))
    if hint:
        extra.append(hint)
    extra_text = ("\n".join(extra) + "\n") if extra else ""

    step_name = (getattr(ticket, "curr_step_name", None) or "").strip()
    step_line = f"当前阶段：{step_name}\n" if step_name else ""

    return (
        "【工单】\n"
        f"工单类型：{ticket_type_key(ticket)}\n"
        + step_line
        + f"标题：{ticket.title or ''}\n"
        f"描述：{ticket.problem_description or ''}\n"
        + extra_text
        + f"项目：{ticket.project_name or '无'}\n"
        + f"Agent假设：{hypotheses or '无'}\n"
    )


USP_DISPATCH_BRIEF = (
    "【调度USP】流程编排组织业务步骤，调度基础接收任务、组装订单，算法分配资源和规划路径，"
    "适配层转换厂家协议。区分规则设计、配置、执行、反馈与展示，优先能核实首个异常交接点的技能。"
)

USP_HANDOFF_RULE = (
    "【调度首查】故障先对照同一任务、车辆和时间，区分最后确认正常的动作与首次异常，"
    "缺少回执不等于未执行。优先能核对双方记录的人，常规规划现象可由共享排查人员接手。"
    "需求或咨询先确认业务规则、配置能力或明确要改的模块，不假设执行故障。"
    "派单理由写明具体要核实的记录或规则，不把可能路径说成现场事实。"
)

USP_PRODUCT_KNOWLEDGE = (
    "【USP 产品结构】流程编排可直建外设任务，调度基础也可直建或发送路径事件，外设平台解析、排队和执行。"
    "流程和调度基础都可发送回调，核实实际发起方。USP 自己的任务接口不是上游 DAS 系统。"
    "任务未生成核对入口受理与流程条件，已建任务未分车核对可用车辆和分配约束。"
    "持续规划先查规划结果、占用与释放，已出路径再区分订单组装、协议下发和车端执行。"
    "车已到位仍未完成，分开看动作回执、订单完结、流程推进和上游接收。"
    "监控显示异常先对照实际状态与页面数据。以上环节按题面选用，不预设都经过。"
    "地图编辑、算法预处理、应用后刷新分别核实。库位载具参数区分保存、读取、动作组装和协议转换。"
    "避让任务是算法生成的让路任务；避障要区分路段配置、实发字段和车端感知。"
    "有协议转换异常时先由适配层查下发日志和任务链；车端操控、定位、屏幕反馈可由车端直接核实。"
)


def engineer_brief_lines(eng, duty_max: int = 200) -> List[str]:
    """同名抉择共用的工程师卡片。"""
    from ai.agents.AiDiagnosisPlatform.assigner.ranking.tags import llm_person_label

    bits = [f"职级:L{eng.job_level}"]
    if eng.department:
        bits.append(f"部门:{eng.department}")
    if eng.company:
        bits.append(f"公司:{eng.company}")
    duty = (eng.duty_text or "").strip()
    lines = [
        f"- {llm_person_label(eng=eng)}",
        "  " + " ".join(bits),
        f"  职责:{duty[:duty_max] if duty else '无'}",
    ]
    return lines
