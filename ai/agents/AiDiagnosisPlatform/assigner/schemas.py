"""Assigner 数据模型（工单上下文、工程师画像、派单结果）

字段对应关系总览（供排查/联调使用）：
- TicketContext    ↔ 后端 tasks 表（backend/app/models/task.py::Task）
- EngineerProfile  ↔ 后端 users 表（backend/app/models/identity.py::UserDB）
- AssignmentResult ↔ 派单结果，落库时写回 tasks.assigned_to / metadata_info
"""

import os
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, model_validator

# 与 backend/app/modules/tasks/participant_defaults.py 共用项目配置，AI 可独立启动。
_INTERNAL_IDS = {v.strip() for v in os.getenv(
    "PROJECT_DEFAULT_PARTICIPANT_EXCLUDE_IDS", "Leo_test,000"
).split(",") if v.strip()}
_INTERNAL_NAMES = {v.strip() for v in os.getenv(
    "PROJECT_DEFAULT_PARTICIPANT_EXCLUDE_NAMES", "摇人吧服务号,摇人吧服务号提单,USP产品"
).split(",") if v.strip()}

# collected_info → TicketContext 已有栏。指名/项目不补：指定人走 Step0，项目另有字段。
COLLECTED_TO_TICKET = {
    "location": "location",
    "robot_type": "robot_type",
    "fault_code": "fault_code",
    "special_notes": "special_notes",
    "severity": "severity",
    "version": "version",
    "steps_to_reproduce": "steps_to_reproduce",
    "expected_result": "expected_result",
    "actual_result": "actual_result",
    "scenario": "scenario",
    "expected_effect": "expected_effect",
    "support_type": "support_type",
    "preferred_response": "preferred_response",
}
REQUEST_FIELDS = {
    "support_type": "支持类型", "scenario": "需求场景", "expected_effect": "预期效果",
    "expected_result": "预期结果", "actual_result": "实际结果", "steps_to_reproduce": "复现步骤",
}
_USELESS_COLLECTED = {"", "无", "未知", "none", "null", "n/a"}


def collected_value(v) -> Optional[str]:
    """收集字段有内容才用；「无」和占位句丢掉。"""
    if v is None:
        return None
    text = str(v).strip()
    if not text or text.lower() in _USELESS_COLLECTED:
        return None
    if text.startswith("无（") or text.startswith("无("):
        return None
    return text


