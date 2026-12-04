"""R2 与审查共用的工单字段、类型尺子、产品归属、护栏。"""

from __future__ import annotations

from typing import List, Optional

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

_CURRENT_RULER = {
    "problem": "本单是报障(problem)，按【故障现象】归到职责里负责该故障的部门",
    "bug": "本单是缺陷(bug)，按【故障现象】归到职责里负责该故障的部门",
    "feature": "本单是需求(feature)，无故障现象，按【工单涉及的产品/项目】归到管理该产品的部门",
    "support": (
        "本单是咨询(support)，按【项目/产品】归到管理该产品的部门；"
        "描述不清或大量配置答疑时，跟项目产品走，禁止凭笼统字眼猜到其它部门"
    ),
    "other": (
        "本单类型是其它或未填：优先看【项目/产品】归属；"
        "描述不清时跟项目产品走，不要凭表面字眼乱换部门"
    ),
}


def ticket_type_key(ticket: TicketContext) -> str:
    return (ticket.ticket_type or "other").strip().lower()


def ticket_type_guidance(ticket: TicketContext) -> str:
    """写进 R2 / 审查：两把尺子必须说清楚。"""
    key = ticket_type_key(ticket)
    current = _CURRENT_RULER.get(key, _CURRENT_RULER["other"])
    return (
        "先看工单类型，再用对应尺子判部门（不要把所有工单都当故障）：\n"
        "  - 报障(problem)、缺陷(bug)：看【故障现象】，归到职责里负责该故障的部门\n"
        "  - 需求(feature)、咨询(support)：看【工单涉及的产品/项目】，归到管理该产品的部门\n"
        "  - 其它(other)或未填：优先项目/产品归属；描述不清时不要乱猜部门\n"
        "【咨询/配置/描述不清·跟项目产品】"
        "用户描述很笼统、或大量问配置/参数/怎么设时："
        "以工单【项目】所属产品定部门（如调度USP 现场 → 智能规划研究院），"
        "禁止仅因「配置/参数/车/地图/定位」等笼统字眼改判到车端软件、硬件或其它部门；"
        "证据不足时不要硬给 0.80+ 换部门，宁可跟项目产品归属，或输出空数组不做硬收紧。\n"
        f"  → {current}\n"
        "若【工单类型】与标题/描述明显不符（例如标成需求但正文是报障），以正文为准重选尺子。"
    )


def dept_product_map() -> str:
    """部门之间的产品层关系。不塞进某一条画像。"""
    return (
        "【产品归属】三个产品分属不同部门，和各部门【负责】【不负责】放在一起对照，不要先单独认层再判部门：\n"
        "  - 车端硬件（车体/电池/电机/轮子/货叉等能拧的、能换的）→ 机器人事业部\n"
        "  - 车端软件（车上跑的：定位/SLAM、雷达、控制器、车载通信）→ 智能移动研究院\n"
        "  - 调度USP（地面侧：任务下发/阻塞、路径规划、锁区、地图路网）→ 智能规划研究院\n"
        "  - 摇人吧服务号（小程序/后台/AI，不是车上软件）→ 智能规划研究院\n"
        "报障/缺陷：工单现象、产品归属、部门画像一起看，互相收束。\n"
        "  「车不动」可能对上硬件、车端软件或调度，用【负责】【不负责】和工单证据一起判断，不要只认一层。\n"
        "  不要因为发生在车上就判硬件，也不要因为提到「调度/定位」就越过画像边界。\n"
        "【多义现象·证据优先级】（「车不动 / 走不了 / 无路径」等，按硬证据收束，勿凭表面字眼）：\n"
        "  1) 调度/锁区侧硬证据优先 → 智能规划研究院：\n"
        "     NO_SOLUTION、路径无解、路径规划失败/超时、锁区、TRAFFIC_LOCK、blocked_edges、\n"
        "     路径拒收、DPP、不在当前所有地图层、拓扑边被封。\n"
        "  2) 车端软件硬证据 → 智能移动研究院：定位丢失、SLAM、雷达异常、控制器报错、车上通信断。\n"
        "  3) 硬件硬证据 → 机器人事业部：电机/电池/轮子/货叉等硬件故障码或可拧部件损坏。\n"
        "  只有笼统「车不动」且无上述证据时，再综合画像，交叉单仍只留一个主导。\n"
        "需求/咨询：产品/项目与部门画像一起对照，归管理该产品且职责对口的部门。\n"
        "咨询描述不清或配置答疑：跟【项目】产品归属，不要凭笼统字眼把调度现场咨询派到车端/硬件。\n"
        "交叉单只留一个主导：用户最痛、证据最硬的那一头给 0.80+，另一头 0.3~0.5。"
    )


