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
    "【调度USP】先按下面的链路理解这张单停在哪一站，再看技能/组织归属是否盖得住这一站。"
    "界面状态说的是停在哪一站，不是笼统的「调度问题」。\n"
    "一张单进地面调度后，大致这样走：任务流把单送进调度 → 任务分配挑车 → "
    "路径规划给出路线 → 路径下发到车。旁边还会碰到地图定位、充电休息跨楼层、门和电梯、页面、库位。\n"
    "- 单还没真正进调度，或上游回调、编排卡住：任务流。\n"
    "- 单已进调度，还没分到具体车上。界面常是长时间「调度中」：任务分配。\n"
    "- 已经分到车，路线还没生成或生成失败。界面常是「规划路径中」、没有新路径、路径无解、规划超时：路径规划。\n"
    "- 路线有了，车收不到，或车全部离线、心跳断：通信和车端适配，不是路径规划没算出来。\n"
    "- 车不在路网上、定位失败、地图不连通：地图与定位。规划失败时先分清是地图问题还是规划本身。\n"
    "- 该充电不充、该休息不休息、跨楼层不走：充电、休息、跨层策略。\n"
    "- 门、电梯、输送线、交通灯不动：设备。\n"
    "- 页面白屏、不刷新、地图不显示：前端。库位、库区、载具数据不对：库位。地图编辑器、导图：地图编辑。\n"
    "【任务相关·三档分流】正文常只说「任务发的不对 / 跟任务有关」，"
    "禁止因此一律选「任务分配」。先看界面任务状态（或卡在哪一问），再选停站：\n"
    "  1) 任务层 → 任务流 / 任务分配：该不该做、派谁；"
    "长时间「调度中」、池里发不出、派给不该接的车/车型。"
    "规则在库、可离线算，不是车端协议问题。\n"
    "  2) 算法/规划 → 路径规划：路还没算出来；"
    "界面「规划中」「规划路径中」、无新路径、路径无解/超时。"
    "不要把规划单派给任务分配负责人。\n"
    "  3) 适配层 → 通信和车端适配：指令已到车侧；"
    "界面「已下发」后动作做错、听不懂协议、收不到/理解错。"
    "已下发后车不动或动作错，优先适配层，不要先甩任务分配。\n"
    "调度中 ≠ 规划中 ≠ 已下发，三档不要混。\n"
    "中间还常夹库位、车辆配置等问题：按正文归「库位」等停站，"
    "不要默认塞进任务分配。\n"
    "报障按停住的那一站找能把这一站跑通的人。"
    "产品设计、需求、定级、发版是需求侧，不因为可以分流就当成能接这张故障。\n"
    "若前面已经写明这张单停在哪一站，后面沿用那一站，不要改成笼统的调度问题。"
)

# USP 产品结构与易混概念：来自对运行中 USP 的源码、配置和设计文档的梳理（2026-12）。
# 只写已核实的事实；给双树派单的打权、语义提名、多人裁决用。
USP_PRODUCT_KNOWLEDGE = (
    "【USP 产品结构】USP 是统一调度平台，由这些子平台组成：\n"
    "- 调度基础：任务与机器人状态、订单和指令下发、交通锁区、充电休息、MQTT(VDA5050) 收发。\n"
    "- 流程编排：流程模板、实例化、任务拆解、回调上游 WCS/MES。\n"
    "- 算法服务：任务分配、路径规划(MAPF)、动态地图与锁区、地图预处理、AI 地图。\n"
    "- 地图平台：地图编辑与导入，路网和边属性（含避障模式）。\n"
    "- 库位平台：库位、库区、载具、载具类型。\n"
    "- 设备平台（外设）：电梯、门、输送线、红绿灯、呼叫器。\n"
    "- 适配层：把订单翻译成各家车辆的协议，管理按车型的参数（叉齿高度和伸缩、雷达高度、堆垛）"
    "和库位偏移，并把地图上的避障模式翻译给车。已有的厂家适配有自研车、科钛、睿芯行、有光，"
    "不同厂家由不同的人负责。\n"
    "- 监控运维、数据分析、仿真：日志回放、鉴权审计、License、报表、任务模拟器。\n"
    "【容易混的概念】\n"
    "- 避障模式（关闭、直行、减弱、前进或后退转弯、自定义1~8、随时间最小或减弱、库区避障）"
    "是地图边上的属性，由适配层按厂家协议下发给车。车不避障、避障过敏、库区里该避不避、"
    "避障范围或宽度不对：先看适配层和地图配置，不是路径规划算法。\n"
    "- 车上传感器识别障碍物的问题（误检、漏检、雷达或激光数据异常）：属于车端软件的感知，不是调度系统。\n"
    "- 避让是多车交通层面的让路、等待、死锁、锁区冲突：属于算法服务，不是适配层。\n"
    "- 门、电梯、输送线不动：设备平台。选哪部梯、跨楼层路线怎么走：算法服务和流程编排。\n"
    "- 已下发后车不动或动作错：适配层。一直「调度中」：任务分配。一直「规划路径中」：路径规划。\n"
    "- 避让任务是算法生成的让路任务；避让任务去错地方、原地避让后没路径：算法服务的路径规划。\n"
    "- 现象在车上（货叉不下降、货叉复位、取放货、识别取货、急停、车停在半路、遇障）："
    "先由适配层查下发日志和任务链，确认是调度下发错还是车自己的问题；"
    "只有有明确机械、电气、传感器故障或车上定位算法问题的证据，才归车体硬件或车端软件。\n"
    "- 库位载具参数（每个库位和载具类型的识别、偏移、角度参数）：页面配置、JSON 编辑、生成归库位平台；"
    "这些参数怎么下发给车、识别参数默认值、地面库位适配归适配层。\n"
    "- USP 自己的对外接口（任务创建、修改优先级、强制完成、任务失败回调、任务模板接口）"
    "归调度系统的任务接入，不是上游 DAS 系统。\n"
    "- 上游任务的拆分、排队、优先级、批次分发（WMS→DAS→USP 这条链上 DAS 的事）不是 USP 本身；"
    "USP 只负责接到任务之后的调度。\n"
    "【同一功能不同厂家】适配层和车端问题先看车型和厂家（工单里的车型、项目名），"
    "选命中该厂家适配的人，不要把不同厂家混成一个人。"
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
        f"  责任模块:{eng.modules_display() or '无'}",
        f"  职责:{duty[:duty_max] if duty else '无'}",
    ]
    return lines