class TicketContext(BaseModel):
    """提单 Agent 注入的工单上下文（已与提单 Agent 字段对齐）

    对应后端 tasks 表字段（见 models/task.py::Task）：
    - id / title / description / status / priority / created_by / assigned_to
    - project_name / customer / source / attachments / metadata_info(JSON)
    """

    model_config = ConfigDict(extra="ignore")

    # === 核心字段（通用）===
    id: Union[str, int] = Field(..., description="工单唯一标识 ↔ tasks.id")
    title: str = Field(..., description="标题 ↔ tasks.title")
    problem_description: str = Field(..., description="问题描述 ↔ tasks.description")
    status: str = Field(..., description="工单状态 ↔ tasks.status (new/in_progress/pending/resolved/closed)")
    priority: Optional[str] = Field(None, description="紧急/高/中/低 ↔ tasks.priority (urgent/high/medium/low)")
    ticket_type: Optional[str] = Field(None, description="缺陷/功能/问题/支持/其他 ↔ tasks.task_type (bug/feature/problem/support/other)")
    created_at: Optional[Union[str, int]] = Field(None, description="创建时间 ↔ tasks.created_at")

    # === 提单 Agent 专属字段 ===
    session_id: Optional[str] = Field(None, description="会话ID ↔ tasks.metadata_info.session_id")
    source: Optional[str] = Field(None, description="来源: ai_agent / 人工 / 系统 ↔ tasks.source (manual/zentao/...)")

    # === 人员/项目信息 ===
    project_name: Optional[str] = Field(None, description="项目名称 ↔ tasks.project_name")
    project_id: Optional[str] = Field(None, description="项目ID/代码 ↔ tasks.project_id(→project.code)")
    # 仅由派单主链根据项目主数据填充，不从题面或诊断摘要提取。
    project_verified: bool = Field(False, exclude=True)
    project_manager_id: Optional[str] = Field(None, exclude=True)

    @property
    def project_scope(self) -> str:
        code = (self.project_id or "").strip()
        name = (self.project_name or "").strip()
        if code == "000" or (not code and name == "USP产品"):
            return "USP产品"
        if code in _INTERNAL_IDS or name in _INTERNAL_NAMES:
            return "内部项目"
        return "现场项目" if self.project_verified else "归属未知"

    creator: Optional[str] = Field(None, description="发起人 ↔ tasks.created_by")
    assignee: Optional[str] = Field(None, description="当前接单人 ↔ tasks.assigned_to")
    contact: Optional[str] = Field(None, description="联系人 ↔ tasks.customer")

    # === 问题/故障专属（来源为 Agent 诊断，落库存 metadata_info）===
    location: Optional[str] = Field(None, description="现场位置 ↔ tasks.metadata_info.location")
    robot_type: Optional[str] = Field(None, description="机器人类型 ↔ tasks.metadata_info.robot_type")
    fault_code: Optional[str] = Field(None, description="故障码（Agent 诊断提取）↔ tasks.metadata_info.fault_code")
    special_notes: Optional[str] = Field(None, description="特殊说明 ↔ tasks.metadata_info.special_notes")

    # === Agent 诊断信息（可用于派单增强，落库存 metadata_info）===
    diagnosis_hypotheses: Optional[List[str]] = Field(None, description="Agent 推断的可能原因 ↔ metadata_info.diagnosis.hypotheses")
    diagnosis_ruled_out: Optional[List[str]] = Field(None, description="Agent 已排除的原因 ↔ metadata_info.diagnosis.ruled_out")
    diagnosis_collected_info: Optional[Dict[str, str]] = Field(None, description="Agent 收集的上下文 ↔ metadata_info.diagnosis.collected_info")
    public_ai_summary: Optional[str] = Field(None, exclude=True, repr=False)
    diagnosis_problem_summary: Optional[str] = Field(None, description="诊断一句话摘要 ↔ metadata_info.diagnosis.problem_summary")
    diagnosis_rounds: Optional[int] = Field(None, description="诊断轮数 ↔ metadata_info.diagnosis.rounds")

    # === Bug 专属 ===
    severity: Optional[str] = Field(None, description="严重程度: 阻塞/主要/次要/轻微 ↔ tasks.metadata_info.severity")
    version: Optional[str] = Field(None, description="软件版本 ↔ tasks.metadata_info.version")
    steps_to_reproduce: Optional[str] = Field(None, description="复现步骤 ↔ tasks.metadata_info.steps_to_reproduce")
    expected_result: Optional[str] = Field(None, description="预期结果 ↔ tasks.metadata_info.expected_result")
    actual_result: Optional[str] = Field(None, description="实际结果 ↔ tasks.metadata_info.actual_result")

    # === Feature 专属 ===
    scenario: Optional[str] = Field(None, description="需求场景 ↔ tasks.metadata_info.scenario")
    expected_effect: Optional[str] = Field(None, description="预期效果 ↔ tasks.metadata_info.expected_effect")
    curr_step_name: Optional[str] = Field(
        None,
        description="提单时记下的当前阶段 ↔ tasks.curr_step_name（需求单用于产品/研发分流辅助）",
    )

    # === Support 专属 ===
    support_type: Optional[str] = Field(None, description="支持类型 ↔ tasks.metadata_info.support_type")
    preferred_response: Optional[str] = Field(None, description="期望响应方式: 电话/现场/线上 ↔ tasks.metadata_info.preferred_response")

    # === 派单辅助字段 ===
    required_skills: Optional[List[str]] = Field(None, description="所需技能（Agent/系统推断）↔ tasks.metadata_info.required_skills")
    required_parts: Optional[List[str]] = Field(None, description="所需配件 ↔ tasks.metadata_info.required_parts")
    attachments: Optional[List[str]] = Field(None, description="附件路径列表 ↔ tasks.attachments")

    # === 派单提示（信息充分性信号）===
    # 提单 Agent 在生成工单时判断用户对话信息量：lacking=信息不足 / severe=严重不足
    # （用户不配合、几乎零信息）；信息充分时不写键。仅作事实信号注入派单各 LLM prompt，
    # 不携带路由指令、不干预决策类型（怎么用由派单 LLM 自行判断）。
    dispatch_hint: Optional[str] = Field(
        None,
        description="提单信息充分性信号: lacking=用户信息不足 / severe=严重不足 ↔ tasks.metadata_info.dispatch_hint",
    )

    # === 用户倾向处理人（重派表单 preferred_assignee） ===
    preferred_assignee: Optional[str] = Field(
        None,
        description="倾向处理人（users.id）↔ tasks.metadata_info.preferred_assignee",
    )
    # 重新派单备注/原因：用户重派时填写的意图说明（如"希望派给熟悉XXX的人/之前派错"等）。
    # 作为双树裁决的强信号参考（契合度判断），并有独立字段供决策层/日志使用。
    preferred_assignee_remark: Optional[str] = Field(
        None,
        description="重新派单备注/原因 ↔ tasks.metadata_info.preferred_assignee_remark",
    )
    # 重新派单时的「原处理人」（users.id）。重派单会清空 assigned_to，故在复位前
    # 把旧值存进 metadata_info.prev_assignee，供双树裁决识别"对谁不满意/换掉谁"。
    prev_assignee: Optional[str] = Field(
        None,
        description="重新派单前的原处理人 users.id ↔ tasks.metadata_info.prev_assignee",
    )

    # === 其他 ===
    updated_at: Optional[str] = Field(None, description="修改时间 ↔ tasks.updated_at")
    planned_finish_at: Optional[str] = Field(None, description="计划完成时间 ↔ tasks.deadline_at")

    @model_validator(mode="after")
    def _fill_empty_from_collected(self):
        """顶栏空着时，用诊断 collected_info 补上，不覆盖已有值。"""
        info = self.diagnosis_collected_info
        if not isinstance(info, dict):
            return self
        for src, attr in COLLECTED_TO_TICKET.items():
            current = getattr(self, attr, None)
            if (current or "").strip():
                continue
            filled = collected_value(info.get(src))
            if filled:
                setattr(self, attr, filled)
        return self