def dept_common_guardrails() -> str:
    """假设不可信、表面字眼、部门名原样抄、reason 要证据。"""
    return (
        "Agent假设仅供参考，不是答案；与描述或【不负责】冲突时，以描述和画像为准。\n"
        "界面或描述里的状态「路径规划中」是调度 USP 的任务状态，部门是智能规划研究院。"
        "描述中的「AI排查方向」是推测，不能据此把部门改到车端软件或硬件。\n"
        "标题/描述里的表面字眼（定位、电池、调度等）不等于该部门；"
        "先核对【不负责】，排除「看似A实则B」。\n"
        "部门 name 必须从清单里「部门：」后的名称原样复制，禁止自造或简称。\n"
        "reason 必须同时写：工单里的哪句证据 + 所依据的【负责】或【不负责】要点。"
    )


def ticket_fields_block(ticket: TicketContext) -> str:
    """各 Step 共用的【工单】段落。提单 Agent 基础字段只在这里拼。

    倾向接单人 / 原不满意接单人是 Step2 打在人身上的标签，不写进工单段。
    """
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


def ticket_type_person_guidance(ticket: TicketContext) -> str:
    """Step3 画像召回：与 Step1 同一套工单类型尺子，落到「选人」而不是「选部门」。"""
    key = ticket_type_key(ticket)
    current = {
        "problem": "本单是报障(problem)，按【故障现象】对照谁的责任模块能解决",
        "bug": "本单是缺陷(bug)，按【故障现象】对照谁的责任模块能解决",
        "feature": "本单是需求(feature)，先按下方【仅需求单·产品/研发分流】判断阶段，再对照产品经理或对口研发",
        "support": (
            "本单是咨询(support)，先看下方【咨询/支持/类型不清·项目对接人优先】；"
            "有对接人则优先对接人，不必硬派对应功能工程师"
        ),
        "other": (
            "本单类型是其它(other)或未填、或看不清是哪类问题："
            "先看下方【咨询/支持/类型不清·项目对接人优先】；"
            "有对接人则优先对接人；无对接人时再对照现象/产品与责任模块"
        ),
    }.get(
        key,
        "本单类型未填或看不清：先看下方【咨询/支持/类型不清·项目对接人优先】；"
        "有对接人则优先对接人",
    )
    return (
        "先看工单类型，再用对应尺子选人（不要把所有工单都当故障）：\n"
        "  - 报障(problem)、缺陷(bug)：看【故障现象】，对照谁的责任模块能解决这类故障\n"
        "  - 需求(feature)：看【工单涉及的产品/项目】，并按【仅需求单·产品/研发分流】选人\n"
        "  - 咨询(support)：先按【咨询/支持/类型不清·项目对接人优先】；"
        "无对接人时再对照产品/功能负责人\n"
        "  - 其它(other)或未填、或类型模糊看不清："
        "先按【咨询/支持/类型不清·项目对接人优先】；"
        "无对接人时再对照现象/产品与责任模块\n"
        f"  → {current}\n"
        "若【工单类型】与标题/描述明显不符（例如标成需求但正文是报障），以正文为准重选尺子。"
    )


def support_contact_routing_guidance(ticket: Optional[TicketContext] = None) -> str:
    """咨询/支持、以及类型其它/未填/看不清时：有项目对接人则优先派对接人。

    报障/缺陷/研发实施需求应忽略本段。Step3 画像与 Step6 仲裁共用。
    ticket 形参预留与 feature_role_routing_guidance 对齐，本段暂不按阶段分支。
    """
    _ = ticket  # 与 feature 分流同签名；日后若按 support_type 细分再用
    return (
        "【咨询/支持/类型不清·项目对接人优先】（适用于："
        "咨询 support、正文实质是使用/配置/操作咨询或现场支持、"
        "大量问怎么配/参数/开关/项目侧设置怎么设、"
        "以及类型为其它 other / 未填 / 看不清到底是哪一类问题；"
        "报障/缺陷/研发实施类需求忽略本段）\n"
        "选人优先级（高→低，不可颠倒）：\n"
        "  0) 有 [倾向接单人] / 用户明确点名 → 必须派给倾向人；"
        "项目对接人也逾越不过去，禁止用对接人压过或替代倾向人。\n"
        "  1) 无倾向人、但候选人中有 [项目对接人] → 优先派对接人"
        "（熟悉项目与现场，适合先承接咨询、协调、配置答疑，或类型尚不清时先分流）；"
        "不必一定派给对应功能工程师；"
        "不要因为其责任模块未精确盖住某功能就压低分数或改派功能研发。\n"
        "  2) 配置类咨询尤其不要按部门/责任模块乱派："
        "用户问很多配置、参数、项目怎么设时，有倾向人就倾向人，有对接人就对接人；"
        "禁止因某模块名沾边就派到该部门研发。\n"
        "  3) 既无倾向人也无项目对接人 → 再按产品/功能负责人或责任模块对口选人。\n"
        "  4) 正文实质是报障/缺陷排查时，不要套用本段，仍按现象派对口研发。"
    )


# 需求单 task_steps 模板。前四步还在和产品对齐，后四步已经进入交付。
_FEATURE_STAGE_SIDE = {
    "需求澄清": "产品经理",
    "评审": "产品经理",
    "排期": "产品经理",
    "设计": "产品经理",
    "开发": "对口研发",
    "测试": "对口研发",
    "验收": "对口研发",
    "发布": "对口研发",
}


USP_STATIONS = (
    "任务流",
    "任务分配",
    "路径规划",
    "通信和车端适配",
    "地图与定位",
    "充电、休息、跨层策略",
    "设备",
    "前端",
    "库位",
    "地图编辑",
)


def normalize_usp_station(raw: str) -> str:
    """把模型写的停站收成链路里的一站。对不上就空，避免把整句解释当成站名。"""
    text = (raw or "").strip().strip("「」\"' ")
    if not text or len(text) > 32:
        return ""
    for name in sorted(USP_STATIONS, key=len, reverse=True):
        if name in text:
            return name
    return ""