def missing_profile_fields(department: Optional[str], job_level: Optional[int]) -> List[str]:
    missing = []
    if not (department or "").strip():
        missing.append("department")
    if not job_level:
        missing.append("job_level")
    return missing


class EngineerProfile(BaseModel):
    """工程师画像（数据源自后端 users 表 + 公司/部门主数据表）

    对应后端字段：
    - id / name ↔ users.id / users.name
    - company / department ↔ 通过 company_id / department_id 关联主数据表取名称
    数据同步入口：assigner/sync/engineers_sync.py::load_engineers()
    """

    id: str = Field(..., description="工程师唯一标识 ↔ users.id（与 tasks.created_by/assigned_to 一致）")
    name: str = Field(..., description="工程师姓名 ↔ users.name")
    company: Optional[str] = Field(
        None, description="公司名称 ↔ users.company_id → companies.name"
    )
    department: Optional[str] = Field(
        None, description="部门/团队名称 ↔ users.department_id → departments.name"
    )
    responsibility_modules: Dict[str, Any] = Field(
        default_factory=dict,
        description="责任模块 ↔ users.responsibility_modules(JSON)（单责任树兼容字段）。"
                    "三层结构 {产品: {界面: [功能]}}，如 "
                    "{'调度USP': {'监控': ['路径规划']}}；"
                    "兼容旧两层 {产品: [模块]} 与旧扁平列表。",
    )
    job_level: int = Field(
        default=1,
        description="职级 ↔ users.job_level，数值越高越不优先接单（1=一线, 2=管理/审核, 3=仅兜底...）",
    )
    duty_text: Optional[str] = Field(
        None, description="职责画像文本 ↔ users.duty_text，供 LLM 匹配参考"
    )

    def missing_fields(self) -> List[str]:
        """与双树准入一致，旧单树模块和职责文本均非必填。"""
        return missing_profile_fields(self.department, self.job_level)

    def dispatch_profile(self) -> Dict[str, Any]:
        return {
            "dept": self.department,
            "job_level": self.job_level,
            "modules": self.all_modules(),
            "duty": self.duty_text,
            "missing": self.missing_fields(),
        }

    def function_names_for_product(self, product: str) -> List[str]:
        """返回某产品下该工程师负责的所有【功能名】扁平列表（跨界面合并去重）。

        三层结构 {产品: {界面: [功能]}} → 扁平为 [功能名]。
        """
        by_iface = (self.responsibility_modules or {}).get(product) or {}
        if isinstance(by_iface, list):  # 兼容旧两层/旧 list 数据
            return list(by_iface)
        seen = set()
        flat = []
        for iface, funcs in by_iface.items():
            fns = funcs if isinstance(funcs, list) else [funcs]
            for f in fns:
                if f and f not in seen:
                    seen.add(f)
                    flat.append(f)
        return flat

    def all_modules(self) -> List[str]:
        """返回所有产品下功能名的扁平去重列表（供召回/排序使用）。"""
        seen = set()
        flat = []
        for product in self.responsibility_modules.keys():
            for m in self.function_names_for_product(product):
                if m not in seen:
                    seen.add(m)
                    flat.append(m)
        return flat

    def modules_display(self) -> str:
        """格式化三层责任模块用于日志/LLM 提示词展示。

        例： "[调度USP]{监控:[路径规划,交通管制]}|{任务:[任务下发]}" "|" 分隔产品。
        """
        parts = []
        for p, by_iface in (self.responsibility_modules or {}).items():
            if isinstance(by_iface, list):  # 兼容旧两层/旧 list
                parts.append(f"[{p}]{','.join(str(x) for x in by_iface)}" if by_iface else f"[{p}]")
                continue
            iface_parts = []
            for iface, funcs in by_iface.items():
                fns = funcs if isinstance(funcs, list) else [funcs]
                if fns:
                    iface_parts.append(f"{iface}:[{','.join(str(x) for x in fns)}]")
                else:
                    iface_parts.append(f"{iface}")
            parts.append(f"[{p}]{'|'.join(iface_parts)}" if iface_parts else f"[{p}]")
        return "|".join(parts)