USP_DISPATCH_BRIEF = (
    "【调度USP】先按下面的链路理解这张单停在哪一站，再看候选人的责任模块盖不盖得住这一站。"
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
# 只写已核实的事实；给双树派单的打权、语义提名、多人裁决用，不拼进旧流水线的 USP_DISPATCH_BRIEF。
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


def feature_role_routing_guidance(ticket: Optional[TicketContext] = None) -> str:
    """需求单专属：产品澄清 vs 已对齐可实施（prompt 判断，非关键词硬规则）。

    报障/缺陷/明显非需求时模型应忽略本段。Step3 画像与 Step6 仲裁共用。
    提单记下的当前阶段只辅助，正文与重派备注仍然优先。
    """
    text = (
        "【仅需求单·产品/研发分流】（仅当判定本单是需求时适用；"
        "报障/缺陷/运维故障忽略本段，仍按现象对口研发）\n"
        "先理解正文与重派备注，判断需求处于哪个阶段，再选人——靠语义理解，"
        "不要只靠「需求」「产品」「研发」等字面硬套：\n"
        "  1) 待产品澄清 / 看不清：要不要做、做成什么样、缺方案或验收、"
        "仍像在和产品讨论范围 → 优先派职责卡片上的产品经理/产品负责人"
        "（责任模块或职责含产品、产品设计、产品经理等），"
        "不要猜一个功能研发硬派。\n"
        "  2) 产品已对齐、可实施：已与产品讨论过或方案/验收清楚，"
        "落到具体模块实现 → 派对口研发/功能负责人，不要再甩回产品「重新讨论」。\n"
        "  3) 阶段仍模糊、名单里产品与研发都像能接 → 默认倾向产品经理做分流澄清。\n"
        "有 [倾向接单人] / 用户明确点名时，仍优先尊重用户选择（与公共铁律一致）。"
    )
    name = (getattr(ticket, "curr_step_name", None) or "").strip() if ticket else ""
    side = _FEATURE_STAGE_SIDE.get(name)
    if not side:
        return text
    return (
        text
        + f"\n提单人记下的当前阶段是「{name}」，辅助偏向{side}。"
        "需求澄清、评审、排期、设计辅助偏向产品经理；"
        "开发、测试、验收、发布辅助偏向对口研发。"
        "阶段与正文相反时，仍以正文的 1) 2) 为准，不要只按阶段名硬派。"
    )


def person_anti_hallucination() -> str:
    """看人画像时的反幻觉：可以推断谁能接，但不能编造其职责。"""
    return (
        "【反幻觉】可以推断「这类故障/需求谁能接」，"
        "但依据必须落在该人卡片上已写出的责任模块、负责内容、职责上；"
        "禁止编造、脑补、补全其未写明的负责内容；"
        "禁止把别人的模块或职责安到此人头上。"
        "Agent假设仅供参考；与标题/描述冲突时，以正文现象为准，不要按假设改派。"
    )


def _scope_lookup(product: str, fname: str, keywords_map: dict, anchors_map: dict):
    key = f"{product}-{fname}"
    kws = keywords_map.get(key) or keywords_map.get(fname) or []
    anc = anchors_map.get(key) or anchors_map.get(fname) or ""
    return kws, anc


def format_function_scope(fname: str, keywords=None, anchor: str = "") -> str:
    """功能名 + 树上仍保存的关键词 / 一句话说明。与功能名重复的不写。"""
    name = (fname or "").strip()
    seen = {name}
    extras = []
    for raw in keywords or []:
        kw = str(raw).strip()
        if kw and kw not in seen:
            seen.add(kw)
            extras.append(kw)
    anc = (anchor or "").strip()
    if anc and anc not in seen:
        extras.append(anc)
    if not extras:
        return name
    return f"{name}（{'；'.join(extras)}）"


def responsible_content_for(eng, keywords_map=None, anchors_map=None, max_chars: int = 400) -> str:
    """把责任树 keywords / anchor 接到该人负责的功能后面。

    不再作为独立召回支路；只丰富职责卡片上的「负责内容」。
    """
    if keywords_map is None or anchors_map is None:
        from ai.agents.AiDiagnosisPlatform.assigner.settings import current_scope_maps
        live_kws, live_anc = current_scope_maps()
        if keywords_map is None:
            keywords_map = live_kws
        if anchors_map is None:
            anchors_map = live_anc
    parts = []
    for product in (eng.responsibility_modules or {}):
        for fname in eng.function_names_for_product(product):
            kws, anc = _scope_lookup(product, fname, keywords_map or {}, anchors_map or {})
            piece = format_function_scope(fname, kws, anc)
            if piece == (fname or "").strip():
                continue
            parts.append(piece)
    text = "；".join(p for p in parts if p)
    if len(text) > max_chars:
        return text[: max_chars - 1].rstrip() + "…"
    return text


def engineer_brief_lines(
    eng,
    duty_max: int = 200,
    scope_max: int = 400,
    keywords_map=None,
    anchors_map=None,
) -> List[str]:
    """L1（及需要看人画像的 Step）共用的工程师卡片。"""
    from ai.agents.AiDiagnosisPlatform.assigner.ranking.tags import llm_person_label

    bits = [f"职级:L{eng.job_level}"]
    if eng.department:
        bits.append(f"部门:{eng.department}")
    if eng.company:
        bits.append(f"公司:{eng.company}")
    duty = (eng.duty_text or "").strip()
    scope = responsible_content_for(
        eng,
        keywords_map=keywords_map,
        anchors_map=anchors_map,
        max_chars=scope_max,
    )
    lines = [
        f"- {llm_person_label(eng=eng)}",
        "  " + " ".join(bits),
        f"  责任模块:{eng.modules_display() or '无'}",
    ]
    if scope:
        lines.append(f"  负责内容:{scope}")
    lines.append(f"  职责:{duty[:duty_max] if duty else '无'}")
    return lines