class AssignmentResult(BaseModel):
    """智能派单结果

    落库对应（见 pipeline/worker.py 写回逻辑）：
    - engineer_id → tasks.assigned_to（统一为 users.id，无需反查）
    - engineer_name → 工程师姓名（users.name）
    - confidence_score / reasoning / decision_type → 建议存入 tasks.metadata_info 供日志/前端展示
    """
    engineer_id: str = Field(..., description="推荐工程师标识（users.id）→ 直接写入 tasks.assigned_to")
    engineer_name: str = Field(..., description="推荐工程师姓名（对应 users.name）")
    confidence_score: float = Field(..., description="置信度分数（0~1），建议存 tasks.metadata_info.confidence_score")
    reasoning: str = Field(..., description="推荐理由，用于日志或前端展示 → tasks.metadata_info.reasoning")
    decision_type: str = Field(
        ...,
        description="决策类型: auto(直接拍板) / recommend(建议确认) / fallback(兜底派单) → tasks.metadata_info.decision_type"
    )

    # === 二次派单感知增强 追加字段（落 task_dispatch_log）===
    # 本次派单上下文
    preferred_id: Optional[str] = Field(None, description="意向处理人 users.id（重派有；首次派单可 None）")
    matched_pref: Optional[bool] = Field(None, description="是否派到意向处理人（无意向处理人时保持 None，勿用 False 表示「未派到」以区分『没有指定人』）")
    name_collision: bool = Field(False, description="是否按姓名命中多人（同名）")
    pinyin_match: bool = Field(False, description="是否经拼音/近似名匹配命中")

    # 本轮完整评估（M1 profile / M2 candidates 快照）
    profile: Optional[Dict[str, Any]] = Field(
        None, description="被派人画像 {dept, job_level, modules, duty, missing:[...]}（missing=缺失画像字段）"
    )
    candidates: Optional[List[Dict[str, Any]]] = Field(
        None, description="本轮候选 Top10 快照 [{rank, engineer_id, name, scores, profile, tags}]"
    )


# ── dispatch_hint 枚举 → 派单 prompt 注入话术（服务端写死，防 LLM 自由生成跑偏）──
_DISPATCH_HINT_TEXT = {
    "lacking": (
        "提单提示：用户提供的故障信息不足，描述可靠性有限，"
        "建议正常派单给接单人，由其接手后向用户补充了解情况。"
    ),
    "severe": (
        "提单提示：用户提供信息严重不足（对话中未配合提供关键细节），"
        "描述基本无法定位问题，建议派单给项目对接人，对接人需从零了解情况。"
    ),
}


def dispatch_hint_text(hint: Optional[str]) -> str:
    """dispatch_hint 枚举 → 注入派单各 LLM prompt 的一句话；未知/空返回空串（不注入）。"""
    return _DISPATCH_HINT_TEXT.get((hint or "").strip(), "")
