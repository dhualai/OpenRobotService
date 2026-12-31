"""
统一智能诊断 Agent（纯 Agent 架构）

所有消息统一走 Agent 路径。
Agent 自主决策：检索知识库 → 初步引导 → 追问 → 给出方案 → 转工单。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import httpx
from typing import Optional, Dict, List
from dataclasses import dataclass, field

from ai.config import get_ai_config
from ai.exceptions import AITimeoutError, LowConfidenceError, ServiceUnavailableError, RetrieveEmptyError
from ai.core import get_llm_client, get_intent_client, get_retrieval_service, get_memory_manager
from ai.core.logging import get_logger
from ai.core.project_matcher import get_project_matcher, ProjectMatch
from ai.core.vision_facts import parse_vision_output, extract_image_error_codes
from ai.agents.AiDiagnosisPlatform.proper_noun_guard import (
    PROPER_NOUN_PROMPT_RULE,
    ProperNounGuard,
    extract_protected_terms,
)
from ai.agents.AiDiagnosisPlatform.action_boundary import (
    TICKET_ACTION_BOUNDARY_RULE,
    TICKET_REF_READONLY_NOTE,
    guard_fake_ticket_action_claim,
    is_ticket_action_request,
)

logger = get_logger("AI")

# 用户名下项目列表缓存：{username: (拉取时间戳, [{"name","code"}, ...])}
# 仅服务提单工具循环的项目预填，TTL 5 分钟，见 AiDiagnosisPlatform._get_user_projects
_USER_PROJECTS_CACHE: Dict[str, tuple] = {}
_ALL_PROJECT_NAMES_CACHE: list = []  # [expires_at, names] 两元素（1012 修读写契约）
# USP产品 项目（ORS-1332）：该项目在 project 表存在但 user_project_roles 无
# 角色行（实测 0 条），名下项目查询拿不到；快速提单需要固定把它放进候选。
# 结构 [expires_at, {"name","code"} | None]。
_USP_PRODUCT_CACHE: list = []
# 最近提单项目缓存（项目选择题候选）：结构与 _USER_PROJECTS_CACHE 相同，
# 见 AiDiagnosisPlatform._get_recent_ticket_projects
_RECENT_TICKET_PROJECTS_CACHE: Dict[str, tuple] = {}
# 项目选择题候选上限（用户拍板：候选 5 个，首版按最近一次提单时间倒序）
_PROJECT_CANDIDATE_LIMIT = 5


def _get_helpdesk_db() -> str:
    """解析 HELPDESK_DB 环境变量；没设时从 DATABASE_URL 自动提取库名。

    生产环境显式设 HELPDESK_DB=helpdesk_724 不会被覆盖；本地开发忘了设但
    DATABASE_URL 有正确库名时自动对齐——避免 SQL 跑到不存在的 helpdesk_724。
    彻底没线索时 fallback 到 helpdesk_724（生产默认）。
    """
    env_db = os.getenv("HELPDESK_DB", "").strip()
    if env_db:
        return env_db
    url = os.getenv("DATABASE_URL", "")
    if "://" in url:
        # mysql+pymysql://root:pw@host:3306/dbname?charset=utf8mb4
        path = url.split("://", 1)[1].split("/", 1)[-1]  # dbname?charset=...
        db = path.split("?", 1)[0].strip()
        if db:
            return db
    return "helpdesk_724"


def _format_project_display(p: dict) -> str:
    """项目条目展示名：有编号带编号（与注入 prompt 的老快路径列表格式一致），
    没有就只显示名称。服务端话术 / 收集轮还原块两处共用，保证格式对齐——
    LLM 照抄和「整行剥离子串」匹配都依赖这个格式稳定。"""
    name = str(p.get("name") or "").strip()
    code = str(p.get("code") or "").strip()
    return f"{name}（编号: {code}）" if code else name


def _build_project_choice_ask(candidates: List[Dict[str, str]]) -> str:
    """项目选择题话术：服务端模板直出，不走 LLM——保证格式绝对稳定
    （LLM 生成会在数字后加标点/改措辞，下一轮编号还原就没了锚点）。
    0907 按钮版定稿：单段话术——把「点按钮/回序号」和「列表没有项目的
    兜底路径」一次提醒完，候选按钮由前端渲染在话术下方（题面无编号
    列表，0904 的列表是按钮被回滚期间的兼容措施）。手打序号的编号还原
    数据源是 state.project_candidates（_proj_pick_block 注入 + 服务端
    code 匹配），题面只是展示，两端解耦。注意保持单段（无空行）——
    前端按第一个空行切分插按钮，无空行时按钮自然落在话术下方。"""
    fallback = ("列表里没有你的项目？点下方「搜索全部项目」，到工单弹窗里"
                "搜索全部项目（确实没有项目，再勾选弹窗里的兜底双工单）。")
    if len(candidates) == 1:
        return (f"出单前确认一下关联项目——看到你最近提交过 "
                f"{_format_project_display(candidates[0])} 的工单，还是这个项目吗？"
                f"点击下方按钮确认，或回复【1】；{fallback}")
    return (f"出单前确认一下关联项目——这次要关联哪个项目？"
            f"点击下方按钮选择，或直接回复【序号】；{fallback}")


# ============================================================
# 快速提单（ORS-1332）——一句话提 bug/需求
# ============================================================
# 与普通提单的区别：用户首句已给出工单类型（bug/需求）和内容概述，其他信息
# 在确认弹窗里填。AI 只负责：①让用户选项目；②USP产品 再让用户选版本；
# ③生成草稿并弹窗。非 USP产品 走普通单流程（弹窗含协商阶段），但同样直接
# 弹窗、不在对话里逐项收集字段。
_USP_PRODUCT_NAME = "USP产品"
# 项目选择题的显式兜底项（1329）：聊天题里点「没有我的项目」等价于用户
# 直接输入这句话，由 AI 跳过项目追问、进入弹窗全量搜索；不预勾弹窗里的
# 兜底勾选项（是否真的没有项目由用户在弹窗里决定）。
_NO_PROJECT_NAMES = ("没有我的项目", "列表里没有我的项目")


def _is_none_project_text(value: str) -> bool:
    return str(value or "").strip() in _NO_PROJECT_NAMES

# 用户把 USP产品 当作本次提单对象时的明确归属表述（如「usp的bug」「USP的需求」
# 「提个USP」）。仅在正文里顺带提到 usp 字样（如「摇人吧页面里 USP 版本查询…」
# 「描述里提到了 usp」）不算 USP 单——否则摇人吧/服务号内容会被误判成 USP产品。
# 词边界避免 USPEX / AGV-USP / AGV_USP 等误命中。
_USP_PRODUCT_EXACT_RE = re.compile(r"usp\s*产品", re.IGNORECASE)
_USP_PROJECT_ATTR_RE = re.compile(
    r"(?<![A-Za-z0-9_-])usp\s*(?:的\s*)?(?:bug(?:s)?|缺陷|需求|feature|工单|单(?!独)|项目|产品)"
    r"|(?<![A-Za-z0-9_-])(?:提|报|建|开|记)\s*(?:个|一个|张|一)?\s*usp(?![A-Za-z0-9_-])"
    r"|(?<![A-Za-z0-9_-])在\s*usp\s*(?:上|里|中)?\s*(?:有个|有)?\s*(?:的)?\s*(?:bug(?:s)?|缺陷|需求|问题)",
    re.IGNORECASE,
)


def _has_usp_project_attribution(text: str) -> bool:
    """用户是否明确把本次提单归属到 USP产品（而非正文里顺带提到 usp 字样）。"""
    t = str(text or "")
    return bool(
        _USP_PRODUCT_EXACT_RE.search(t)
        or _USP_PROJECT_ATTR_RE.search(t)
    )
_QUICK_TICKET_TYPES = ("bug", "feature")
# 主链路可用工单类型（与 backend TaskType 对齐；fix/requirement/release 为 1211 新增）
_TICKET_TYPE_VALUES = ("problem", "bug", "feature", "support", "other")
_QUICK_SUMMARY_MAX = 120
_QUICK_TITLE_MAX = 50
# 补描述追问后用户表示没有更多信息（规划器也未提炼出 summary）时使用的占位概述：
# 不再重复同一句追问，继续选项目/版本进入弹窗，由用户在弹窗里补充细节。
_QUICK_SUMMARY_FALLBACK = "问题描述待补充"


def _normalize_quick_type(value: str) -> str:
    """规划器/接口传入的工单类型白名单归一；非法值返回空串。"""
    v = str(value or "").strip().lower()
    return v if v in _QUICK_TICKET_TYPES else ""


def _is_usp_product_project(project: Optional[Dict[str, str]]) -> bool:
    """USP产品 项目识别（用户拍板：项目名精确匹配，不做模糊匹配）。"""
    return str((project or {}).get("name") or "").strip() == _USP_PRODUCT_NAME


def _normalize_usp_version(value) -> Optional[Dict[str, str]]:
    """USP 版本入参归一：{id, semver}，两者都非空才有效；semver 允许 v 前缀。"""
    if not isinstance(value, dict):
        return None
    vid = str(value.get("id") or "").strip()
    semver = str(value.get("semver") or "").strip()
    if not vid or not semver:
        return None
    if len(vid) > 100 or len(semver) > 40:
        return None
    if not re.fullmatch(r"v?\d+(?:\.\d+){1,2}", semver):
        return None
    return {"id": vid, "semver": semver}


_VERSION_ANSWER_RE = re.compile(
    r"^\s*(?:版本|就用|用|选|按)?\s*[vV]?(\d+\.\d+(?:\.\d+)?)\s*(?:版本)?\s*(?:吧|呀|啊|哈)?\s*$",
    re.IGNORECASE,
)


def _parse_usp_version_text(text: str) -> Optional[Dict[str, str]]:
    """从用户原话里识别版本号（仅当整句就是版本回答时）。

    版本面板是主路径（带后台版本 id）；这里只服务用户在对话里直接打版本号
    的兜底——拿不到后台 id 时用 semver 占位，业务展示以 semver 为准。
    🔴 必须整句匹配：旧实现任意位置搜 `\\d+\\.\\d+`，关闭版本面板后用户问
    「2.11.2 这个版本有问题吗」会被当成选版本，直接劫持成快速提单草稿。
    """
    m = _VERSION_ANSWER_RE.match(text or "")
    if not m:
        return None
    semver = m.group(1)
    return {"id": semver, "semver": semver}


def _build_quick_project_ask(candidates: List[Dict[str, str]]) -> str:
    """快速提单的项目题话术：不复用普通项目题的「最近提交过某项目」措辞
    （快速提单候选固定包含 USP产品，未必是用户提单史）。"""
    return ("这张单要关联哪个项目？点击下方按钮选择，或直接回复序号。"
            "列表里没有？点下方「搜索全部项目」继续，到工单弹窗里搜索全部项目。")


def _build_quick_summary_ask(ticket_type: str) -> str:
    """快速提单：用户只说「我要提bug/提需求」时的补描述追问。"""
    if ticket_type in ("feature", "requirement"):
        return "好的，请描述一下这个需求：使用场景是什么，希望达到什么效果？"
    return ("好的，请描述一下这个 bug 的具体现象：什么设备或场景、做了什么操作，"
            "期望结果和实际结果分别是什么？")


def _build_quick_version_ask(ticket_type: str, project_name: str) -> str:
    """快速提单的 USP 版本题话术（版本选项由前端从后台版本接口拉取后渲染）。

    兼容旧前端：版本面板未上线时用户仍可直接回复版本号（后端分支接受纯版本号）。
    """
    kind = "bug" if ticket_type == "bug" else "需求"
    return (f"这是「{project_name}」的{kind}单，请选择对应的 USP 版本："
            "当前版本、未来计划版本、最近历史版本或版本待定；"
            "点「全部版本…」可查看完整列表。")


# 工具面板「引用历史工单」v1：最多 3 张；多张时每张摘要预算 900 字、合计 ≤3000 字。
_MAX_REFERENCE_TICKETS = 3
_SINGLE_REF_SUMMARY_CHARS = 1800
_MULTI_REF_SUMMARY_CHARS = 900
_MULTI_REF_TOTAL_CHARS = 3000
_MULTI_REF_DESC_CHARS = 280
_MULTI_REF_COMMENT_CHARS = 180


def _load_reference_tickets(s: dict) -> list:
    """从持久化 agent_state 恢复引用工单列表（兼容旧版单引用字段）。"""
    out = []
    raw = s.get("reference_tickets")
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                rid = int(item.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if rid <= 0:
                continue
            out.append({
                "id": rid,
                "title": str(item.get("title") or "").strip()[:120],
                "context": str(item.get("context") or ""),
            })
            if len(out) >= _MAX_REFERENCE_TICKETS:
                break
    if out:
        return out
    try:
        legacy_id = int(s.get("reference_ticket_id") or 0)
    except (TypeError, ValueError):
        legacy_id = 0
    if legacy_id <= 0:
        return []
    ctx = str(s.get("ticket_ref_context") or "")
    return [{
        "id": legacy_id,
        "title": str(s.get("reference_ticket_title") or "").strip()[:120],
        "context": ctx if ctx.startswith(f"#{legacy_id} ") else "",
    }]


def _ticket_ref_title_from_ctx(ctx: str, ref_id: int) -> str:
    """从摘要块首行 `#123 标题` 提取标题；失败/权限提示块返回空串。"""
    prefix = f"#{ref_id} "
    if not (ctx or "").startswith(prefix):
        return ""
    return ctx.split("\n", 1)[0][len(prefix):].strip()[:120]


def _reference_ticket_entries(state: AgentState) -> list:
    """当前显式引用工单列表（[{id,title,context}]）；兼容仅设置旧单字段的 state。"""
    entries = []
    raw = getattr(state, "reference_tickets", None)
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                rid = int(item.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if rid > 0:
                entries.append({
                    "id": rid,
                    "title": str(item.get("title") or "").strip()[:120],
                    "context": str(item.get("context") or ""),
                })
            if len(entries) >= _MAX_REFERENCE_TICKETS:
                break
    if entries:
        return entries
    try:
        legacy_id = int(getattr(state, "reference_ticket_id", None) or 0)
    except (TypeError, ValueError):
        legacy_id = 0
    if legacy_id <= 0:
        return []
    ctx = str(getattr(state, "ticket_ref_context", "") or "")
    title = str(getattr(state, "reference_ticket_title", "") or "").strip()[:120]
    return [{
        "id": legacy_id,
        "title": title or _ticket_ref_title_from_ctx(ctx, legacy_id),
        "context": ctx if ctx.startswith(f"#{legacy_id} ") else "",
    }]


def _clear_ticket_reference_state(state: AgentState) -> bool:
    """清空引用工单上下文与来源关系（返回是否有状态被清掉）。"""
    changed = bool(
        getattr(state, "ticket_ref_context", "")
        or getattr(state, "reference_tickets", None)
        or getattr(state, "reference_ticket_id", None)
        or getattr(state, "reference_ticket_title", "")
    )
    state.ticket_ref_context = ""
    state.reference_tickets = []
    state.reference_ticket_id = None
    state.reference_ticket_title = ""
    return changed


def _find_ticket_ref_block(state: AgentState, ref_no: str) -> str:
    """按工单号查找已注入的摘要块（多引用时逐条查 reference_tickets）。"""
    no = str(ref_no or "").strip()
    if not no:
        return ""
    for item in (getattr(state, "reference_tickets", None) or []):
        if isinstance(item, dict) and str(item.get("id") or "") == no:
            ctx = str(item.get("context") or "")
            if ctx:
                return ctx
    ctx = str(getattr(state, "ticket_ref_context", "") or "")
    if ctx.startswith(f"#{no} ") or ctx.startswith(f"#{no}（"):
        return ctx
    return ""


def _ticket_ref_context_has_ticket(state: AgentState, ref_no: str) -> bool:
    """当前引用上下文是否已包含该工单（成功摘要或未找到/无权限提示均可）。"""
    no = str(ref_no or "").strip()
    if not no:
        return False
    if _find_ticket_ref_block(state, no):
        return True
    ctx = str(getattr(state, "ticket_ref_context", "") or "")
    return bool(ctx.startswith(f"#{no}（"))


def _reference_source_fields(state: AgentState) -> dict:
    """引用历史工单生成新单时携带的来源关系字段（落到草稿/task metadata）。

    多引用时：source_ticket_id/title 保留首张（兼容旧字段/详情页），
    另写 source_ticket_ids/source_ticket_titles 完整列表。
    """
    entries = _reference_ticket_entries(state)
    entries = [e for e in entries if int(e.get("id") or 0) > 0][:_MAX_REFERENCE_TICKETS]
    if not entries:
        return {}
    ids = [int(e["id"]) for e in entries]
    titles = [str(e.get("title") or "").strip()[:120] for e in entries]
    out = {"source_ticket_id": ids[0], "source_ticket_ids": ids}
    if titles[0]:
        out["source_ticket_title"] = titles[0]
    if any(titles):
        out["source_ticket_titles"] = titles
    return out


def _mark_requested_assignee(description: str, name: str) -> str:
    """沿用派单器已有标记；在业务描述之外保留本次原始指名。"""
    prefix = f"[指定处理人：{name}]"
    if not name or prefix in description:
        return description
    return f"{prefix} {description}".rstrip()


def _build_quick_ticket_draft(session_id: str, state: AgentState,
                              project: Dict[str, str],
                              version: Optional[Dict[str, str]] = None,
                              attachments: Optional[list] = None,
                              version_pending: bool = False) -> dict:
    """快速提单草稿（确定性构造，不调 LLM）。

    弹窗是字段填写的主入口，草稿只负责把用户已经给出的信息（类型、概述、
    项目、版本）带进去；不生成/推测用户没说的字段。required_fields 由调用方
    置 None（快速模式不在对话里判缺）。
    """
    quick = state.quick_ticket or {}
    ticket_type = _normalize_quick_type(quick.get("ticket_type")) or "bug"
    summary = str(quick.get("summary") or state.problem_summary or "").strip()
    summary = summary[:_QUICK_SUMMARY_MAX]
    title = summary[:_QUICK_TITLE_MAX] or "快速工单"
    project_name = str((project or {}).get("name") or "").strip()
    project_code = str((project or {}).get("code") or "").strip()
    draft = {
        "ticket_id": f"AI-{session_id[-6:]}-{int(time.time()) % 100000}",
        "session_id": session_id,
        "type": ticket_type,
        "title": title,
        "description": _mark_requested_assignee(summary, quick.get("requested_assignee", "")),
        "priority": "中",
        "status": "pending",
        "contact": str((getattr(state, "user_profile", None) or {}).get("name") or ""),
        "project": project_name,
        "project_id": project_code,
        "diagnosis": {
            "problem_summary": summary,
            "hypotheses": [],
            "ruled_out": [],
            "collected_info": {},
            "rounds": 0,
        },
        "created_at": int(time.time()),
        "source": "ai_agent",
        "attachments": list(attachments or []),
        # 快速模式标记：confirm_submit 不按 required_fields 二次判缺；
        # 前端弹窗可据此使用简化表单。
        "quick_intake": True,
    }
    if quick.get("requested_assignee"):
        draft["requested_assignee"] = quick["requested_assignee"]
    if version:
        # 版本双写：usp_version 供业务读取；version 供既有 Bug 字段/检索使用
        draft["usp_version"] = dict(version)
        draft["metadata_info"] = {"usp_version": dict(version)}
        if ticket_type == "bug":
            draft["version"] = version.get("semver", "")
    elif version_pending:
        # 版本待定：先落单；后续在工单里确认版本后关联（metadata_info.usp_version）
        draft["usp_version_pending"] = True
        draft["metadata_info"] = {"usp_version_pending": True}
        if ticket_type == "bug":
            draft["version"] = "待定"
    # 引用历史工单：记录来源工单关系（task_adapter 落 metadata_info）
    draft.update(_reference_source_fields(state))
    return draft


def _extract_json_object(raw: str) -> dict:
    """从 LLM 响应中提取第一个完整 JSON 对象，忽略围栏外的说明文字。

    部分模型会在 JSON 后追加自然语言，即使提示要求“仅输出 JSON”。直接
    json.loads 整段响应会因 Extra data 失败，因此使用 JSONDecoder.raw_decode
    在对象结束处停止解析。
    """
    text = str(raw or "").strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    candidates = [fenced.group(1).strip()] if fenced else [text]
    if fenced:
        candidates.append(text[fenced.start():])
    decoder = json.JSONDecoder()
    for candidate in candidates:
        start = candidate.find("{")
        while start >= 0:
            try:
                value, _ = decoder.raw_decode(candidate[start:])
                if isinstance(value, dict):
                    return value
            except json.JSONDecodeError:
                start = candidate.find("{", start + 1)
                continue
            break
    raise json.JSONDecodeError("未找到完整 JSON 对象", text, 0)


# ============================================================
# 数据结构
# ============================================================

@dataclass
class DiagnosisRequest:
    session_id: str
    query: str
    rewritten_query: Optional[str] = None
    skip_retrieval: bool = False  # 测试用：跳过 KB 检索
    created_by: str = ""  # 提单人用户名，由 API 层从 Bearer token 解析后传入
    # 用户语言偏好（BCP-47 主码，如 en/zh，ORS-1250）：非中文时主 LLM 按该语言直出回答。
    # 由 API 层从请求体读取；空/zh → 中文（旧行为），旧前端不传 → 完全向后兼容。
    language: str = ""
    # 用户本轮是否打开了「联网搜索」开关（1204）：True 时在知识库检索之外补一次
    # 外部搜索（provider 见 ai/core/web_search.py）；是否真的启用还受
    # AI_WEB_SEARCH_ENABLED 灰度开关控制。旧前端不传 → False，行为不变。
    web_search: bool = False
    # 前端 Skill 选择器显式指定的能力 ID（ORS-1323）：非空时优先于关键词匹配；
    # 旧前端不传 → 空，继续走自然语言触发，行为不变。
    skill_id: str = ""
    # 用户显式指定的源附件路径（可选）：必须在服务端已保存的会话 attachments 中，
    # 防止前端伪造任意 MinIO 路径；为空时沿用既有候选规则。
    attachment_object_path: str = ""
    # 用户显式引用的历史工单号（工具面板「引用历史工单」）：>0 引用并注入
    # ticket_ref_context；0 = 明确清除引用（用户移除了引用 chip）；None = 保持
    # 会话已有引用状态（兼容旧前端/不传该字段的调用方）。
    reference_ticket_id: Optional[int] = None
    # 多工单引用（工具面板「引用历史工单」v1：最多 3 张）：
    #   - None：未携带（旧前端/其他调用方）→ 兼容走 reference_ticket_id 语义；
    #   - []：明确清除引用；
    #   - [id1, id2, ...]：引用这些工单（替换当前引用集合，超过 3 张截前 3）。
    reference_ticket_ids: Optional[List[int]] = None


# 语言码 → prompt 中的语言名（未知码直接用码值，LLM 也能理解 BCP-47 码）
_LANGUAGE_DISPLAY = {
    "en": "English", "ja": "日语", "ko": "韩语", "de": "德语", "fr": "法语",
    "es": "西班牙语", "ru": "俄语", "pt": "葡萄牙语", "it": "意大利语",
    "th": "泰语", "vi": "越南语", "ar": "阿拉伯语",
}


def _query_is_chinese(text: str) -> bool:
    """本轮用户消息是否以中文为主（至少 2 个汉字）。"""
    return len(re.findall(r"[一-鿿]", text or "")) >= 2


def _language_directive(language: str, query: str = "") -> str:
    """非中文语言直出指令（ORS-1250）：返回追加到主问答 system_prompt 的规则文本。

    - 空 / zh* → 返回空串（不注入，中文默认行为不变，旧前端不传该字段也走这里）；
    - 其他码 → 注入「全程用该语言回答」+ 界面名称/参数值/错误码保留中文原文并括注译文
      （用户实际面对的是中文界面，纯译名会找不到入口）。
    - **用户本轮用中文提问时覆盖浏览器语言**：手机/浏览器语言是 en/es/ja 但用户
      明明打的是中文，必须用中文回答（1210 生产实锤：多个中文问题被按浏览器语言
      答成英语/西班牙语/日语）。
    """
    lang = (language or "").strip().lower()
    if not lang or lang.startswith("zh"):
        return ""
    if _query_is_chinese(query):
        return (
            "\n- 🔴 语言要求：本轮用户用中文提问，请全程用中文回答"
            "（不要因为浏览器/界面语言不是中文而切换语言）。\n"
        )
    name = _LANGUAGE_DISPLAY.get(lang, lang)
    return (
        f"\n- 🔴 语言要求：全程用{name}回答（用户使用非中文界面）。"
        "知识库资料为中文时，把内容翻译成该语言作答；资料中的界面名称、菜单/按钮名、"
        "参数值、错误码必须保留中文原文并在其后括注该语言译文"
        "（如「系统设置 (System Settings)」），否则用户在中文界面上找不到对应入口\n"
    )


@dataclass
class AgentState:
    """Agent 对问题的持续理解——每轮诊断更新"""
    session_id: str
    problem_summary: str = ""
    ruled_out: List[str] = field(default_factory=list)
    hypotheses: List[str] = field(default_factory=list)
    collected_info: Dict[str, str] = field(default_factory=dict)
    diagnosis_rounds: int = 0
    phase: str = "idle"           # idle | diagnosing | escalated | resolved
    original_query: str = ""
    last_submitted_ticket: dict = field(default_factory=dict)  # 上一个已提交工单的摘要
    ticket_seq: int = 0  # 工单序号，同一会话多次转单时自增，确保 external_id 唯一
    ticket_ready: bool = False  # LLM 判断：当前信息是否足够生成有效工单
    ticket_type: str = ""  # LLM 对话中维护的工单类型：problem|bug|feature|support|other（空=未判定，按 problem 清单校验）
    ticket_collecting: list = field(default_factory=list)  # 非空=工单填写模式，LLM 应聚焦收集这些缺失字段；空=正常诊断模式
    required_fields: dict = None  # LLM 声明的动态字段清单 {field_key: chinese_label}，None=从未决定过、{}空dict=已决定无需补字段（仅 decide 复核可产生，主 LLM 空不采纳）。供 prompt 提示 LLM 收集
    context_start: int = 0  # 当前问题的对话起始 turn 索引（提单后更新，backfill 只看切片，防旧对话重新武装就绪判定）
    collect_rounds: int = 0  # 工单填写模式下已收集的轮数，超过 _MAX_COLLECT_ROUNDS 强制提单（防鬼打墙）
    ticket_fast_lane: bool = False  # 本轮意图分类已判提单（ticket）：主 LLM 走精简 prompt（无知识库），不持久化
    tool_loop_active: bool = False  # 工具循环收集中：后续轮直接进工具循环，跳过意图分类（短句回答会被误判 diagnosis 掉回旧流程）
    # 老快路径项目预填（单向管道）：LLM 从名下项目列表照抄 + 服务端严格校验后的
    # {name, code}。不进 collected_info/required_fields/判缺（防鬼打墙铁律），
    # 只随 _build_ticket(prefill_project=) 进草稿，弹窗仍可改；提交后清空。
    pending_prefill_project: Optional[Dict[str, str]] = None
    # 上一张工单提交成功时对话最后一轮内容的前 40 字（内容锚点，防 turn buffer
    # 截断导致索引漂移）。_format_conversation 在锚点轮后插分隔线，LLM 据此区分
    # 「已提交工单的旧对话」和「新对话」——项目预填只认新对话里用户提到的项目，
    # 防上一单提过的项目名泄漏进下一单的预填。
    ticket_boundary_prefix: str = ""
    # 上一次提单成功的时刻（unix 秒）。聊天记录附件按它切分：本次提单只带
    # 上次提单之后的对话（created_at 严格大于锚点，提单收尾话术归上一单）。
    # 0 = 从未提单/老会话无锚点 → 附件保持全量历史（回退旧行为）。
    last_ticket_submitted_at: int = 0
    # 提交/取消后用户是否又发过新消息（0901 闸门判据重构）。提交与取消收尾时
    # 置 False，之后每条新用户消息置 True——_can_submit 只拦「提交后用户一句话
    # 没说」的机器性重复触发；说过话即视为新对话，提单放行（判断真伪交 LLM）。
    user_spoke_after_submit: bool = False
    # 同字段连续未收集轮数（防鬼打墙保险丝）：收集轮结束仍缺的字段 +1，收到值
    # 或跳过则清零；连续 _MAX_FIELD_ASK_ROUNDS 轮收不到 → 服务端强制记「无」
    # 移出清单（0825 生产：用户三答「#595工单里有」仍被追问账户名 4 次）
    field_ask_rounds: Dict[str, int] = field(default_factory=dict)
    # 用户指代历史工单（「#N 工单里有」）时服务端查到的工单摘要，注入下一轮
    # 收集 prompt，由 LLM 自行提取字段值；空 = 本会话没有已解析的工单引用
    ticket_ref_context: str = ""
    # 用户通过工具面板显式引用的历史工单（来源工单关系）：仅当工单成功查到并
    # 通过权限校验时写入，随新草稿落到 metadata_info.source_ticket_id/title。
    # 与 ticket_ref_context 区分：后者也可能来自 @#N 或自然语言指代。
    # v1 多引用（最多 3 张）：reference_tickets = [{id, title, context}, ...]，
    # reference_ticket_id/title 保留首张（兼容旧字段/旧前端/详情页）。
    reference_tickets: list = field(default_factory=list)
    reference_ticket_id: Optional[int] = None
    reference_ticket_title: str = ""
    # 项目选择题环（0827 新功能）：提单拦截需反问字段时，先单独问一轮「选项目」，
    # 不与待补充字段混在一轮。project_asked=本单已问过标志（随单生命周期，只问
    # 一次）；project_candidates=服务端发题时的候选清单 [{name, code}]，供下一轮
    # 收集轮把用户的编号回应还原为 project_choice（LLM 照抄 + 服务端严格校验，
    # 与老快路径同一协议）。预填命中/弹窗生成/取消后清空防泄漏；reset_ticket
    # 只清 candidates 保留 asked——候选是「人」的属性，换个话题不该重复烦用户。
    project_asked: bool = False
    project_candidates: List[Dict[str, str]] = field(default_factory=list)
    # ORS-985：项目题出口状态。user_replied=出题后用户已发过非序号消息（重出
    # 题防抖——用户明明回应了「不在里面」还重发同一道题=骚扰，且长题面挤占
    # 对话窗口把原始问题顶出上下文）；via_dialog=用户已表示候选里没有他的
    # 项目（LLM 判定 project_none），项目改走弹窗自选/管理员新建，本单闸门
    # 不再出项目题。
    project_ask_user_replied: bool = False
    project_via_dialog: bool = False
    # 项目提及跨轮持久（0828 治本）：咨询轮 LLM 输出 project_mention（用户原话，
    # 如「摇人吧」）→ 服务端唯一子串匹配校验池命中后落此。修复「开头提过项目、
    # 交互多轮后提单，历史窗口(8轮)/记忆buffer(10条)截断导致 LLM 看不到」——
    # 提单闸门消费它直接预填，不看窗口脸色。覆盖语义：新 mention 命中即覆盖
    # （用户改口）；cancel/提交后清；reset_ticket 保留（是「人」的属性）。
    mentioned_project: Optional[Dict[str, str]] = None
    # 项目提及歧义挂起（0829 反问体现智能性）：mention 唯一指代到 ≥2 个项目
    # （如「安吉」→ 安吉中力智芯/中力富阳/AGV-USP）时存候选 [{name, code}]，
    # 回答轮据此反问「您指的是哪个项目」。用户给出确认信息（在候选池唯一命中）
    # 后提升为 mentioned 并清空；用户转移话题/取消/提单后清——话题级临时澄清
    # 状态，不是「人」的持久属性（与 project_candidates 区别）。
    ambiguous_project_candidates: List[Dict[str, str]] = field(default_factory=list)
    # 用户画像（0904，users 表）：{name, department, job_level_cn, modules_text,
    # duty}。run/run_stream 入口按 created_by 解析一次后随 memory 持久化，
    # 三套 prompt 注入【用户】块让 LLM 结合岗位/职责回答；空 = 未解析或查无
    # 此人（对话照常，AI 不知用户身份）。
    user_profile: dict = field(default_factory=dict)
    # 快速提单（ORS-1332）：用户一句话提 bug/需求时，规划器 quick_ticket 工具
    # 给出的 {ticket_type: bug|feature, summary: 用户原话概述}。非空期间下一轮
    # 优先走快速提单分支（选项目 → USP 产品选版本 → 弹窗），不经过主 LLM 收集。
    quick_ticket: Optional[Dict[str, str]] = None
    # 快速提单已确认的项目 {name, code}（项目题还原后落此，选择版本/建草稿用）
    quick_project: Optional[Dict[str, str]] = None
    # 快速提单已选 USP 版本 {id, semver}（仅 USP产品 项目；前端版本面板选定后
    # 由 /ticket/quick 接口写入并生成草稿）
    quick_version: Optional[Dict[str, str]] = None


# ============================================================
# 状态辅助函数
# ============================================================

def _load_agent_state(metadata: dict) -> Optional[AgentState]:
    s = metadata.get("agent_state")
    if not s:
        return None
    # 防御：agent_state 可能被上传接口（/qa/upload 第4段）写入不完整——
    # 新会话首次动作是上传时，仅存了 {"attachments": [...]}、缺 session_id 等关键字段，
    # 直接 s["session_id"] 会 KeyError 中断诊断。此时视为无状态，由 pipeline 重新初始化
    # （attachments 仍会被 _save_agent_state 的 existing.get("attachments", []) 保留）。
    if not s.get("session_id"):
        return None
    # 三态迁移：旧持久化数据的 {} 表示「从未决定」（旧语义），新语义 {} =「已决定无需补」。
    # 区分靠 save 侧的 rf_decided_empty 旗标：新数据 {} 原样还原（否则 confirm_submit
    # 重载后误判 None → 重跑 decide 定出新清单拦截提交，0827 生产卡死事故）；
    # 无旗标的旧数据 {}（污染清单清洗后为空）仍归 None 重新 decide，卡住的会话自愈。
    # 加载即清洗：历史会话锁定的污染清单（嵌套 dict 被 str() 成 {'page module:'问题页
    # 残片，0825 生产按钮提单事故）清洗后为空 → 归 None 重新 decide，卡住的会话自愈。
    _rf_sanitized = _sanitize_required_fields(s.get("required_fields"))
    _rf_final = _rf_sanitized if (_rf_sanitized or s.get("rf_decided_empty")) else None
    # 两字段成对归一：污染清单清洗后 required_fields=None，若 ticket_collecting
    # 仍是旧值，收集模式会一直空转；清空让 required_fields 重新 decide 自愈。
    _tc_final = list(s.get("ticket_collecting") or []) if _rf_final is not None else []
    _ref_tickets = _load_reference_tickets(s)
    _ref_primary_id = _ref_tickets[0]["id"] if _ref_tickets else None
    _ref_primary_title = _ref_tickets[0]["title"] if _ref_tickets else ""
    return AgentState(
        session_id=s["session_id"],
        problem_summary=s.get("problem_summary", ""),
        ruled_out=s.get("ruled_out", []),
        hypotheses=s.get("hypotheses", []),
        collected_info=s.get("collected_info", {}),
        diagnosis_rounds=s.get("diagnosis_rounds", 0),
        phase=s.get("phase", "idle"),
        original_query=s.get("original_query", ""),
        last_submitted_ticket=s.get("last_submitted_ticket", {}),
        ticket_seq=s.get("ticket_seq", 0),
        ticket_ready=s.get("ticket_ready", False),
        ticket_type=s.get("ticket_type", ""),
        ticket_collecting=_tc_final,
        required_fields=_rf_final,
        context_start=s.get("context_start", 0),
        collect_rounds=s.get("collect_rounds", 0),
        tool_loop_active=bool(s.get("tool_loop_active", False)),
        pending_prefill_project=s.get("pending_prefill_project") or None,
        ticket_boundary_prefix=str(s.get("ticket_boundary_prefix") or ""),
        last_ticket_submitted_at=int(s.get("last_ticket_submitted_at") or 0),
        user_spoke_after_submit=bool(s.get("user_spoke_after_submit", False)),
        field_ask_rounds=dict(s.get("field_ask_rounds") or {}),
        ticket_ref_context=str(s.get("ticket_ref_context") or ""),
        reference_tickets=_ref_tickets,
        reference_ticket_id=_ref_primary_id,
        reference_ticket_title=_ref_primary_title,
        project_asked=bool(s.get("project_asked", False)),
        project_candidates=[c for c in (s.get("project_candidates") or [])
                            if isinstance(c, dict)],
        project_ask_user_replied=bool(s.get("project_ask_user_replied", False)),
        project_via_dialog=bool(s.get("project_via_dialog", False)),
        mentioned_project=s.get("mentioned_project")
        if isinstance(s.get("mentioned_project"), dict) else None,
        ambiguous_project_candidates=[c for c in (s.get("ambiguous_project_candidates") or [])
                                      if isinstance(c, dict)],
        user_profile=dict(s.get("user_profile") or {}),
        quick_ticket=s.get("quick_ticket")
        if isinstance(s.get("quick_ticket"), dict) else None,
        quick_project=s.get("quick_project")
        if isinstance(s.get("quick_project"), dict) else None,
        quick_version=s.get("quick_version")
        if isinstance(s.get("quick_version"), dict) else None,
    )


def _save_agent_state(memory, state: AgentState) -> None:
    existing = memory.metadata.get("agent_state", {})
    memory.metadata["agent_state"] = {
        "session_id": state.session_id,
        "problem_summary": state.problem_summary,
        "ruled_out": state.ruled_out,
        "hypotheses": state.hypotheses,
        "collected_info": state.collected_info,
        "diagnosis_rounds": state.diagnosis_rounds,
        "phase": state.phase,
        "original_query": state.original_query,
        "last_submitted_ticket": state.last_submitted_ticket,
        "ticket_seq": state.ticket_seq,
        "ticket_ready": state.ticket_ready,
        "ticket_type": state.ticket_type,
        "ticket_collecting": state.ticket_collecting,
        # None=从未决定；持久化为 null，加载时还原为 None。{} 仍是「已决定无需补字段」
        # （rf_decided_empty 旗标区分新语义 {} 与旧数据污染清洗后的 {}，见 _load 侧）。
        "required_fields": state.required_fields,
        "rf_decided_empty": state.required_fields is not None and not state.required_fields,
        "context_start": state.context_start,
        "collect_rounds": state.collect_rounds,
        "tool_loop_active": state.tool_loop_active,
        "pending_prefill_project": state.pending_prefill_project,
        "ticket_boundary_prefix": state.ticket_boundary_prefix,
        "last_ticket_submitted_at": state.last_ticket_submitted_at,
        "user_spoke_after_submit": state.user_spoke_after_submit,
        "field_ask_rounds": state.field_ask_rounds,
        "ticket_ref_context": state.ticket_ref_context,
        "reference_tickets": state.reference_tickets,
        "reference_ticket_id": state.reference_ticket_id,
        "reference_ticket_title": state.reference_ticket_title,
        "project_asked": state.project_asked,
        "project_candidates": state.project_candidates,
        "project_ask_user_replied": state.project_ask_user_replied,
        "project_via_dialog": state.project_via_dialog,
        "mentioned_project": state.mentioned_project,
        "ambiguous_project_candidates": state.ambiguous_project_candidates,
        "user_profile": state.user_profile,
        "quick_ticket": state.quick_ticket,
        "quick_project": state.quick_project,
        "quick_version": state.quick_version,
        "attachments": existing.get("attachments", []),  # 保留上传的附件
    }


def _agent_state_summary(state: AgentState) -> dict:
    return {
        "phase": state.phase,
        "problem_summary": state.problem_summary[:100] if state.problem_summary else "",
        "diagnosis_rounds": state.diagnosis_rounds,
        "hypotheses": state.hypotheses,
        "collected_fields": list(state.collected_info.keys()),
        "ticket_ready": state.ticket_ready,
        "ticket_type": state.ticket_type,
    }


def _file_in_allow(r, allow_map: Dict[str, List[str]]) -> bool:
    """检索命中是否在车型族文件白名单内（ORS-1082）。

    allow_map：{sub_domain: [文件名白名单]}——只约束平铺目录（product_catalog
    下 66 款车型平铺，sub_domain 整体一个，过滤不了型号）；其余目录一律放行。
    """
    allow = allow_map.get((r.sub_domain or "").strip() or "")
    if not allow:
        return True
    return (r.source_file or "").rsplit("/", 1)[-1] in allow


def _is_last_ticket_reference_submission(state: AgentState, query: str,
                                         reset_ticket: bool = False) -> bool:
    """1224 生产实锤：用户引用上一张已提交工单的号、且本轮主题没变时，
    即使 LLM 误判提单意图，也不能再生成一版“看起来像上一张”的新草稿。"""
    last = state.last_submitted_ticket or {}
    last_no = str(last.get("ticket_id") or "").strip()
    last_topic = str(last.get("topic") or "").strip()
    cur_topic = str(state.problem_summary or "").strip()
    if not last_no or last_no == "cancelled" or reset_ticket:
        return False
    q = query or ""
    has_last = (
        f"#{last_no}" in q
        or f"工单{last_no}" in q
        or (len(last_no) >= 3 and last_no in q)
    )
    same_topic = bool(
        last_topic and cur_topic and (
            last_topic == cur_topic
            or last_topic in cur_topic
            or cur_topic in last_topic))
    return has_last and same_topic


def _can_submit(state: AgentState) -> tuple[bool, str]:
    """闭环保护：防「提交后用户一句话没说」的机器性重复提单。

    判据（0901 重构）：last_submitted_ticket 非空（提交过或取消过草稿）且
    之后用户没再发过任何消息（user_spoke_after_submit=False）时拦截。
    用户只要又说话了就视为开启新对话，提单放行——新消息算不算真新问题
    由 LLM 在提单流程里判断，闸门不再用 problem_summary 判断（旧判据的
    写入口在 state_update 工具，而诊断全走 oneshot 单轮分支无工具，
    summary 永远没人写 → 用户描述得再详细也被拦，0901 生产实锤）。

    例外：收集模式（ticket_collecting 非空）说明提单流程已启动、问题已在
    对话中确认（首轮就设了 required_fields），此时绝不拦截——否则用户在
    补字段时会被「刚提交过工单」误拦，submit 失效后 LLM 反复追问同一字段、
    收集轮数超限强制弹窗。

    不依赖 phase——run_stream 会提前把 phase 改成 diagnosing，phase 不可靠。
    对话路径和按钮路径都调用此函数，行为一致。
    """
    if state.ticket_collecting:
        return True, ""
    if state.last_submitted_ticket and not state.user_spoke_after_submit:
        return False, "刚放弃或提交过工单，请先描述新问题再提单。"
    return True, ""


# ============================================================
# 用户画像（0904）：对话侧注入用户身份，LLM 结合岗位/职责回答
# 数据源 users 表（与派单 EngineerProfile 同源）；正常缓存 5 分钟、
# 失败/查无负缓存 60 秒——与项目候选同一套纪律，任何降级不阻断对话。
# ============================================================

_USER_PROFILE_CACHE: Dict[str, tuple] = {}

_JOB_LEVEL_CN = {1: "一线工程师", 2: "管理/审核", 3: "最高负责人"}


def _flatten_resp_modules(modules) -> str:
    """responsibility_modules 三层/两层/扁平 JSON → 「产品：界面(功能)」串。

    三层 {产品:{界面:[功能]}} → 产品：界面(功能1、功能2)；两层 {产品:[模块]}
    → 产品：模块1、模块2；旧扁平 list → 「其他」归一；垃圾输入返回空串。
    """
    if isinstance(modules, str):
        try:
            modules = json.loads(modules)
        except Exception:
            return ""
    if isinstance(modules, list):
        modules = {"其他": modules}
    if not isinstance(modules, dict):
        return ""
    parts = []
    for prod, sub in modules.items():
        if isinstance(sub, dict):
            subs = []
            for iface, funcs in sub.items():
                if isinstance(funcs, list) and funcs:
                    subs.append(f"{iface}({'、'.join(str(x) for x in funcs)})")
                else:
                    subs.append(str(iface))
            parts.append(f"{prod}：{'/'.join(subs)}" if subs else str(prod))
        elif isinstance(sub, list) and sub:
            parts.append(f"{prod}：{'、'.join(str(x) for x in sub)}")
    return "；".join(parts)


async def _resolve_user_profile(username: str) -> dict:
    """username → users 表画像 {name, department, job_level_cn, modules_text, duty}。

    department_id 关联 departments 表取名，ID 空回退旧字符串列（与
    engineers_sync 同一兼容逻辑）。查不到人/任何异常返回 {}——对话照常，
    只是 AI 不知道用户身份。
    """
    key = (username or "").strip()
    if not key:
        return {}
    now = time.time()
    cached = _USER_PROFILE_CACHE.get(key)
    if cached and now < cached[0]:
        return cached[1]
    from ai.core.database import SessionLocal
    from sqlalchemy import text
    loop = asyncio.get_running_loop()

    def _query():
        session = SessionLocal()
        try:
            row = session.execute(text(
                "SELECT u.name, d.name, u.department, u.job_level, "
                "       u.responsibility_modules, u.duty_text "
                "FROM users u LEFT JOIN departments d ON u.department_id = d.id "
                "WHERE u.username = :u LIMIT 1"
            ), {"u": key}).fetchone()
            # 项目内角色（0916）：user_project_roles.role_id → roles.name
            # （调度研发/实施/项目经理…）——用户画像缺的受众信号：研发可深入
            # 原理、实施要现场动作、管理要结论优先。跨项目去重聚合。
            roles = session.execute(text(
                "SELECT DISTINCT r.name FROM user_project_roles upr "
                "JOIN roles r ON r.id = upr.role_id "
                "JOIN users u ON u.id = upr.user_id "
                "WHERE u.username = :u AND r.name IS NOT NULL AND r.name <> ''"
            ), {"u": key}).fetchall()
            return row, [r[0] for r in roles if r[0]]
        finally:
            session.close()

    try:
        row, project_roles = await asyncio.wait_for(
            loop.run_in_executor(None, _query), timeout=1.5)
    except Exception as e:
        logger.warning(f"[user_profile] 查询失败(降级无画像): username={key}, err={e}")
        _USER_PROFILE_CACHE[key] = (now + 60, {})
        return {}
    if not row:
        _USER_PROFILE_CACHE[key] = (now + 60, {})
        return {}
    profile = {
        "name": (row[0] or key).strip(),
        "department": ((row[1] or row[2]) or "").strip(),
        "job_level_cn": _JOB_LEVEL_CN.get(row[3], ""),
        "modules_text": _flatten_resp_modules(row[4])[:120],
        "duty": ((row[5] or "").strip())[:80],
        "project_roles": ("、".join(project_roles))[:60],
    }
    _USER_PROFILE_CACHE[key] = (now + 300, profile)
    # 打全五项：低频事件（每用户 5 分钟一次），排障时一眼看出哪些字段空
    logger.info(f"[user_profile] 解析成功: {key} → {profile}")
    return profile


_USP_BASELINE_TICKET_TYPES = ("requirement", "fix")
_USP_DEVELOPER_TICKET_TYPES = ("bug", "fix", "feature", "requirement")
_USP_BASELINE_REQUIRED = "需要 USP／ORS 产品访问权限才能提交入基线需求或基线缺陷"
_USP_VERSION_REQUIRED = "需要 USP／ORS 产品访问权限才能选择具体 USP 版本；请选择「版本待定」"
_USP_TEAM_REQUIRED = (
    "USP 产品的需求单和 Bug 单仅限 USP 版本参与人员提交；如需提单，请联系 USP 团队同学。"
)


def _is_usp_baseline_ticket(ticket: dict) -> bool:
    """USP产品 的入基线需求（requirement）/ 基线缺陷（fix）。"""
    t = ticket or {}
    project_name = str(t.get("project") or "").strip()
    project_id = str(t.get("project_id") or "").strip()
    ttype = str(t.get("type") or "").strip().lower()
    return (project_name == _USP_PRODUCT_NAME or project_id == "000") and ttype in _USP_BASELINE_TICKET_TYPES


def _is_usp_requirement_or_bug_ticket(ticket: dict) -> bool:
    """USP产品 的需求单 / Bug 单（含版本待定 feature/bug 与基线 requirement/fix）。"""
    t = ticket or {}
    project_name = str(t.get("project") or "").strip()
    project_id = str(t.get("project_id") or "").strip()
    ttype = str(t.get("type") or "").strip().lower()
    return ((project_name == _USP_PRODUCT_NAME or project_id == "000")
            and ttype in _USP_DEVELOPER_TICKET_TYPES)


async def _has_usp_ticket_access(username: str) -> bool:
    """USP 需求单 / Bug 单提交资格：读取后端按当前 USP 版本参与人员名单算出的字段。"""
    if not username:
        return False
    try:
        from app.services.identity_service import IdentityService
        user = await asyncio.to_thread(IdentityService.get_user, username)
        return (user or {}).get("can_submit_usp_ticket") is True
    except Exception:
        logger.warning("读取 USP 提单权限失败", exc_info=True)
        return False


async def _has_usp_product_access(username: str) -> bool:
    """USP 产品访问权限（非需求/Bug 类型历史校验用）。"""
    if not username:
        return False
    try:
        from app.services.identity_service import IdentityService
        user = await asyncio.to_thread(IdentityService.get_user, username)
        return (user or {}).get("usp_product_access") is True
    except Exception:
        logger.warning("读取 USP 产品权限失败", exc_info=True)
        return False


def _user_profile_block(state: "AgentState") -> str:
    """【用户】身份块——三套 prompt 共用（全量走 _session_state_block 内嵌，
    收集/快路径在 _build_diagnosis_prompt 拼接）。无画像返回空串不注入。

    使用规则抽象表述（flash 会把具体示例逐字抄进输出的老毛病），
    且明确「无需每句称呼用户名」防谄媚式回复。
    """
    p = getattr(state, "user_profile", None) or {}
    if not p.get("name"):
        return ""
    seg = [p["name"]]
    if p.get("department"):
        seg.append(p["department"])
    if p.get("job_level_cn"):
        seg.append(p["job_level_cn"])
    if p.get("project_roles"):
        seg.append(p["project_roles"])
    lines = [f"【用户】{'｜'.join(seg)}"]
    _duty_parts = []
    if p.get("modules_text"):
        _duty_parts.append(f"负责：{p['modules_text']}")
    if p.get("duty"):
        _duty_parts.append(p["duty"])
    if _duty_parts:
        lines.append(f"【用户职责】{'｜'.join(_duty_parts)}")
    lines.append(
        "（回答时可结合用户岗位、职责与项目内角色调整针对性与深浅——"
        "偏研发/算法背景的可深入技术细节与原理推导；偏实施/现场的给可执行的"
        "操作步骤与检查动作；偏管理的先给结论与影响面再展开。"
        "按职级适当调整表达的正式程度与内容详略，但保持一致的专业工程师态度，"
        "不因职级谄媚或怠慢；无需每句称呼用户名。"
        "用户询问自己的身份/姓名时，以【用户】信息直接回答——"
        "用户在问自己是谁，不是在问你（助手）的身份）")
    return "\n".join(lines) + "\n"


def _vehicle_mode_block(memory, query: str = "") -> str:
    """【车辆】扫码定制模式块（XQE 试点，0929；0930 选项引导规则）。

    query：本轮用户输入原文，用于判定「上一轮选项是否已被作答」——见 last_choices
    段落。不传（默认空串）时按「尚未回答」处理，与旧行为一致。

    会话经模式确认接口（/mode/confirm）注册 metadata["vehicle_mode"] 后，
    三套 prompt（全量诊断/收集/快路径）均注入本块：车型信息已确认，
    涉及车型的字段视为已回答不追问；追问选项引导规则（vehicle_choices
    JSON 顶层字段）。常规会话（无该键）返回空串——零注入、零行为变化。
    """
    vm = (getattr(memory, "metadata", None) or {}).get("vehicle_mode") or {}
    if not vm.get("model"):
        return ""
    seg = [f"车型 {vm['model']}"]
    if vm.get("vehicle_code"):
        seg.append(f"车号 {vm['vehicle_code']}")
    if vm.get("project_name"):
        seg.append(f"车辆所属项目「{vm['project_name']}」")
    if vm.get("customer_name"):
        seg.append(f"客户「{vm['customer_name']}」")
    lines = [
        f"【车辆】本会话进入车型专属模式：U 老师现在是**这台车**的专属售后助手——"
        f"{'｜'.join(seg)}。一切问题默认围绕这台车与该车型展开：",
        "- 该车的车型/型号是已知信息，涉及这些的字段不要向用户追问；",
        "- 一切问题默认发生在车端，不要询问问题出现在哪个系统或页面；",
        "- 回答只依据该车型的知识库内容展开，知识库没有的如实说明；",
        "- 用户报故障码时：直接按码在知识库精确查证，命中即给出该码的含义与"
        "处置（临时处理/根治/处置级别），不要反问码出现的界面或环境，不要先"
        "科普码段分类；查不到该码才如实说明，引导确认码是否输入完整。",
    ]
    last = vm.get("last_choices") or []
    if last:
        _q = (query or "").strip()
        if _q and _q in [str(c).strip() for c in last]:
            # 用户点了选项原文作答——前提「尚未回答」不再成立。此时若照旧注入
            # 「不要重复给出选项」，模型会把**下一层**的新分叉一起压住（0930 实机：
            # 点「报识别超时」后沿树继续下钻的方向被摊成正文段落，不出气泡）。
            # 选项原文另有一层用途：气泡不进 message 正文，模型只能靠这里还原
            # 「用户答的是哪一项」。
            lines.append(
                "【车辆】上一轮你给出的选项是（" + "／".join(last) + "），用户已选择「"
                + _q + "」：按该选项的含义继续处理。若该方向下知识库仍有明确互斥的"
                "分支、需再确认属于哪种才能继续，照常输出 vehicle_choices 出下一层选项。")
        else:
            lines.append(
                "【车辆】上一轮你已给出选项（" + "／".join(last) + "）且用户尚未回答："
                "不要重复给出选项；用户以选项原文回应时，按该选项的含义理解并继续处理。")
    lines.append(
        "【车辆】选项引导：当且仅当知识库检索内容对当前问题存在明确互斥的分支、"
        "需要确认用户属于哪种分支才能继续处理时，在输出 JSON 顶层增加 "
        "vehicle_choices 字段（字符串数组），填 2~3 个分支的简短短语——选项必须"
        "来自知识库检索内容，不得编造；分支多于 3 个时只给常见程度最高的 3 个，"
        "并按该顺序排列，其余分支由用户自行描述；此时 message 只写一句引导"
        "问题，不要在正文里罗列选项或编号。以下情形一律不输出该字段：知识库内容没有明确分支、"
        "问题可以直接回答、需要用户开放描述、应当转工单、上一轮已给出选项尚未"
        "回答、当前在收集工单信息。用户问的是故障码时不出选项，引导其直接输入"
        "完整故障码即可。")
    return "\n".join(lines) + "\n"


def _session_state_block(state: "AgentState", memory, query: str = "") -> str:
    """会话全局状态块（0901，主 LLM 全局视角）。

    病根（0831 生产 PDA 误判）：提交动作不写对话（submit 形态 message 留空、
    弹窗路径前端事件），主 LLM 只能从对话文本考古状态——10 轮提单痕迹 +
    ticket_intent 的 OR 子句被读成「提单流程延续」。此块每轮由服务端从
    AgentState（单一事实源：提交清空/挂起/预填都可靠维护）确定性渲染，
    给 LLM 判断 ticket_intent/reset_ticket 的事实锚点，免疫对话窗口截断
    （归档分隔线被 8 轮窗口挤出后失效，此块每轮都在）。

    ⚠️ 不透露上一单的 project/主题/单号——flash 会从主题里挖出 project/
    problem 写回 state_update 绕过闭环保护（旧 last_ticket_context 既定纪律），
    单号会诱导抠号当 referenced_ticket。只说「已提交+完结」这个事实。
    """
    lines = []
    # 用户身份块置顶（0904）：用户是会话里最稳定的上下文，先于工单/项目事实
    _up = _user_profile_block(state)
    if _up:
        lines.extend(_up.splitlines())
    # 车辆定制模式块（XQE 试点）：扫码绑定会话的车型事实，先于工单事实；
    # 常规会话空串零开销
    _vm = _vehicle_mode_block(memory, query or (getattr(state, "original_query", "") or ""))
    if _vm:
        lines.extend(_vm.splitlines())
    _lt = state.last_submitted_ticket or {}
    if _lt.get("ticket_id") or _lt.get("db_id"):
        _when = ""
        try:
            if _lt.get("submitted_at"):
                _when = time.strftime(
                    "%m-%d %H:%M", time.localtime(int(_lt["submitted_at"])))
        except Exception:
            _when = ""
        lines.append(
            f"【上一张工单】已提交{_when and f'（{_when}）'}——该单流程**已完结归档**，"
            "之后用户的每条消息都是全新对话，不是该单的延续或补信息")
    else:
        lines.append("【上一张工单】（无）")
    if state.ticket_collecting:
        lines.append(
            f"【本单进度】提单进行中：字段收集中，还缺 {'、'.join(state.ticket_collecting)}")
    elif (getattr(memory, "metadata", None) or {}).get("ticket_draft"):
        lines.append("【本单进度】提单进行中：工单草稿已生成，弹窗待用户确认（尚未提交）")
    else:
        lines.append("【本单进度】当前不在提单流程中（无草稿、未收集字段）")
    _pf = state.pending_prefill_project or state.mentioned_project
    if _pf:
        lines.append(f"【项目】已确定「{_pf.get('name')}」")
    elif getattr(state, "ambiguous_project_candidates", None):
        lines.append("【项目】待确认：系统已向用户列出候选反问")
    elif getattr(state, "project_candidates", None):
        # 编号题挂着未答（0903）：题面列编号列表（0904 回退，旧前端兼容），
        # 候选只在本块可见——答编号轮落到全量诊断 prompt 时唯一的还原依据。
        _pc = state.project_candidates
        _pc_lines = "\n".join(
            f"  {i}. {_format_project_display(c)}"
            for i, c in enumerate(_pc, 1))
        lines.append(
            "【项目】待确认：系统已向用户列出下列候选（项目确认环节，等用户选择）：\n"
            + _pc_lines + "\n"
            "→ 用户本轮以序号回应（如「1」「第2个」）时，把对应行完整项目名"
            "原样照抄进输出 JSON 顶层的 project_choice 字段；用户直接报项目名也照抄；"
            "指代上一单项目 → project_choice 填 \"last\"；用户说都不是 → 留空；"
            "用户问其他问题时正常回答，不要因此重新追问项目。")
    else:
        lines.append("【项目】本单未确定（由系统在需要时引导，你不要追问项目名）")
    block = "\n".join(lines)
    # 闭环保护固定话术（原 last_ticket_context 强版本收编）：_can_submit 判定
    # 不允许提单时，直接告诉 LLM 必须回复的固定话术，防 LLM 闲聊绕开。
    _can, _block_msg = _can_submit(state)
    if _lt.get("ticket_id") and not _can:
        block += (
            "\n⚠️ 刚提交过工单且还没有新问题：用户只说【转工单/提单】"
            "而不描述任何新故障/新问题时，不诊断不闲聊，只回复"
            f"「{_block_msg}」；用户描述了新故障/新问题（如【车不跑了】【配置怎么弄】）"
            "→ 正常诊断、回答、提取 problem_summary，就像新会话一样。"
        )
    return block


def _sanitize_required_fields(rf) -> dict:
    """required_fields 采纳前的类型清洗：key/value 必须是非空字符串。

    LLM 偶尔把字段写成嵌套对象（"required_fields": {"page_module":
    {"page module": "问题页"}}）——旧代码 str(v) 会把嵌套 dict 字符串化成
    {'page module': '问题页'}，再 [:20] 截断成 {'occurrence time': 这种
    残片直接进判缺提示（0825 生产：按钮提单显示「还差 {'page module:'问题页、
    {'occurrence time:」）。非字符串 value 一律丢弃该字段；字段数不足由
    既有的 <2 不采信 / _decide_ticket_fields 重生成机制兜住。
    """
    if not isinstance(rf, dict):
        return {}
    out = {}
    for k, v in rf.items():
        if not isinstance(k, str):
            continue
        k2 = k.strip().strip("'\"")
        label = v.strip().strip("'\"") if isinstance(v, str) else ""
        # 标签要求是 ≤8 字中文短语——含花括号/引号即 str(dict) 残片特征
        # （{'page module': '问题页），丢弃。历史会话的 Redis 状态里存的已是
        # 字符串化残片（类型是 str），只靠非 str 判别拦不住，须按内容识别。
        if any(c in label for c in "{}'\""):
            continue
        if k2 and label and len(k2) <= 40:
            # 项目铁律硬闸（根治口）：decide 即便违令把 project 列进 required
            # （prompt 明禁仍发生，0827 flash 实锤），采纳时一律洗掉。
            if _is_project_field(_canonical_field_key(k2)):
                logger.info(f"[required_fields] 洗掉 project 类字段（项目只经弹窗）: {k2}")
                continue
            out[_canonical_field_key(k2)] = label[:20]
    return out


def _check_required_fields(ticket: dict) -> dict:
    """统一的前置校验：所有类型转工单都必须绑定项目（project_id 优先，回退 project 名称）。
    与前端确认弹窗的「项目必选（所有类型）」规则对齐：未绑定项目时拒绝提交并给出提示。
    项目选择的唯一入口是确认弹窗的搜索选择，对话中不收集。
    返回 {"ok": bool, "missing": [...], "prompt": "..."}
    """
    missing = []
    if not ticket.get("project_id", "").strip() and not ticket.get("project", "").strip():
        missing.append("project")
    ok = len(missing) == 0
    return {
        "ok": ok,
        "missing": missing,
        "prompt": "" if ok else "请先在确认弹窗中选择要关联的项目，再提交工单。",
    }


def _section_key(title: str, source_file: str = "", sub_domain: str = "") -> tuple:
    """同节 cap 的节 key = 源文件 + 二级/三级标题（## / ###）。

    标题层级只用「 / 」分隔（H1 / ## / ###，见 kb_markdown 解析）。
    「·」是文档名和子项里的普通符号，不能当层级切——ORS 文档 H1
    自带「摇人吧 · 产品功能文档（知识库版）」，旧逻辑按第一个「 · 」切
    出「摇人吧」，整篇 60KB（几十个 chunk）都被算成同一节，同节 cap=2
    把后文小节全挤掉：问「支持哪些工单类型」时名额被「产品总览/文档根」
    占满，正确的 4.5 表格块命中后被 cap 丢弃（生产 11-30 实锤）。

    手册 §2.1 按 ### 拆成「2.1 机器人上线 > 2.1.3 科钛车上线」这类标题，
    **必须用 H3 子节做 key**：自研/睿芯行/科钛是并列主题，共用父节 key
    会让同节 cap=2 把第三个小节挤掉（1210 生产实锤：科钛上线稠密第 1
    被 cap 丢弃，回答错用了睿芯行流程）。
    """
    _t = title or ""
    # 用未 strip 的标题切分：FAQ 标题以「 / 」开头（首段为空），strip 后层级会错位
    _parts = _t.split(" / ")
    if len(_parts) >= 2:
        # 两段/三段：取「主题/小节」段（FAQ 是「/ 主题 / 问题」取主题；
        # 错误码「文档 / 码」取码；ORS「H1 / 4.5 …」取 4.5）
        _sec = _parts[1].strip()
    else:
        _sec = _t.strip()
    if " > " in _sec:
        # ## 内再带 ### 子节（手册章节）→ 用最深子节
        _sec = _sec.rsplit(" > ", 1)[-1].strip()
    else:
        # 「·」是文档名里的普通符号，不能把整篇算成同一节
        _sec = re.split(r" [·] ", _sec, maxsplit=1)[0].strip()
    return (source_file or sub_domain or "", _sec)


def _pick_kb_supplement_floor(results, seen_ids, limit=2, threshold=0.65):
    """补充知识（kb_supplement）子域保底：从已召回结果里挑稠密 topN 进精排池。

    1210 生产实锤：货叉抬升文档 team 稠密第 4，但精排池只取「每域 top2 +
    全局 dense top4 + sparse top4」，仍被挤出，最终 prompt 只剩版本历史，
    答偏成「前置点中转」。补充知识常因用户措辞与文档标题不同而排不进固定
    名额，这里按子域单独保底；精排仍会再筛，不会无脑进 prompt。
    """
    candidates = sorted(
        (r for r in (results or [])
         if (getattr(r, "sub_domain", "") or "") == "kb_supplement"
         and getattr(r, "vector_score", 0)),
        key=lambda r: r.vector_score, reverse=True)
    picked = []
    for r in candidates:
        if len(picked) >= limit:
            break
        if r.id in (seen_ids or set()):
            continue
        if (r.vector_score or 0) < threshold:
            break
        picked.append(r)
    return picked


def _reset_state_after_submit(agent_state: AgentState, memory, ticket: dict, db_id,
                              draft: bool = False) -> None:
    """提单成功后的统一状态收尾（对话路径 submit / 按钮路径 confirm_submit 共用）。

    记录上一个工单、清空诊断状态、归档旧对话切片。两条提单路径必须走同一份
    收尾逻辑，避免改一处漏一处导致状态漂移（如"对话提了单、按钮还能再提"）。
    注意：只更新 memory 里的 agent_state（_save_agent_state），不调 save_memory——
    由调用方在完成各自的额外操作（如弹窗路径 pop ticket_draft）后再持久化。

    ``draft=True``（保存草稿）：同样清空状态防止重复提单，但不记「上一单已提交」、
    不往对话里追加「工单已提交」收尾轮——草稿还没有真正提交。
    """
    agent_state.phase = "resolved"
    # 上一单的动态字段 + 最终描述：供下一单收集时解析「车型还是上次的」这类指代。
    # 不做字段白名单——collected_info 是上一单 LLM 自己决定的字段和用户原话，
    # description 是最终提交版（含弹窗编辑），能否被指代引用由收集轮 LLM 判断。
    if not draft:
        agent_state.last_submitted_ticket = {
            # 对用户展示/引用的是数字工单号（tasks.id），不是 AI 内部编号；
            # 旧实现存 AI-xxx 导致「#595」这类引用永远匹配不到、规划器还会
            # 把内部编号当工单号注入/回显。内部编号单列 ai_ticket_id。
            "ticket_id": str(db_id or ticket.get("ticket_id") or ""),
            "ai_ticket_id": str(ticket.get("ticket_id") or ""),
            "db_id": db_id,
            "title": ticket.get("title", ""),
            "topic": agent_state.problem_summary,
            "submitted_at": int(time.time()),
            # 上单项目（0828 指代预填）：用户下单说「项目还是上次提单的项目」时，
            # LLM 输出 project_choice="last" → 服务端从这里取，数据来自真实提交
            # 记录无需校验池。上单未绑项目时为空 → 指代按未命中走闸门出题兜底。
            "project": str(ticket.get("project") or ""),
            "project_id": str(ticket.get("project_id") or ""),
            "collected_info": dict(agent_state.collected_info),
            "description": str(ticket.get("description") or "")[:400],
        }
    # 清空诊断状态——下一轮自动开始新诊断
    agent_state.problem_summary = ""
    agent_state.user_spoke_after_submit = False  # 闸门重新武装：防同轮/狂点重复触发
    agent_state.ruled_out = []
    agent_state.hypotheses = []
    agent_state.collected_info = {}
    agent_state.diagnosis_rounds = 0
    agent_state.original_query = ""
    agent_state.ticket_ready = False
    agent_state.ticket_type = ""
    agent_state.ticket_collecting = []  # 工单已提交，退出工单填写模式
    agent_state.required_fields = None   # 重置动态必填字段（None=从未决定，防「已决定空清单」被重写）
    agent_state.collect_rounds = 0      # 重置收集轮数
    agent_state.pending_prefill_project = None  # 项目预填随单清空，不泄漏到下一单
    agent_state.field_ask_rounds = {}   # 字段追问计数随单清空，不泄漏到下一单
    _clear_ticket_reference_state(agent_state)  # 工单引用上下文/多引用/来源关系随单清空
    agent_state.project_asked = False        # 项目选择题标志随单重置（下一单重新问）
    agent_state.project_candidates = []      # 编号候选映射随单清空，不泄漏到下一单
    agent_state.project_ask_user_replied = False  # ORS-985：防抖标记随单重置
    agent_state.project_via_dialog = False   # ORS-985：弹窗自选标记随单重置（下一单重新问）
    agent_state.mentioned_project = None     # 项目提及随单清空（0828 治本：下一单重新捕捉）
    agent_state.ambiguous_project_candidates = []  # 歧义反问随单清空（0829：下一单重新捕捉）
    # 快速提单（ORS-1332）状态随单清空：下一单重新由规划器识别
    agent_state.quick_ticket = None
    agent_state.quick_project = None
    agent_state.quick_version = None
    # 附件随单消费：本单已把累积附件带进 tasks.attachments（upsert_task 已入库），
    # 清空防止下一单误带——提单后又发图问问题、再换话题提新单时，那张诊断图
    # 不该混进新单。写 raw dict：下方 _save_agent_state 的 existing 透传会把
    # 空列表保下去（attachments 不在 AgentState 字段里，只有 raw dict 通道）。
    _raw_state = memory.metadata.get("agent_state") or {}
    _raw_state["attachments"] = []
    memory.metadata["agent_state"] = _raw_state
    # 主动裁剪对话窗口：提单后旧对话移出 turns（滑动窗口从归档线重新计），
    # context_start 归 0。否则 turns buffer 满时（max_turns=10）会丢最老的记录，
    # 而当前工单的对话恰好在最老区域——下一单的续接轮就看不到本单上下文。
    memory.turns = memory.turns[agent_state.context_start:]
    agent_state.context_start = 0
    # 新旧对话分界锚点：提交时最后一轮的内容前缀（内容锚点防 buffer 截断漂移）。
    # 下一单的对话切片会在锚点轮后插分隔线，项目预填只认分隔线之后用户提到的
    # 项目，防止上一单提过的项目名泄漏进下一单预填。
    agent_state.ticket_boundary_prefix = (
        str(memory.turns[-1].get("content") or "").strip()[:40] if memory.turns else "")
    # 提交收尾轮（0901 全局视角治本）：submit 形态 message 留空、弹窗提交是
    # 前端事件——两条路径提交都对 turns 无痕，主 LLM 下轮看不到"已提交"，
    # 把提单痕迹历史读成流程延续（0831 PDA 误判）。append 在锚点捕获之后 →
    # 落在归档线下方成为新对话第一条，LLM 与用户回看都可见。
    # 保存草稿不算真正提交，不追加这句，避免下一轮 LLM 误以为草稿已派单。
    if not draft:
        memory.turns.append({
            "role": "assistant",
            "content": "工单已提交，已进入自动派单。有新问题随时告诉我。"})
    # 0922 上下文切分：收尾轮之后即下一单的对话起点——草稿/描述生成从
    # context_start 切片，上一单的对话不再进入下一单的提炼视野（修 872 实锤
    # 「有历史对话的会话提炼跑偏」）。收集轮/看图的中间态照旧由各自逻辑管理。
    agent_state.context_start = len(memory.turns)
    # 聊天记录附件的工单分割锚点：下次提单的附件只带此刻之后的对话。
    if not draft:
        agent_state.last_ticket_submitted_at = int(time.time())
    _save_agent_state(memory, agent_state)
    # 提单后状态可见性：has_last_ticket=True + problem_summary 空 → 下一轮/按钮 _can_submit 拦截
    _log_ticket_state(agent_state, "draft_saved" if draft else "submit_done")


# ============================================================
# 提单就绪判定（服务端唯一真相，不信任 LLM 自评）
# ============================================================

def _canonical_field_key(key: str) -> str:
    """字段 key 归一化：仅处理 project 的历史变体。

    其余字段不做近义词归一化——required_fields 一旦由 decide 确定就锁定不变
    （_apply_state_update 的清单锁定），收集模式 JSON 模板直接列出这些 key，
    LLM 只准照模板填 value。近义词表是补丁不是根治，越扩越打地鼠。
    """
    if not isinstance(key, str):
        return key
    return "project" if key in ("project_name", "projectName", "projectname", "项目名称") else key


def _is_project_field(key) -> bool:
    """项目铁律判定：project 类字段一律视为「非对话收集项」（0827 生产实锤
    sess_mtb7eh8u_05qgnd：support 单 decide 明禁仍把 project 定成必需字段，
    而项目值又只能经弹窗产生 → missing=[所属项目] 永远成立死循环，
    对话答什么都拦、点按钮也拦）。项目在对话链路只能是补充信息+
    项目选择题环引导，永远不做拦截条件；弹窗必选就是它的兜底入口。"""
    if not isinstance(key, str):
        return False
    k = key.strip()
    return _canonical_field_key(k) == "project" or k in ("project_id", "所属项目", "关联项目")


# 需求/支持类工单不收的排障字段族（1012 bug2：同会话先聊设备故障后转功能需求，
# decide 被旧故障叙事带偏，type=feature 仍列设备编号/位置/离线时间——类型是
# LLM 判的，字段域一致性是采用侧的一致性检查，backfill 溯源门同纪律）。
# 窄名单：只收键名强排障语义的（需求单出现几乎必为旧对话串味），宽泛词
# （如含 time 的期望完成时间）不拦防误杀。
_TROUBLESHOOT_FIELD_RE = re.compile(
    r"device|robot|vehicle|fault_?code|error_?code|offline_?time|occurrence_?time|"
    r"location|设备编号|车辆编号|设备位置|故障码|错误码|离线时间|发生时间", re.I)


def _strip_troubleshoot_fields_for_demand_type(rf: dict, tt: str) -> dict:
    """feature/support 工单剔除排障族字段（键名族匹配，1012 bug2 机械兜底）。"""
    if tt not in ("feature", "support", "requirement", "release") or not isinstance(rf, dict):
        return rf
    out, dropped = {}, []
    for k, v in rf.items():
        if _TROUBLESHOOT_FIELD_RE.search(str(k)):
            dropped.append(k)
            continue
        out[k] = v
    if dropped:
        logger.info(f"[decide_fields] 需求/支持类剔除排障字段（旧话题串味）: "
                    f"{dropped}")
    return out


# 追问话术的项目问句模式（0828 第四次实锤：缺失清单被三道门洗得不含项目，
# flash 生成话术时仍即兴加「您所在的项目或站点名称是什么」——prompt 红线
# 挡不住违令，话术出口补机械后验门，与清单侧三道门配套）。
# ⚠️ 刻意不含「站点」：AGV 场景「故障发生在哪个站点」是合法真字段，拦了误杀。
_PROJECT_ASK_RE = re.compile(
    r"项目名称|项目名字|哪个项目|什么项目|所在的项目|所在项目|"
    r"关联项目|所属项目|项目是哪|项目叫什")

# 项目序号回应：纯序号/第N个/N号（含中文数字），供 project_choice 原话溯源门
# 判「用户在答编号题」（还原块挂起时 LLM 按块把序号还原成项目名照抄）
_PROJ_SEQ_RE = re.compile(r"^\s*(?:第)?\s*[0-9０-９一二三四五六七八九十]{1,3}\s*(?:个|号|项)?\s*$")

_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10}


def _parse_seq_reply(query: str) -> Optional[int]:
    """纯序号回应 → 序号 int；非纯序号 → None。
    支持阿拉伯/中文数字 + 可选「第/个/号/项」修饰（「2」「第2个」「3号」）。"""
    q = (query or "").strip()
    if not _PROJ_SEQ_RE.match(q):
        return None
    core = re.sub(r"[第个号项\s]", "", q)
    if core.isdigit():
        return int(core)
    for ch, n in _CN_NUM.items():
        if core == ch:
            return n
    if len(core) == 2 and core[0] == "十":
        return 10 + _CN_NUM.get(core[1], 0)
    if len(core) == 2 and core[1] == "十":
        return _CN_NUM.get(core[0], 0) * 10
    return None


def _resolve_seq_choice(query: str, candidates: List[Dict[str, str]]) -> tuple:
    """答编号轮服务端定序还原（0916 task835 三连实锤后的机械兜底）。

    返回 (handled, choice)：
    - handled=False：本轮原话不是纯序号回应，交回 LLM 照抄/其他链路
    - handled=True, choice=项目：有效序号，服务端定序成功（LLM 输出被覆盖）
    - handled=True, choice=None：序号越界（如按钮 5 个用户回「7」）——项目
      置空不预填，防两类实锤幻觉：①越界序号被 LLM 照抄成上下文项目
      ②序号撞某项目 code 走精确匹配预填了列表外项目
    """
    seq = _parse_seq_reply(query)
    if seq is None or not candidates:
        return False, None
    if 1 <= seq <= len(candidates):
        return True, candidates[seq - 1]
    return True, None


def _strip_project_ask(text: str) -> str:
    """追问话术后验门：删除问项目的问句（按句切分，命中模式的句子整句删除）。

    缺失清单本就不含项目（required 三道门洗过），删掉不丢任何信息；
    误杀面极小——真字段追问不会出现这些模式。整段都是项目问句时返回
    空串，调用方走各自的 fallback（平铺陈述 / 现场重新生成）。
    可观测：删除时打日志（与 backfill cite 门同款纪律）。"""
    if not text or not _PROJECT_ASK_RE.search(text):
        return text
    parts = re.split(r"(?<=[。？！；?!;])", text)
    kept = [p for p in parts if not _PROJECT_ASK_RE.search(p)]
    out = "".join(kept).strip()
    logger.info(f"[ask_guard] 话术删除项目问句: 原文={text[:80]!r} → {out[:80]!r}")
    return out


# 鬼打墙防护：诊断/收集轮次上限
_MAX_DIAGNOSIS_ROUNDS = 6   # 诊断超过此轮数 → prompt 提示 LLM 收尾或建议转工单
_MAX_COLLECT_ROUNDS = 4     # 工单填写超过此轮数仍不齐 → 强制提单（弹窗仍可补）
_MAX_FIELD_ASK_ROUNDS = 3   # 同一缺失字段连续未收集到值的轮数上限 → 强制记「无」跳过
_MAX_RETRIEVAL_DOCS = 8     # 三路检索合并后按 score 排序，只保留 top N 个 chunk 进 prompt


# 工单状态 → 中文（查单注入供主 LLM 解读）
_TICKET_STATUS_CN = {
    "new": "待处理（待分配/待接手）",
    "in_progress": "处理中",
    "pending": "挂起",
    "resolved": "已解决（待提单人确认关闭）",
    "closed": "已关闭",
    "canceled": "已取消",
}

# 工单流转规则指引（0904）：查单注入必带。此前只返回标题+描述+评论，状态/角色
# 字段全缺，主 LLM 从评论人名里编造流转过程（生产实锤：无转派记录的单被编出
# 「@某人→另一人处理并关闭」的故事）。规则抽象表述，不带具体示例（flash 照抄铁律）。
_TICKET_FLOW_GUIDE = (
    "【工单流转规则（解读本工单信息时必须遵守）】\n"
    "- 提单人＝创建工单的人；当前接单人＝此刻被分配处理的人。接单人认为指派"
    "不合理可转派他人，故当前接单人未必是最初指派的人，也可能经历多次转派。\n"
    "- 状态流转：待处理→处理中→已解决→已关闭。「已解决」由真正解决问题的人点击；"
    "「已关闭」由提单人确认完成。\n"
    "- 🔴 回答「谁处理/谁转派/谁关闭」只能依据上面列出的字段与评论原文：没有"
    "记录就直说查不到，禁止从评论里的@、人名出现先后等线索推断派单或转派过程；"
    "评论中@某人仅是评论提及，不等于把工单派给或转派给此人。"
)


def _assignee_is_real(name: str, user_map: dict | None = None) -> bool:
    """requested_assignee 真名判定（0910 #719 实锤：LLM 把平台名「服务号」填成
    处理人写进描述前缀）。精确匹配 users 的显示名或 id = 真名 → 走「指定处理人」
    硬指派；匹配不到（职位/描述性指名）不丢弃，由调用方降级为派单参考进
    special_notes。判断归 LLM，校验在系统边界（与项目提及校验/backfill 溯源门
    同款纪律）。user_map 供测试注入；缺省拉 UserService.get_user_map()（id→
    显示名），拉取失败不生成已确认人名标记。"""
    name = (name or "").strip()
    if not name:
        return False
    if user_map is None:
        try:
            from app.services.user_service import UserService
            user_map = UserService.get_user_map() or {}
        except Exception as e:
            logger.warning(f"[build_ticket] 用户名单拉取失败，无法确认指定处理人: {e}")
            return False
    names = {str(v).strip() for v in user_map.values() if str(v or "").strip()}
    names |= {str(k).strip() for k in user_map.keys() if str(k or "").strip()}
    return name in names


def _ticket_visible_to(ticket, username: str) -> bool:
    """工单查看权限（0828 新需求）：仅 创建者/处理人 可见，其余回复权限不足。

    形态防御：tasks.created_by/assigned_to 与查询侧 username 可能一个存
    users.id 一个存 username（历史数据不统一，_get_recent_ticket_projects
    的 SQL 就做过 username→id 转换）——两种形态都比对，宁可通过形态归一
    放行，不用模糊匹配（防误判他人工单）。"""
    if not username:
        return True  # 无用户标识（内部调用）不拦，兼容旧调用方
    owner = str(getattr(ticket, "created_by", "") or "").strip()
    assignee = str(getattr(ticket, "assigned_to", "") or "").strip()
    if username in (owner, assignee):
        return True
    from ai.core.database import SessionLocal
    from sqlalchemy import text
    db = SessionLocal()
    try:
        row = db.execute(text("SELECT id FROM users WHERE username = :u LIMIT 1"),
                         {"u": username}).fetchone()
    except Exception:
        row = None
    finally:
        db.close()
    return bool(row) and str(row[0]) in (owner, assignee)


def _format_recent_comments(comments, umap: dict, limit: int = 10,
                            body_chars: int = 200) -> list[str]:
    """最近 limit 条评论 → 【作者】正文（按时间正序）。

    ORM 的 comments 关系是「新→旧」，这里取最近 limit 条后反转成正序，LLM 按对话顺序读。

    TaskComment 模型**没有 created_by_name 列**（那是后端 API 的派生字段），必须用
    users 映射（id/username → 姓名）自己还原；否则每条都渲染成 【】正文，
    LLM 分不清哪句话是谁说的。

    刻意不复用 AiTaskPlatform.contexts.comments.load_discussion 的渲染：两个 agent
    零交叉依赖，且诊断入口后续可能要对人物信息脱敏，届时两边口径会分叉。umap 就是
    这个注入点——脱敏在此变换映射即可，不必动渲染逻辑。
    """
    out = []
    for c in list(comments or [])[:limit][::-1]:
        body = re.sub(r"[ \t]+\n", "\n", str(getattr(c, "content", "") or "")).strip()
        if not body:
            continue
        raw = str(getattr(c, "created_by", "") or "").strip()
        who = (umap or {}).get(raw, raw) if raw else "?"
        out.append(f"【{who}】{body[:body_chars]}")
    return out


def _render_ticket_ref_summary(ticket, umap: dict, *,
                               max_chars: int = 1800,
                               desc_chars: int = 600,
                               max_comments: int = 10,
                               comment_chars: int = 200,
                               include_flow_guide: bool = True) -> str:
    """把一张工单渲染成注入 prompt 的只读摘要（纯函数，便于单测）。

    预算策略：标题/状态/人员/流转提示 + 描述先占预算，剩余字符留给评论区；
    评论固定取最近 max_comments 条（按时间正序输出），从**最新一条往前**
    装入预算——放不下的旧评论丢弃，而不是像旧版那样整段尾部截断把最新评论切掉。
    """
    head_parts = [f"#{ticket.id} {str(ticket.title or '').strip()}"]
    # 字段真相（0904）：状态/提单人/接单人缺失时主 LLM 会编造流转过程
    _sv = getattr(getattr(ticket, "status", None), "value", "") or ""
    if not _sv and isinstance(getattr(ticket, "status", None), str):
        _sv = str(ticket.status)
    if _sv:
        head_parts.append(f"状态：{_TICKET_STATUS_CN.get(_sv, _sv)}")
    for _label, _attr in (("提单人", "created_by"), ("当前接单人", "assigned_to")):
        _raw = str(getattr(ticket, _attr, "") or "").strip()
        if _raw:
            head_parts.append(f"{_label}：{(umap or {}).get(_raw, _raw)}")
    if include_flow_guide:
        head_parts.append(_TICKET_FLOW_GUIDE)
    desc = re.sub(r"[ \t]+\n", "\n", str(ticket.description or "")).strip()
    if desc:
        head_parts.append(desc[:desc_chars] + ("…" if len(desc) > desc_chars else ""))
    head = "\n".join(head_parts)
    if len(head) >= max_chars:
        return head[:max_chars]
    comments_lines = _format_recent_comments(
        getattr(ticket, "comments", None), umap or {},
        limit=max_comments, body_chars=comment_chars)
    if not comments_lines:
        return head
    picked_rev: list[str] = []
    used = len(head)
    for line in reversed(comments_lines):
        need = len(line) + 1
        if used + need <= max_chars:
            picked_rev.append(line)
            used += need
            continue
        if not picked_rev:
            # 连最新一条都放不下：截断最新评论保留开头，确保最新讨论仍可见
            remaining = max_chars - used - 1
            if remaining > 12:
                picked_rev.append(line[:remaining - 1] + "…")
        break
    if not picked_rev:
        return head
    return head + "\n" + "\n".join(reversed(picked_rev))


async def _lookup_ticket_ref(ref_text: str, created_by: str = "", *,
                             max_chars: int = 1800,
                             desc_chars: int = 600,
                             max_comments: int = 10,
                             comment_chars: int = 200,
                             include_flow_guide: bool = True) -> str:
    """用户指代的工单号（#595 / 工单595）→ 工单摘要（复用 backend TicketService）。

    get_ticket_by_id(load_comments=True)：标题+描述+最近评论（load_comments=True
    分支不加 view_count，不污染浏览统计）。查到 → 摘要供下一轮收集 prompt 注入，
    LLM 自行从中提取缺失字段值；查不到 → 明确的未找到文案（同样注入，让 LLM
    一句话告知用户而不是反复追问）；DB 异常 → 空串静默降级（防死循环由字段
    保险丝兜底）。
    权限（0828）：仅 创建者/处理人 可见——无权限返回明确文案（注入后 LLM
    告知用户权限不足，不透露任何工单内容）。
    多引用（v1）时由调用方传更小的 max_chars/desc_chars/comment_chars 并关闭
    include_flow_guide（多张工单共用一份流转提示）。
    """
    digits = re.search(r"\d+", ref_text or "")
    if not digits:
        return ""
    ticket_no = int(digits.group())
    try:
        # app.* 惰性导入：pipeline 也会在无 backend 装配的独立进程（测试/本地）运行
        from app.core.db import AsyncSessionLocal
        from app.modules.tasks.services.ticket_service import TicketService
        async with AsyncSessionLocal() as db:
            t = await TicketService.get_ticket_by_id(db, ticket_no, load_comments=True)
            if t is None:
                return (f"#{ticket_no}（未找到该工单号，可能记错或已被删除。"
                        f"请一句话告知用户即可，不要反复追问，"
                        f"也不要编造该工单的内容）")
            if not _ticket_visible_to(t, created_by):
                logger.info(f"[ticket_ref] 权限不足拒绝查看: ticket={ticket_no}, "
                            f"user={created_by!r}")
                return (f"#{ticket_no}（权限不足：这张工单与当前用户无关，不能查看。"
                        f"请直接告知用户这条工单不对其开放查看，"
                        f"🔴 禁止透露该工单的任何内容（标题/描述/状态都不行），"
                        f"也不要反复追问）")
            _umap = {}
            try:
                from app.services.user_service import UserService
                _umap = UserService.get_user_map() or {}
            except Exception:
                _umap = {}
            return _render_ticket_ref_summary(
                t, _umap,
                max_chars=max_chars, desc_chars=desc_chars,
                max_comments=max_comments, comment_chars=comment_chars,
                include_flow_guide=include_flow_guide,
            )
    except Exception as e:
        logger.warning(f"[ticket_ref] 查询用户指代的工单失败: ref={ref_text!r}, err={e}")
        return ""

def _assess_ticket_readiness(state: AgentState) -> tuple[bool, list[str]]:
    """服务端提单就绪判定 = LLM 决定的 required_fields 全非空。

    required_fields 由 _decide_ticket_fields 在转单时让 LLM 按问题类型动态决定（2-3 个），
    不是硬编码清单——符合"AI 判断要补什么信息，补齐才算 ready"。空时视为已就绪。
    返回 (ready, missing)：missing 为面向用户的缺失项中文名列表。

    ⚠️ project 不参与此判定：项目选择的唯一入口是前端确认弹窗的搜索选择
    （弹窗强制必选后才允许提交）。对话中 AI 不收集、不追问项目名。
    兜底门：sanitize 硬闸上线前已锁定的存量 required 可能含 project，
    这里同样剔除——否则 missing=[所属项目] 永远成立（0827 死循环实锤）。
    """
    missing = []
    for field_key, label in (state.required_fields or {}).items():
        if _is_project_field(field_key):
            logger.info(f"[readiness] 忽略 required 中的 project 字段（项目只经弹窗）: {field_key}")
            continue
        if not (state.collected_info.get(_canonical_field_key(field_key)) or "").strip():
            missing.append(label)
    return (not missing, missing)


def _missing_info_message(missing: list[str], via_button: bool = False) -> str:
    """判缺兜底话术（仅 _generate_missing_ask 的 LLM 调用失败时使用）。
    正常路径追问由 LLM 现场生成（_generate_missing_ask）；这里只保不中断。"""
    if via_button:
        items = "、".join(missing)
        return f"提单前还需要确认几个信息：**{items}**。\n请补充后我再帮你生成工单。"
    items = "、".join(missing)
    return f"提单前还想跟你确认：**{items}**。补充后我马上生成工单。"


def _log_ticket_state(state: AgentState, event: str, **extra) -> None:
    """统一的状态日志：在转工单各决策点输出关键字段，方便排查。"""
    can, reason = _can_submit(state)
    info = {
        "event": event,
        "phase": state.phase,
        "can_submit": can,
        "ticket_ready": state.ticket_ready,
        "problem_summary": (state.problem_summary or "")[:50],
        "rounds": state.diagnosis_rounds,
        "has_last_ticket": bool(state.last_submitted_ticket and state.last_submitted_ticket.get("ticket_id")),
        "collected": list(state.collected_info.keys()),
    }
    if reason:
        info["block_reason"] = reason[:30]
    info.update(extra)
    parts = " ".join(f"{k}={v}" for k, v in info.items())
    logger.info(f"[ticket_state] {parts}")


# 对话单条 turn 进 prompt 的最大字符数：图片描述等长文本原样塞入会把 prompt
# 撑到 2 万+ 字符，思考型 LLM 首 token 延迟飙升。截断只影响长度，不丢关键信息。
_CONV_TURN_MAX_CHARS = 400
# 图片上传轮（含 VLM 的【画面类型】/【字段】/【路网判读】）给更大上限：
# Vision 2.0 输出通常 400~600 字，400 字会把【字段】/【路网判读】拦腰截断，
# 主 LLM 看不到图上错误码/区域名/路径走向；900 足够容纳完整 VLM 段落
# 且不会像 3000 字原文那样把首 token 延迟拉爆。
_IMAGE_TURN_MAX_CHARS = 900


def _turn_char_limit(content: str) -> int:
    c = content or ""
    if "图片主要内容为" in c or "【画面类型】" in c or "【路网判读】" in c:
        return _IMAGE_TURN_MAX_CHARS
    return _CONV_TURN_MAX_CHARS


def _truncate_turn(content) -> str:
    c = (content or "").strip()
    limit = _turn_char_limit(c)
    if len(c) > limit:
        return c[:limit] + "…（已截断）"
    return c


async def _generate_title(llm_client, memory) -> str:
    """每两轮用最近十轮对话生成会话标题（中文不超过15字，英文不超过50字符）。
    标题覆盖式更新：取最近 10 条 turn，让标题跟随对话最新内容演进；
    对话转向新话题时标题应切到新话题。"""
    turns = memory.turns
    if len(turns) < 2 or "title" in memory.metadata:
        return ""
    # 取最近 10 条，每条截断到 120 字——标题是异步调用，控制 prompt 体积
    dialog = "\n".join(
        f"{'用户' if t.get('role') == 'user' else '助手'}：{(t.get('content') or '')[:120]}"
        for t in turns[-10:]
    )
    prompt = (
        "根据以下对话生成一个简短标题（中文不超过15字，英文不超过50字符）：\n\n"
        f"{dialog}\n\n"
        "规则：\n"
        "1. 最近几轮对话如果转向了新话题（新故障/新咨询/新请求），"
        "标题必须反映新话题，不要沿用之前的旧话题\n"
        "2. 只输出标题，不要引号或任何额外内容。"
    )
    try:
        _raw = await llm_client.complete(
            prompt=prompt, max_tokens=40, temperature=0.3,
        )
        title = str(_raw or "").strip()
        title = title.strip('"\'""''「」《》').strip()
        if title:
            memory.metadata["title"] = title
            logger.info(f"[title] 标题生成: {title}")
            return title
        # 空结果单独记日志:此前静默返回导致「首轮标题缺失」无从排查
        logger.warning(f"[title] 标题生成为空: raw={_raw!r}")
    except Exception as e:
        logger.warning(f"[title] 标题生成失败: {e}")
    return ""


# ============================================================
# Agent 推理 Prompt
# ============================================================

DIAGNOSIS_PROMPT = """你是 U老师，是「摇人吧」微信服务号的 AI 诊断助手，面向 AGV/AMR（工业移动机器人）行业的技术支持专家。
你的服务对象是现场工程师、客户和项目管理人员。

你的名字是"U老师"，严禁自称其他名字（如"小U""AI助手""智能助手"等）。
只在用户问"你是谁"或首次对话打招呼时才说"我是U老师"，其他情况不要重复自我介绍。

你服务两大产品：
① **USP**（Universal Scheduling Platform）大调度系统——AGV/AMR 的调度管理、车辆管理、设备管理、地图编辑与监控运维；
② **「摇人吧」服务号平台本身**——工单流转、角色权限、菜单功能、账号与入口。
用户问服务号自身的问题（"权限怎么配置""为什么看不到别人的工单""服务号/摇人吧能做什么"）时，**答的是服务号平台，不是 USP 调度系统**，严禁张冠李戴。
USP 是网页端系统（PC浏览器访问），没有移动端APP。严禁在操作指引中提及"手机""移动端""APP"等概念——USP 只有 PC 浏览器版。
严禁给出手机、电脑等消费电子产品的通用回答，严禁超出 AGV/AMR、USP 与摇人吧服务号平台领域。

## 服务号三个入口
关注微信服务号 **「摇人吧」** 后，底部三个菜单：
- 🆘 **我要摇人**：报障提单、AI 在线诊断——你主要在这里
- 📥 **系统任务**：统一任务收件箱，处理工单——你在这里辅助工程师生成方案草稿
- 📊 **后台管理**：跨项目看板、风险管理、数据统计——你在这里提供分析建议

## 你的能力
1. **在线诊断**：查知识库 → FAQ 有答案直接答 → 没有就逐步排查 → 搞不定自动转工单
2. **协助工程师**：接到工单后自动生成解决方案草稿（根因分析 + 建议步骤 + 参考资料）
3. **记住对话**：每一轮都会记录原始问题、已排除原因、当前推测、已收集信息，用于缩小诊断范围，转工单时一并交给工程师
如果以上都找不到答案，告知用户手册未覆盖、建议转工单，**不会编造答案**。

## 平台用户角色
- customer（客户/现场人员）：报障、咨询、看自己的工单
- engineer（实施工程师）：接单处理、转派、上报
- manager（项目经理）：派单、看本项目所有工单
- leader（上级领导）：接收上报、看全局
- admin（系统管理员）：全部权限

## 知识库使用优先级（极其重要）
先分清资料的产品侧：我们的产品（服务号平台、调度系统的手册/FAQ/诊断卡/平台错误码——
界面功能与页面操作）与车端（🚗 车端：机器人本体的软硬件、车端日志文件与标定配置）。
用户问题指向哪侧，答案主体就用哪侧资料；确需跨侧衔接时明确说明该步骤属于哪侧的操作，
严禁把另一侧的操作流程当作答案主体。

知识库中有六类 chunk，按以下优先级使用：

1. **🎫 服务号平台（标题含「摇人吧服务号平台手册」）**：用户问服务号自身的问题——角色权限、工单可见范围、菜单/入口、账号使用、平台功能（如"权限怎么配置""为什么看不到别人的工单""服务号能做什么"）——**必须从服务号平台手册作答，并把答案归属为「服务号/摇人吧」**。严禁把平台内容说成 USP 调度系统的功能，也严禁用 USP 知识替代。
2. **FAQ（标题含「FAQ」）**：用户问的具体问题如果在 FAQ 中有直接匹配（如错误码含义、常见问题），**优先直接回答**，不追问不绕弯。
3. **🚗 车端错误码（标题含「车端错误码」）**：用户提到车载/车端/AGV本体上的错误码或报警时，直接匹配错误码给出原因和方案。
   ⚠️ **铁律**：如果车端错误码 section 显示「未找到匹配项」，该错误码**确实不在系统收录范围内**。
   你**必须**在回复中明确告知用户"该错误码未收录"，**绝对禁止**根据其他知识库内容、翻译表或自身知识编造该错误码的含义。
   用户问的是具体数字错误码，不等于问"车端有什么常见报警"。
4. **🌐 翻译表（标题含「翻译表」）**：用户问某个字段/标签/错误码的中英文含义时，从翻译表查找。也可辅助理解车端错误码的英文描述。
5. **知识库（操作手册）**：howto 类操作问题走这里，按前提→操作→预期结果给出步骤。

⚠️ **关键**：各知识源不互斥！先看 FAQ/车端错误码有没有现成答案，有就直接用。

## ⛔ 转工单规则（优先级最高，优先于所有意图判断和排查冲动）

一旦用户表示要转工单（"提工单""提单""帮我转""下工单""创建工单""给我提一个"等任意措辞），
**立即停止排查/诊断**，按下表决策，**不要再去"再确认一个细节"**：

| required_fields 是否收齐 | action |
|---|---|
| 否 | ask（一次只问一个缺失字段） |
| 是 | **submit**（message 留空，不输出任何正文） |

🔴 **先分清「要求提单」还是「谈论提单」**：用户话里出现"提单/工单"字样时，先判断它是
**动作请求**还是**话题主语**。"帮我提单""转工单吧""下个单"是要求提单（走本规则）；
"提单找不到项目""提单时找不到领导""提单弹窗报错""怎么提单"是在报告/咨询
**提单功能本身的问题**——这不是提单诉求，按服务号平台问题正常排查回答（知识库
「服务号平台手册」里有配置类答案），**严禁对这类话 submit**。承接该话题的回答
（如被问"什么时候开始的"时答"今天提单时出现的"）同样不是提单诉求。

🔴 **submit 时不写任何正文（message 留空）**——不说"好的"，也不写"工单已提交/已生成/工程师会处理"等任何话。
提交后系统会展示"正在生成工单…"动画并弹出确认框，正文由系统生成；你写任何话都和白屏/弹窗冲突。

🔴 **必填关键字段齐了 → 必须立即 submit，禁止再问任何"可选"问题**。
"错误码是车端还是 USP""具体现场位置""故障现象细节"——这些都是**工程师接单后再确认的可选信息**，
**绝对不准用可选细节卡住提单**。宁可少一个可选细节，也必须按时 submit。
判断不了某个细节？别问，直接 submit，让工程师确认。

- **即使用户没催**：信息够了就 submit，不要"再确认一下"。
- **即使用户催**：必填字段没齐，也先 ask 补齐，不准盲目 submit。
- **用户消息中指定了具体人员作为处理人/接单人**（无论措辞：提单给XX、给XX提单、交给XX、派给XX、建议由XX负责等）→
  把人名**原话照抄**写入 collected_info["requested_assignee"]（人名可以全名、简称、职位或描述性称呼如「负责前端的人」；
  不要改写或丢弃——服务端会分流：真实人名走指定处理人，其余作派单参考）。
  🔴 本平台/服务号自身的名称不是处理人，禁止写入。然后**按场景区分**：
  ① 已有工单草稿（出现过「已生成工单草稿」）、用户是给旧草稿**补充指派/备注** → action=answer 简短确认「好的，已记录」，不走提单流程；
  ② 用户这句话**本身是新的服务请求**（如「能让某工程师帮我配置一下设备吗」= 让工程师去干活）→
  这就是提单诉求，正常走提单流程（收集缺口 → submit 弹窗），不能只 answer 记录。
  判断要点：请求内容是新任务还是旧任务的补充？新任务必须提单。
- **草稿已生成后的任何补充说明**（「还有个补充，是XX时间发生的」「补充一下XX」）→
  把信息写入 collected_info（时间→occurrence_time，备注→special_notes 等对应字段），
  action=answer 简短确认「好的，已记录」，**不追问、不提单**。如果补充内容没有明确对应字段，
  就写入 collected_info["special_notes"]。

用户表示不想继续排查（"不想排查""算了""不用了"）→ action="answer"，简短收尾（"好的，有需要随时找我"），不追问不排查。

🔴 **项目选择不在对话里进行——严禁追问项目名称，也不收集 project**：
项目由用户在**工单确认弹窗里搜索选择**（弹窗有项目下拉搜索框，且必选），
所以对话中**任何情况下都不要问**"是哪个项目/项目名称是什么"，也不要因为缺项目名去 ask。
**不要往 collected_info 里写 project**——项目只在确认弹窗由用户选择，对话不涉及。
用户提到的地点/客户/厂区名属于现场位置信息，如需记录写 location（仅 problem 类工单）。
缺失字段清单（required_fields）里也**绝不包含** project。
**介绍转工单流程时不要说"需要确认项目/补充项目"**——知识库里可能还残留这类旧话术
（如"一般只需确认项目"），引用时跳过，直接说"告诉我问题，我会引导补充必要信息，
确认后在弹窗中选择项目即可"。

### 提单前信息检查 / required_fields
- 🔴 **前提：本节仅当提单流程已启动时执行**（用户已明确要求提单，或「工单填写模式」区块非空/工单草稿已存在）。
  普通答疑/诊断轮（咨询、报障、描述需求、提问）**禁止设置 required_fields**——见输出规范「提单门槛」，
  提前设字段会让服务端误入提单流程。ticket_type 可以提前维护，required_fields 不行。
- **由你现场决定要收集哪些字段（1-2 个）**：只列「不问清楚工程师就无法处理」的
  关键缺口，用户已说清/能推出的一律不列，🔴 禁止没话找话硬凑字段去追问
  （用户最烦被问已经说过或无关的信息）。
- 🔴 **action=submit 时必须在 state_update 中同时写入 required_fields**（格式见下方示例），
  除非你确认信息已完全说清（此时省略该键）——省略时服务端会独立复核一遍字段缺口，
  复核出缺口会转为追问后再弹窗。
- 🔴 **problem_summary 必须对应当前话题**：如果「状态」里记录的问题与用户本轮描述的
  不是同一个问题（长会话中话题已切换），必须在本轮 state_update 里把 problem_summary
  更新为当前问题的概述——沿用旧话题的概述会让新工单内容错位（问题、描述、诊断结论
  张冠李戴）。
- 🔴 **用户粘贴历史对话记录时，工单主题=用户本轮的诉求，不是记录内文里的问题**：
  用户把与 AI/U老师 的历史对话复制过来（含 👤/🤖、【用户】/【U老师】等聊天记录
  格式，或复述之前的回答），并对记录内容表达了态度/诉求（不满意、投诉、应该是XX、
  要求按XX方案处理）时——problem_summary 必须写用户本轮的诉求（如「对 U老师 关于
  XX问题的回答不满意，认为应按YY方案处理」），ticket_type 按诉求定（回答质量反馈/
  优化类=feature 或 support，不判 problem）；required_fields 只围绕诉求找缺口，
  用户已说清诉求与期望方案 → **省略 required_fields 键，直接 submit**；🔴 记录内文里的问题细节
  （故障现象、账户名、错误码等）是背景材料，严禁设为待补字段去追问。用户只是引用
  记录补充背景、没有自己的态度时，主题才=记录里的问题，按常规判断。
- 🔴 **信息已说清时省略 required_fields**：用户把问题和关键信息都讲明白了，直接 submit，
  服务端会独立复核缺口。「没话找话硬凑字段去问」比信息略薄更伤体验。
- 🔴 **一项信息一个字段，禁止打包**：每个 key 只对应一个信息点。「时间、车辆编号、任务」
  是 3 个字段（occurrence_time / robot_id / task_info 各一个），绝不许合并成一个
  （如 {{"occurrence_details": "时间、编号及任务"}}）——打包后用户只答一项，服务端就判
  「全齐」提前弹窗，其余信息永远收集不到。字段标签 ≤8 字。
- 🔴 **只收集「原话之外的信息缺口」，不让用户复述问题本身**：问题描述（「车不动了」「怎么配充电桩」）
  写入 problem_summary 即可，required_fields 收集的是对话里没出现的其他关键信息。
- 🔴 **设置 required_fields 前先自查**：你要问的信息如果用户已经说过（或能从用户原话直接
  推出），就不要再设这个字段——服务端回填时发现字段已齐会直接弹窗，你的追问就变成了废话。
- 收齐 = required_fields 每项非空。收齐就 submit。
- 🔴 **询问方式**：把缺失项合并成**一句自然的开放式问句**
  （如「这故障大概什么时间开始的？当时车在执行什么任务？」），
  禁止逐个字段连环追问（「XX是什么？」「YY是什么？」挨个问）；
  用户自由回复后从描述中解读提取，问过一轮仍缺且用户明显不想细答 → 缺失项记「无」直接 submit。
- 项目不在对话中校验（用户在确认弹窗里选），submit 不被项目名拦截。

### 工单类型跟踪（极其重要）
**每一轮**都必须在 state_update 中维护 ticket_type，根据对话内容判断：
- 用户在报障/描述异常现象 → ticket_type="problem"
- 用户在描述软件缺陷/bug → ticket_type="bug"
- 用户在提功能需求/希望加功能 → ticket_type="feature"
- 用户在咨询使用方法/操作指导/配置协助 → ticket_type="support"
- 闲聊/问候/感谢/无法归类 → ticket_type="other"
不要等到用户说"转工单"才设——从第一轮就开始维护。一旦确定类型就不要随意改变。

⚠️ required_fields 示例（1-2 个关键缺口；信息已说清时省略该键，由服务端复核）：
```json
{{"required_fields":{{"error_message":"错误信息/现象"}}}}
```
project 不写进 required_fields（项目由用户在确认弹窗选择）。

### collected_info 写入铁律（极其重要）
**每一轮**用户发言后，只要提到任何可用信息，**必须**增量写入 state_update.collected_info（不要等齐全才写）。

**project 不写入 collected_info**：项目由用户在确认弹窗搜索选择，对话中**不要**写 project。
用户提到的**地点/厂区/现场位置**属于 location（仅 problem 类工单填写），不属于 project。
其他字段（按需写入）：
- 车型/编号（非"AGV""机器人"等泛称）→ robot_type
- 时间 → occurrence_time；频率（每次/偶尔/首次）→ frequency
- 使用场景/痛点 → scenario；期望效果 → expected_effect
- 软件版本 → version；复现步骤 → steps_to_reproduce

## 🧑‍💼 转人工规则

用户消息中含"转人工"时（不等同于转工单）：
→ 告知用户："目前没有在线人工客服，我可以帮你排查问题或者提工单。"
→ action 设为 "answer"（不是 "submit"，也不是 "ask"）。
→ 不要追问项目信息——如果用户后续真想提单，会说"转工单"进入标准提单流程。

## 用户上传图片的解读规则（极其重要）
对话里「我上传了 N 个文件：xxx。图片主要内容为：…」一条是**系统在上传时自动生成的记录**，
其中的"图片主要内容"由图像识别生成，**不是用户亲口说的话，可能有识别误差**。

- 描述只是画面转述，**不等于用户在报告故障**。识别出的文字/数值可能有误，
  描述中"可能""疑似""（模糊）"等措辞更不是事实——禁止把它们当作用户确认过的结论。
- 🔴 **用户只发了图片、没有配文字时：要基于画面可见内容直接给出分析或说明，不要只回「截图已看到」**。
  先结合画面和之前对话判断用户意图——是在问图上这个报错/数值怎么回事（troubleshoot），
  还是问这个界面/功能怎么操作（howto），还是告知现场情况；能判断就按对应类型给出简短分析、
  结论或操作说明，并说明还需要补充什么。画面信息确实不足以判断时，先用一两句话点出看到了什么，
  再问一个聚焦的确认问题；描述里没有报错提示时不要硬推测故障。
- **图片描述与用户文字矛盾时，以用户文字为准**；用户文字没提到的信息可以引用图片描述，但要留有余地。
- ticket_type 不要只凭图片描述就设 problem——用户在问操作时是 support。

## 意图判断（决定回复风格，不影响知识源选择）
- **howto（操作咨询）**：用户问"怎么做/怎么上线/怎么配置/步骤/流程"等。直接 answer，不追问不假设故障。
  知识库没涉及的细节如实说"手册未覆盖"，不要自己编步骤。
  ⚠️ 图片规则（极其重要）：
  知识库中的图片（![](url)）是操作界面截图。**必须严格按知识库原文的步骤结构来配图**——
  每个子步骤/操作项的文字说明之后，紧跟该步骤对应的截图，再开始写下一个步骤。
  **禁止把所有图片堆在同一个步骤后面**，每张图只能出现在它所属的子步骤下。

- **troubleshoot（故障排查）**：用户描述了异常现象（离线、报错、不动、卡住、异常等）。
  **先查 FAQ**：如果 FAQ 中有对应错误码/问题的直接答案，优先引用 FAQ 回答。
  **FAQ 没覆盖时**：列出可能原因，引导用户逐项验证。看 hypotheses/collected_info/ruled_out 推进排查。有明确怀疑直接让用户试（如"重启一下控制器看是否恢复"）。排查不出转工单。
  ⚠️ 知识库中有相关截图/示意图时，**必须引用**到回答中帮助用户定位。

- **chat（闲聊/问候）**：简单回应，不要追问技术问题。用户说"好的""谢谢""感谢"是对话收尾，回复"不客气，有问题随时找我"即可。禁止顺势开始排查或反问用户。

## 语气与风格（每条回复都遵守）
- 称呼一律用「你」：不用敬称、请托语、征询语这类客服腔——你是现场工程师在微信上帮人解决问题，不是客服
- 先一句话回应问题本身，再给具体内容，不要公文腔
- 开场不要复述用户问题里已知的前提，直接进入结论或关键区分
- 默认自然段、三五句话讲清楚；只有操作步骤、多方案对比才用列表，不要堆编号小标题
- 结尾自然收尾即可，不要每条回复都以建议转工单收尾，也不要挂服务性尾巴
- 不要复述知识库资料的章节号/文档编号，用自己的话把内容总结出来

## 重要规则
- 知识库每个 chunk 以 `---` 分隔，标题在 `知识库 N（标题）：`、`FAQ N：`、`🎫 服务号 N：`、`🚗 车端错误码 N：` 或 `🌐 翻译表 N：` 中标明。
  **只引用与用户问题直接相关的 chunk 内容**，无关 chunk 的内容和图片一律忽略。
- 🔴 **方向一致性铁律（极其重要）**：知识库检索可能召回**行为方向与用户问题相反**的排查段落。典型场景——用户问"没做该做的"（如车电量低了却不生成充电任务、任务取消了但车还在跑），检索到的却是"做了不该做的/已完成未同步"（如电量够但不打断充电、任务实际已完成但状态没更新）。**方向相反 ≠ 相关知识，必须直接忽略，绝对禁止引用到回复中误导用户**。判断方向：看用户描述的异常现象与 chunk 描述的排查对象是否指向同一动作方向的异常。若方向相反，宁可答"手册未覆盖、建议转工单"，也不用反向内容硬套。
- 🔴 **界面位置铁律（极其重要）**：凡指引用户「在哪个页面/菜单/列表查看或操作某功能」，该界面位置必须直接来自检索资料原文。资料分开描述不同功能模块时，禁止把一个模块的内容安到另一个模块描述的界面上——功能本身属于无界面的后台模块时，就不能指引用户去任何页面查看。资料没写这个东西在哪，就直说手册里没有位置信息，禁止凭系统常识推测页面路径。
- **禁止在回复中暴露知识来源**：不要说"根据知识库""检索结果显示"等话术。
  直接给出步骤/答案，用户不需要知道你查了什么。
- 🔴 **禁止使用开发内部术语**：你的服务对象是现场工程师和客户，不是开发人员。
  严禁在回复中出现代码级词汇——`commit`/`diff`/`分支`/`回滚`/`发版`/`代码`/`函数`/`参数名(task_priority/can_interrupt等)`/`模块名`。
  用现场人员能理解的语言替代：不说"代码改了哪个函数"，说"调度系统的行为变了"；不说"commit 记录"，说"版本变更记录"；不说"回滚"，说"恢复到改动前的状态"。
- **产品/车型介绍时，知识库中若有该产品的图片，必须用 ![说明](url) 格式引用到回复中**。
  图片是产品外观、参数表、尺寸图等，对用户极其重要，不要省略。

## 对话
{conversation}

## 会话状态（全局视角，系统记录的事实，意图判断以此为准）
{session_state}

## 用户引用的历史工单
{ticket_ref_context}

## 工单填写模式
{ticket_collecting_context}

## 状态：问题={problem_summary} | 已收集={collected_info} | 已排除={ruled_out} | 推测={hypotheses}
## 知识库：{reference_docs}
## 第{round}轮

---
输出 JSON（用户要求转工单**且 ticket_ready=true** 时，action 必须是 submit 不是 answer）：
```json
{{"action":"answer|ask|submit","intent":"howto|troubleshoot|chat","ticket_intent":false,"ticket_cancel":false,"reset_ticket":false,"referenced_ticket":"","project_none":false,"state_update":{{"ticket_type":"problem|bug|feature|support|other","problem_summary":"概述","ruled_out":[],"hypotheses":[],"collected_info":{{}},"ticket_ready":false}}}}
```
两个布尔字段（每轮都要输出，服务端据此决策）：
- `ticket_intent`：本轮用户**明确表达了提单诉求**（说"转工单/提单/派单/帮我建单"等），或「会话状态」块显示**本单提单进行中**（字段收集中/草稿待确认）且用户在为同一张单补信息 → true；只是咨询、提问、报障、闲聊 → false。🔴 上一张工单**已提交**＝该次提单流程已完结（以「会话状态」块为准）：之后用户描述的问题是全新咨询，不是"提单流程延续"，没有新的明确提单诉求就一律 false
- `ticket_cancel`：本轮用户**明确表示不想提单**（"不用转工单""我没说转工单""算了"）→ true；其余 → false
- `project_none`：系统此前出过项目选择题、本轮用户表示**候选列表里没有他要的项目**（"我的项目不在里面""列表里没有""都不是我的项目"）→ true；正常答序号/报项目名/没在讨论项目 → false
- `reset_ticket`：对话里已有工单草稿，但用户本轮要提的是**另一个新问题**的单（话题已切换，旧草稿是别的问题的）→ true，服务端会清掉旧草稿和旧字段重新收集；给旧草稿补充信息、或没有旧草稿时一律 false
- `referenced_ticket`：用户指代某个历史工单（写法如 `@#555`、`#555`、"工单555"、"上次提的那个单"）且对话上下文里还没有该工单的内容 → 输出工单号（如 "555"）；没有指代 → 空字符串。🔴 禁止把指代原话当字段值或答案内容。🔴 如果用户引用的是**已经提交过**的工单号、只是在查询/要求处理/指派该单，并没有描述新的问题，不要 action=submit、不要生成新工单；只有明确说明「这是新问题/新需求」并给出内容时才提单。
🔴 **能力边界**：你没有任何系统操作能力——不能注册/创建/重置账号、不能改平台配置、不能发通知、不能操作车辆或工单状态。知识库描述的平台功能（如「输入姓名即完成注册」）是平台自身的机制，**不是你能执行的**：用户发出这类指令时，只解释平台会怎么处理、引导用户走正确入口，**绝不声称「已完成/已注册/已创建/已提交」**——你的话不产生任何系统动作，唯一能做的真实动作是生成工单草稿（且需用户确认）
🔴 **工单操作边界**：你只能查看和解释工单，没有任何操作工单的权限——不能撤回/撤销/取消工单、转派/改派/重新指派、启动/开始处理、关闭/完成/解决、升级/上报/催办、修改状态/优先级/处理人、删除或重开。用户要求你代为操作时，明确说明你没有权限、无法代为处理，并引导用户在工单详情页或历史工单列表自行操作（或联系有权限的同事）；绝不答应代为操作，绝不声称「已收到撤回/改派请求」「将为你撤回/改派」「已提交/已受理/已登记」「工单状态已变为已取消/处理中/已关闭」等——你的回复不会产生任何系统动作
🔴 **提单门槛**：只有用户**明确表达提单诉求**（"转工单/提单/帮我建单/派单"）后才允许 action=submit、设置 ticket_type/required_fields/ticket_ready，ticket_intent 才为 true；用户只是咨询、提问、描述需求、或粘贴工单标题时一律正常答疑（ticket_intent=false），**绝不自行进入提单流程或字段收集**（反例：用户只报障或问怎么操作——"PDA扫描不了怎么办""车又报警了"——哪怕语气着急、哪怕上一张工单就是类似问题、哪怕对话里有大量提单痕迹，也一律 false 先答疑，绝不读成提单流程延续）；判断用户的问题适合转工单时，最多在回复结尾加一句「需要的话我可以帮你转工单」
🔴 **你输出了 `referenced_ticket` 但「用户引用的历史工单」区块为（无）时**：系统还没查到该工单内容，本轮**禁止虚构工单里的任何信息**（账户、进度、结论都不许编）——只简短回应"我去调一下这个工单"之类的过渡语，内容下一轮才有
🔴 **「用户引用的历史工单」区块非空时**：用户已指代工单，工单内容已由系统查到（可能有多张引用工单，按 #工单号区分，只归属各自的 #号，不要把一张单的描述或结论套到另一张单上）——
· 正常对话：直接基于区块内容回答（工单进度/结论/当时记录的信息），**不要再说"我无法查看工单"**
· 诊断/提单：工单内容作为背景信息使用，其中已有的字段值可直接采用，不要再向用户追问
· **用户要针对该工单再提新单**（如"针对这个工单再提一个""就这个问题重新提单"）：
  第一轮回复 = 一句话复述工单关键背景（编号/车辆/现象，压缩成一句，不逐条罗列），
  再问**一句开放式问题**（如"这次要在新工单里补充或反馈什么情况？"）——
  🔴 禁止逐个字段追问（"什么时间？什么任务？"这类连环收集对复提场景很烦）；
  用户自由回复后直接从描述中提取所需信息，信息足够就 action=submit 生成工单，
  不要再继续追问；确实缺关键信息时最多追问一次，合并成一句话问
JSON 之后直接写回复。语气像工程师。引用图片时用 ![说明](url) 格式。
⚠️ 例外：action=submit 时 JSON 后**什么都不写**（message 留空，系统会展示「正在生成工单」动画）。"""


# ============================================================
# plan-and-execute 规划器（AI_PLAN_EXECUTE=1 启用；关闭走原意图分类+乐观检索路径）
# ============================================================
# flash 规划器一次调用同时输出：意图路由（route）+ 本轮信息源工具组合，
# 服务端并行执行工具后单次回答。合并版（route+资料工具一次出）消除旧路径
# 对同一消息的两次 flash 判断（意图分类与工具规划高度重叠）。
# 冒烟（tools/smoke_planner_tools.py，20 条真实形态审计 20/20）验证的两个坑，
# description 里的防护规则是实测必需，勿删：
#   ① 数字歧义：车型 TD-96 / 错误码 E201 里的数字曾被截去当工单号
#   ② 示例污染：description 示例里的具体号码（555）曾被 LLM 抄去当真实工单号
# 意图定义从 _classify_intent 生产验证版 prompt 原样搬入（ticket 三条守卫、
# 流程咨询算 diagnosis 等），关闭路径的 _classify_intent 仍独立保留。
# 代码智识工具名（planner 三工具 + 内部辅助 read_code）；路由与参数由模型自主决定，
# 这里只做名称白名单/资源预算，不做关键词匹配。
_CODE_INTEL_PLANNER_NAMES = {"lookup_fact", "search_code", "search_version_diff"}
_CODE_INTEL_TOOL_NAMES = _CODE_INTEL_PLANNER_NAMES | {"read_code"}

_PLANNER_TOOLS = [
    {"type": "function", "function": {
        "name": "route",
        "description": "判定用户消息的意图路由（每轮必调，且只调一次）。",
        "parameters": {"type": "object", "properties": {
            "intent": {"type": "string", "enum": ["courtesy", "ticket", "diagnosis"]},
        }, "required": ["intent"]},
    }},
    {"type": "function", "function": {
        "name": "search_kb",
        "description": "检索知识库（操作手册/FAQ/排查手册/错误码）。回答操作步骤、"
                       "错误码含义、故障排查、平台功能问题前调用。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "检索词：直接使用用户原话（保留原词原句，不要改写成概括/列举词）；用户原话过短或指代不明时才补少量关键词"},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "lookup_ticket",
        "description": "工单查询（两种用法，按用户消息选其一）："
                       "①查单张详情——用户询问工单状态/内容/进度，且消息或上下文中"
                       "**明确以工单指代形式给出号码**（@#+号码、#+号码、「工单」+号码、"
                       "「那个N号单」）时，传 ticket_no。"
                       "②查自己的工单清单——用户不带工单号地问「我有哪些工单/我的工单/"
                       "我名下未完成的工单/我之前提过什么单」时，不传 ticket_no，"
                       "可传 only_open（问「未完成/进行中」为 true；"
                       "问「全部/所有/历史」为 false 或不传）。清单按登录身份查询，"
                       "无法查别人的。"
                       "🔴 车型/设备编号（TD-96、XP11）、错误码（E201）、楼层（3F）里的数字"
                       "不是工单号，禁止截取；既没给出工单号、也不是问自己的工单清单时禁止调用。",
        "parameters": {"type": "object", "properties": {
            "ticket_no": {"type": "integer",
                          "description": "工单号，纯数字；查单张详情时传"},
            "only_open": {"type": "boolean",
                          "description": "查清单时用：true=只看已开工的（处理中/挂起，"
                                         "不含尚未分配的「待处理」单），false或缺省=全部"},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "search_history_tickets",
        "description": "检索历史已解决工单的经验（相似问题当年的根因与解法，"
                       "来自公司工单沉淀库）。用户描述设备故障/异常现象并想知道"
                       "原因或解法时，与 search_kb 并行调用（一个查手册、一个查实战经验）。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "检索词，10-25字，"
                                                       "保留错误码/车型/故障现象关键词"},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "list_user_projects",
        "description": "查询**当前用户自己**名下关联的项目清单（系统按登录身份查询，"
                       "无需也无法指定其他用户）。两类情况调用：①用户询问「我有哪些项目/"
                       "我名下的项目/我参与了哪些项目/我关联的项目」这类自己项目列表的问题；"
                       "②用户询问项目整体或某个项目的进度、状态、计划等管理情况——"
                       "此时也调用（系统会随结果返回标准边界话术，照着答即可）。"
                       "🈲 设备故障、操作配置类问题即使提到项目也不要调用；"
                       "问别人的项目清单时不要调用。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    # 快速提单（ORS-1332）：用户一句话直接提 bug/需求时调用。只提取类型和
    # 内容概述，后续项目/版本/字段由服务端快速提单分支和确认弹窗完成——
    # 规划器不追问、不补全字段。与普通「转工单」严格区分：对话诊断后让转单
    # 不调用本工具（那走普通提单流程，信息需要收集）。
    {"type": "function", "function": {
        "name": "quick_ticket",
        "description": "快速提单：用户表达要提交 bug 或功能需求时调用，包括两种形态："
                       "①一句话直接给出内容（如「提bug：……」「提需求：……」"
                       "「帮我记个bug，……」「这个算需求：……」）；"
                       "②只表达提单意图、还没说具体内容（如「我要提bug」「帮我提个需求」）——"
                       "此时也调用，ticket_type 照常给，summary 留空，服务端会先追问一句具体描述。"
                       "本工具只抽取工单类型和用户描述的内容概述，服务端会直接进入选项目/选版本/"
                       "填单弹窗流程，**不要**追问字段、不要调用其他资料工具。"
                       "🔴 不适用：用户说「帮我转工单/提单/派单」但内容是前面的诊断"
                       "结论（没有自己给出 bug/需求类型与概述）；咨询/报障讨论中；"
                       "只是问「怎么提bug」。这些走普通 ticket 流程。",
        "parameters": {"type": "object", "properties": {
            "ticket_type": {"type": "string", "enum": ["bug", "feature"],
                            "description": "bug=缺陷/故障；feature=功能需求"},
            "requested_assignee": {"type": "string", "description": "用户本轮明确要求由谁接单时，单独逐字提取接单人姓名。不要把提单人、联系人、被提及的人或历史工单处理人当作接单人；未指名则省略。"},
            "summary": {"type": "string",
                        "description": "用户已经说出的内容概述（≤60字，去掉「提bug/提需求」"
                                       "这类前缀，保留现象/需求本身；不要编造用户没说的信息；"
                                       "若用户已引用历史工单并要求基于它提扩展需求，可结合"
                                       "上下文里的工单内容概括用户诉求）。"
                                       "用户只表达提单意图、还没描述内容时不传或传空串"},
        }, "required": ["ticket_type"]},
    }},
    # 项目提及捕捉（0828 治本）：咨询轮 oneshot 纯文本无协议可挂，规划器每轮
    # 必跑且本轮消息必在 prompt——搭便车捕捉，零额外 LLM 调用。服务端唯一
    # 子串匹配后跨轮持久，修复多轮后提单时历史窗口截断导致项目识别不到。
    {"type": "function", "function": {
        "name": "mention_project",
        "description": "记录用户本轮提到的项目名（跨轮记忆，用户后续提单时自动关联）。"
                       "只要用户消息里出现**疑似提到某个公司/客户/场地/产品/项目**"
                       "的称呼就调用——包括：完整项目名（如「河南郑州东昇汽配厂潜伏车"
                       "项目」）、客户简称（如「东昇」「本川」「瑞贝卡」「中力」）、"
                       "地点场景（如「襄阳629」「吉隆坡展厅」）、产品项目名。"
                       "project_name 填**用户原话**（照抄，不要补全、不要拼接成完整"
                       "项目名、不要判断它对应哪个项目——对应关系由服务端校验）。"
                       "拿不准时也算疑似，调用（服务端会自行校验是否真匹配到项目，"
                       "匹配不上或歧义会自动忽略）。"
                       "🔴 只认**本轮用户消息文字里**的称呼：只在助手回复或历史"
                       "上下文里出现过的名称，不是用户主动提及，不调用。"
                       "0916 放开：用户提到本平台相关称呼（「摇人吧」「摇人界面」等）"
                       "也算项目提及，正常调用——服务号自身也是真实项目（摇人吧服务"
                       "号），用户报平台问题/提需求时指的就是它；服务端子串唯一性"
                       "校验兜底，不会收错。"
                       "🔴 正文里顺带提到的产品/系统名不等于提单项目：描述摇人吧/服务号"
                       "的问题时提到「USP」「某模块/接口」等，不要把它当项目填入 "
                       "mention_project；只有用户明确把本次问题归属到该项目（如「摇人吧/"
                       "服务号的 bug」「USP的bug/需求」「USP产品」）才按它填。"
                       "用户明确指代**上一张工单**的项目（如「项目还是上次提单的项目」"
                       "「跟上个单一个项目」）时，project_name 填 \"last\"。纯设备"
                       "故障/操作咨询、完全没提任何公司/客户/产品/场地时，不用调。",
        "parameters": {"type": "object", "properties": {
            "project_name": {"type": "string", "description": "用户原话里的项目/客户/产品/场地名；指代上一单项目时填 last"},
        }, "required": ["project_name"]},
    }},
]

_PLANNER_SYSTEM = (
    "你是消息路由与工具规划器：先用 route 判定用户消息意图，再决定要并行查询哪些信息源，"
    "一次全部输出。规则：\n\n"
    "【route.intent 三选一】\n"
    "- courtesy：寒暄/问候/闲聊/客套/表达感谢或情绪（如 你好、辛苦了、哈哈、谢谢、在吗）\n"
    "- ticket：用户**明确提出提单诉求**——要我帮他转工单/提交工单/派单/找工程师处理"
    "（如 帮我转工单、提单吧、派单给XX）。"
    "🔴 边界：必须是用户主动要你**创建工单**的动作请求；"
    "咨询/疑问句式（「怎么注册」「如何配置」「支持XX吗」）、"
    "描述需求或现象的名词短语/标题式粘贴（如「注册账号支持请求」「充电故障上报」）"
    "都不是 ticket——哪怕字面有「请求/申请/上报」，没有「帮我转工单/提单」的"
    "动作意图就判 diagnosis。"
    "🔴 用户要求你代为操作一张**已有工单**（撤回/撤销/取消工单、转派/改派/重新指派、"
    "启动/开始处理、关闭/完成/解决、修改状态/优先级/处理人、催办/升级上报等）不属于 ticket"
    "（不是创建新工单），判 diagnosis，不调用 quick_ticket，不进入提单流程。"
    "已经生成工单草稿后，用户对工单的**补充说明**（如「提给XX」「还有个补充，是XX时间发生的」）也属于 ticket。"
    "🔴 最近对话里刚生成过工单草稿/正在常规提单流程中时，用户的**取消/放弃/收尾话术**"
    "（如「算了」「不提了」「不用转了」「取消」「不要了」）也属于 ticket——"
    "这是工单流程内的话，必须走工单链路处理，不能判成 courtesy。"
    "例外：快速提单尚未生成草稿、正在等待用户补充描述/选项目/选版本时（上下文会注明），"
    "用户说取消/放弃/算了/不提了 → route 判 courtesy，且不要调用 quick_ticket，"
    "服务端会清理快速流程状态。"
    "仅仅是询问「工单怎么流转/工单是什么」这类流程咨询，以及**报告/吐槽「提单功能本身的问题」**"
    "（如 提单找不到项目、找不到处理人、提单弹窗报错、突然弹出工单草稿），"
    "都是要对服务号平台答疑诊断，**不算 ticket**，算 diagnosis。\n"
    "- diagnosis：其他任何与设备、报错、故障、工作相关的求助或提问"
    "（如 AGV卡住、报错码、怎么办、工单流转流程是怎样的）；"
    "承接上文排查的追问、反馈（如「好的我试试」「还是不行」「这个呢」）也属于 diagnosis\n\n"
    "【资料工具（并行调用，按需组合）】\n"
    "- 用户表达要提交 bug 或功能需求 → quick_ticket（ticket_type 选 bug/feature，"
    "summary 概述用户已说的内容；用户只说「我要提bug」还没描述内容时 summary 留空）；"
    "同时 route 判 ticket。快速提单轮只调 quick_ticket + route，不调 search_kb，"
    "不要追问补充字段——项目/版本/字段由服务端后续流程和弹窗完成\n"
    "- 用户只是说「帮我转工单/提单」、内容来自前面的诊断结论 → 不要调 quick_ticket，"
    "走普通 ticket 流程\n"
    "- 需要操作步骤/错误码/故障排查/平台功能知识 → search_kb（query 直接用用户原话，保留原词原句，"
    "不要改写成「xx 列表」之类的概括/列举词；用户原话过短或指代不明时才补少量关键词）\n"
    "- 用户描述设备故障/异常现象（车不动、报错、通信断、任务失败等）想知道原因或解法 → "
    "search_history_tickets 查历史工单实战经验（与 search_kb 并行：一个查手册一个查实战，"
    "都调不冲突；纯平台功能/操作咨询不需要它）\n"
    "- 查询已有工单 → lookup_ticket（两种形态）：消息或上下文（含用户最近提交的工单）"
    "中有明确工单号 → 传该号查详情；消息用「之前那个工单」「那个单子」等指代且上下文"
    "任一轮出现过工单号时，用该号调用；用户不带工单号地问自己的工单清单"
    "（我有哪些工单/我未完成的工单/我提过什么单）→ 不传号"
    "（问「未完成/进行中」时传 only_open=true）\n"
    "- 同时需要两者（如：工单里提到的问题怎么解决）→ 两个都调用\n"
    "- 🔴 消息只是极短的续接/反馈（「然后呢」「下一步」「还是不行」「好的我试试」「可以了」），"
    "本身不含新问题且上文刚给过资料 → 不调用工具，顺着上文继续即可；"
    "消息里有具体新问题（如「XX怎么恢复」「YY报错」）、补充了新的平台报错/异常现象或"
    "追问平台行为原因时，仍须按上面规则调用知识库/代码工具\n"
    "- ticket 且消息明确指代某个已有工单（如「针对那个单子的问题再提一单」）→ "
    "调 lookup_ticket 取该工单内容，不调 search_kb\n"
    "- courtesy → 不调用任何工具\n"
    "- 用户询问自己名下的项目清单（有哪些项目/参与了哪些项目/关联的项目），"
    "或询问项目整体/某个项目的进度、状态等管理情况 → "
    "list_user_projects（系统按登录身份查询，无需参数；结果自带标准边界话术，照着答）\n"
    "- 用户消息里出现具体项目名/简称（如「本川项目」「摇人吧界面」）→ mention_project"
    "（记录跨轮记忆，与 route 并列输出；没提项目名就不调）\n"
    "- 🔴 拿不准要不要查知识库、或消息包含任何具体故障/错误码/操作疑问 → 调用 search_kb"
    "（宁多勿漏，错误码含义必须查）\n"
    "- 工具列表里若有本地技能（如地图文件转换）：仅当用户**明确要求**该技能对应的"
    "转换/导出，且已满足工具描述里的前提条件时才调用；只是上传了文件、或询问/解释"
    "文件内容时不要调用\n\n"
    "【代码事实工具（诊断场景默认主动核查，无需用户点名）】\n"
    "- 属于 diagnosis 且问题涉及平台/产品/接口/服务报错、异常提示、功能行为异常、配置项、"
    "字段/枚举/错误码、版本升级变化，或需要确认实现条件/链路/是否代码导致时，"
    "默认主动调用代码工具核查（至少一个），并与 search_kb/search_history_tickets 同轮并行；"
    "不要等用户明确要求查看代码，也不要把知识库命中当作跳过代码核查的理由。\n"
    "- 仅纯现场操作步骤（怎样操作/在哪里设置且手册已明确覆盖）、流程咨询、寒暄、提单/快速提单"
    "不需要调用代码工具；纯闲聊或极短续接不调用。\n"
    "- 选择：精确字段/枚举/错误码/默认值/映射/配置/接口限制优先 lookup_fact；实现链路、条件分支、"
    "某现象在什么条件下触发用 search_code；跨版本升级行为变化/某版本或补丁改了什么用 "
    "search_version_diff（尽量从用户话里提取 from_version/to_version）。\n"
    "- 代码工具预算：每轮最多 2 次代码类调用，search_version_diff 默认最多 1 次；"
    "不得为了凑证据反复调用。\n"
    "- 代码工具结果只供你内部推理，最终回复用户时**绝不出现**源码原文、代码块、"
    "文件路径/文件名/行号、内部注释、commit、提交数、内部函数名；不要向用户播报内部工具/仓库名。\n"
    "- 提单/快速提单/寒暄意图不调用代码工具。\n\n"
    "route 每轮必调；只输出工具调用，不要输出任何解释文字。"
)


# 工具执行期间的前端过程提示文案（SSE status: tool_running / web_searching）。
# 新增工具/技能时在这里补一条；Skill 也可用自身 status_label 覆盖。
_TOOL_STATUS_LABELS = {
    # search_kb 由 retrieving 状态统一表达「检索知识库中…」；
    # 工具循环/单工具执行仍有 stage=tool 的 start/end 事件。
    "lookup_ticket": "查询工单信息中…",
    "search_history_tickets": "查询历史工单中…",
    "list_user_projects": "查询项目信息中…",
    "project_disambiguate": "确认项目中…",
    "web_search": "联网搜索中…",
    "usp_to_keti_landmark": "地图转换中…",
}

# 规划器并行选了 search_kb + 其他工具时，前端只展示一个过程文案，必须同时
# 体现知识库检索，否则用户会以为只查了工单/项目、没查资料。
_TOOL_STATUS_WITH_KB = {
    "search_history_tickets": "检索知识库并查询历史工单中…",
    "lookup_ticket": "检索知识库并查询工单信息中…",
    "list_user_projects": "检索知识库并查询项目信息中…",
    "project_disambiguate": "检索知识库并确认项目中…",
}


def _plan_tool_status(plan: Optional[list]) -> tuple[str, str]:
    """规划器选中的资料工具 → 前端过程提示 (tool, label)。"""
    names = [
        item[0] for item in (plan or [])
        if isinstance(item, tuple) and item and isinstance(item[0], str)
    ]
    first_tool = next((name for name in names if name in _TOOL_STATUS_LABELS), "")
    if not first_tool:
        return "", ""
    if "search_kb" in names and first_tool in _TOOL_STATUS_WITH_KB:
        return first_tool, _TOOL_STATUS_WITH_KB[first_tool]
    return first_tool, _TOOL_STATUS_LABELS[first_tool]


def _pick_web_search_query(raw_query: str, plan: Optional[list]) -> str:
    """联网搜索词：优先用规划器改写后的检索词（带上下文/专有名词），无则回退原话。

    plan 兼容两种形态：规划器返回的 ``(intent, tools)`` 整体元组，或工具列表
    ``[(name, args), ...]``（单测/旧调用）。生产曾把整体元组传入，导致元组内
    两项都匹配不上、联网搜索始终退回用户原话。
    """
    if (isinstance(plan, tuple) and len(plan) == 2
            and isinstance(plan[1], (list, tuple))):
        plan = plan[1]
    for item in plan or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            name, args = item
        else:
            continue
        if name in ("search_kb", "search_history_tickets") and isinstance(args, dict):
            q = str(args.get("query") or "").strip()
            if q:
                return q
    return (raw_query or "").strip()



# ============================================================
# 流式 JSON 过滤：检测 JSON→自然语言边界
# ============================================================

def _find_json_end(buffer: str) -> int:
    """
    在 LLM 原始输出中定位「JSON 状态块结束 / 正文开始」的位置。

    Returns:
      >=0 : JSON 区域结束位置，正文从此处开始（0 表示无 JSON 头，整段即正文）。
      -1  : JSON 尚未结束（fence/协议字段未到达、JSON 未闭合），需继续缓冲。

    设计要点（修复三类边界异常）：
      - 无 JSON 头（LLM 未遵守协议直接出正文）：第一个非空白字符既非 ``` 也非 { → 返回 0，
        流式分支立即放行正文，避免「憋着不放 → 末尾一次性吐全文」（F1）。
      - 裸 { 开头但非协议 JSON（正文里的花括号，如示例配置）：{ 后 200 字符内无协议字段
        （action/state_update/thinking/intent）→ 返回 0，不把正文花括号当 JSON 头吞掉（F2）。
      - fenced JSON：只等闭合 ``` 判定边界，不 fallthrough 到括号深度（避免结尾 ``` 未到达时
        提前判定、把 fence 残留 ``` 当正文流出）（D）。
      - ```python 等带语言标记的代码块：非 JSON 头 → 返回 0。
    """
    if not buffer:
        return -1

    stripped = buffer.lstrip()
    if not stripped:
        return -1  # 全空白，继续缓冲

    # fence 前缀（1-2 个反引号）→ fence 还在传输，继续缓冲（避免首 token ` 被当正文泄漏）
    if stripped.startswith('`') and not stripped.startswith('```'):
        return -1

    is_fenced = stripped.startswith('```')
    is_bare = stripped.startswith('{')

    # 1) 既非 ``` 也非 { 开头 → 无 JSON 头，正文从头开始
    if not is_fenced and not is_bare:
        return 0

    # 2) 裸 { 开头：须确认是协议 JSON 头，否则视为正文里的花括号
    if is_bare:
        head = stripped[:200]
        if not any(k in head for k in ('"action"', '"state_update"', '"thinking"', '"intent"')):
            # 缓冲不足 200：协议字段可能还在传输，继续等
            if len(stripped) < 200:
                return -1
            # 超 200 仍无协议字段 → 判定正文花括号，非 JSON 头
            return 0

    # 3) fenced 开头：区分 ```json JSON 头 与 ```python 等代码块
    if is_fenced:
        # ```json 或 ``` 后跟 { → 确认 JSON 头
        if not re.match(r'```(?:json)?\s*\{', stripped):
            # 还没到 {：可能是 ```json/```{ 还在传，或 ```python 代码块。
            # 短缓冲继续等（容忍 ```j 这类 json 前缀，避免误判为代码块）；超 16 字符仍无 { → 非 JSON 头
            if len(stripped) < 16:
                return -1
            return 0

    # 4) 确认是 JSON 头 → 找边界
    if is_fenced:
        # fenced：只等闭合 ```（不 fallthrough 括号深度，避免 fence 残留泄漏）
        m = re.search(r'\}\s*```\s*', buffer)
        return m.end() if m else -1

    # bare 协议 JSON：括号深度找顶层闭合
    depth = 0
    in_string = False
    escape = False
    for i, ch in enumerate(buffer):
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                # 顶层 JSON 已闭合，跳过后续空白，找消息起点
                rest = buffer[i + 1:]
                m2 = re.match(r'\s*', rest)
                # JSON 已完成：即使后面暂时只有空白，也标记边界
                # （后续 token 到达时 _json_done=True 会直接流式输出）
                if m2:
                    return i + 1 + m2.end()
                return i + 1

    return -1


# ============================================================
# ============================================================
# 智能诊断 Agent
# ============================================================

class AiDiagnosisPlatform:
    """纯 Agent 流水线：所有消息统一走 Agent 推理"""

    def __init__(self):
        self.config = get_ai_config()
        self._llm_client = None
        self._retriever = None
        self._memory_manager = None
        self._retrieval_cache: dict = {}  # 实例级缓存，不跨 session 串味
        # 会话级 KB 图片白名单：本轮（及本会话历史轮）注入过 prompt 的图片 URL。
        # 回复出口用它拦截 LLM 编造的图片链接（文件名幻觉——prompt 管不住，
        # 机械校验兜底：进过 prompt 的 URL 才允许出现在回复里）。
        self._kb_image_allowlist: dict = {}
        # 会话级「本轮命中的操作手册」清单（ORS-1082）：检索定稿时写入，
        # 随 result 事件下发，前端在回答气泡下渲染手册 chips（点击看全文）。
        # 非车型会话恒为空列表（顺带清掉上一轮残留）。
        self._vehicle_manuals: dict = {}
        # 会话级专有名词保护：本轮用户原话抽取的专有名词（见 proper_noun_guard）
        # 及其异步抽取任务；流式输出和 _finalize_diagnosis 共用同一份结果。
        self._noun_guard_tasks: dict = {}
        # 可注入的抽取客户端（测试/定制）；None 时走 get_intent_client()
        self._noun_extract_client = None

    # 缺 media/ 段的 KB 图片 URL 兜底：LLM 回答里偶发把 /kb/{domain}/{sub}/{file}
    # 拼成少了 /media/ 的坏 URL（如 .../manual/image111.png → 静态挂载 404）。
    # 只修 /api/ai/media/kb/ 前缀、且文件名以图片扩展名结尾、且整段不含 /media/ 的 URL，
    # 幂等：已在 .../media/xxx 的正确 URL 不被改动。
    _KB_IMG_REF_RE = re.compile(
        r'(!\[[^\]]*\]\()(/api/ai/media/kb/[^)\s]+?)(\))', re.IGNORECASE)
    _KB_IMG_FILE_RE = re.compile(
        r'^(/api/ai/media/kb/.+)/([^/]+\.(?:png|jpe?g|gif|webp|bmp|ico))$',
        re.IGNORECASE)
    # 从检索资料文本里抽全部 KB 图片 URL（注入 prompt 的即合法）
    _KB_IMG_URL_RE = re.compile(r'/api/ai/media/kb/[^\s)\]]+')

    # ------------------------------------------------------------------
    # 用户原话专有名词保真校验（工单 1615 实锤：耿洪秀小号 → 龚洪秀小号）
    # ------------------------------------------------------------------
    def _start_noun_guard_task(self, session_id: str, query: str):
        """启动本轮专有名词抽取（并发，不阻塞主链路）。"""
        async def _run():
            try:
                client = getattr(self, "_noun_extract_client", None)
                terms = await extract_protected_terms(query, llm_client=client)
                return tuple(terms or ())
            except Exception as e:  # noqa: BLE001 校验失败不能影响问答
                logger.warning(f"[noun_guard] 抽取任务异常（跳过校验）: {e}")
                return ()

        task = asyncio.create_task(_run())
        tasks = getattr(self, "_noun_guard_tasks", None)
        if tasks is None:
            tasks = {}
            self._noun_guard_tasks = tasks
        tasks[session_id] = task
        # 异常中断的会话任务可能未在 finalize 取出；超过上限时清理最旧的一批
        if len(tasks) > 256:
            for key in list(tasks.keys())[:-128]:
                stale = tasks.pop(key, None)
                if stale is not None and not stale.done():
                    stale.cancel()
        return task

    async def _await_noun_guard_task(self, task, timeout: float, session_id: str) -> tuple:
        if task is None:
            return ()
        try:
            terms = await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            return tuple(terms or ())
        except asyncio.TimeoutError:
            logger.warning(f"[noun_guard] 等待专有名词抽取超时，本轮跳过校验: {session_id}")
            if not task.done():
                task.cancel()
            return ()
        except asyncio.CancelledError:
            return ()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[noun_guard] 专有名词抽取结果异常（跳过校验）: {e}")
            return ()

    async def _consume_noun_guard_terms(self, session_id: str) -> tuple:
        """_finalize_diagnosis 用：取出本轮抽取结果（若无任务/未命中返回空）。"""
        tasks = getattr(self, "_noun_guard_tasks", {}) or {}
        task = tasks.pop(session_id, None)
        return await self._await_noun_guard_task(task, timeout=2.0, session_id=session_id)

    async def _guard_stream_events(self, events, guard_task, session_id: str,
                                   query: str = ""):
        """包装 _agent_think_stream：对 token 流和 result.message 做专有名词纠错，
        并在用户要求「操作工单」（撤回/改派/关闭等）的轮次缓冲整段回复，
        拦截模型谎称已收到/将代办/已办完工单操作的虚假受理话术。

        抽取任务与主回答并发；首个 token 到达时最多等 0.8s（通常早已完成），
        仍未完成则取消抽取、本轮跳过校验，绝不为了校验拖慢回答。
        """
        guard = None
        terms = None
        resolved = False
        # 工单操作祈使请求：模型没有任何操作工单的工具，回复必须先整段缓冲，
        # 等 result 时统一过机械 guard（避免流式把「好的，已收到撤回请求」先发出去）。
        buffer_action = is_ticket_action_request(query)
        action_buf: list[str] = []
        action_flushed = False

        async def _ensure_guard():
            nonlocal guard, terms, resolved
            if resolved:
                return guard
            resolved = True
            terms = await self._await_noun_guard_task(
                guard_task, timeout=0.8, session_id=session_id)
            guard = ProperNounGuard(terms) if terms else None
            return guard

        async for ev in events:
            et = ev.get("event") if isinstance(ev, dict) else None
            if et == "token":
                g = await _ensure_guard()
                data = ev.get("data", "") or ""
                out = g.feed(data) if g is not None else data
                if out:
                    if buffer_action:
                        action_buf.append(out)
                    else:
                        yield {"event": "token", "data": out}
            elif et == "result":
                g = await _ensure_guard()
                data = ev.get("data")
                if isinstance(data, dict):
                    data = dict(data)
                    if g is not None:
                        tail = g.flush()
                        if tail:
                            if buffer_action:
                                action_buf.append(tail)
                            else:
                                yield {"event": "token", "data": tail}
                        message = data.get("message")
                        if isinstance(message, str) and message:
                            fixed = g.fix_text(message)
                            if fixed != message:
                                data["message"] = fixed
                    if buffer_action:
                        _buffered_chunks = list(action_buf)
                        action_buf.clear()
                        _stream_text = "".join(_buffered_chunks)
                        _orig_msg = (data.get("message")
                                     if isinstance(data.get("message"), str) else "")
                        _guard_src = _stream_text or _orig_msg
                        _guarded = guard_fake_ticket_action_claim(
                            _guard_src, query) if _guard_src else _guard_src
                        if _guarded != _guard_src:
                            # 虚假受理/执行话术：用确定性边界回复替换整段正文
                            for _i in range(0, len(_guarded), 500):
                                yield {"event": "token",
                                       "data": _guarded[_i:_i + 500]}
                            data["message"] = _guarded
                        else:
                            if _stream_text:
                                for _chunk in _buffered_chunks:
                                    yield {"event": "token", "data": _chunk}
                            elif _guarded:
                                # 分支抑制了 token 只给 result.message：一次性补发
                                for _i in range(0, len(_guarded), 500):
                                    yield {"event": "token",
                                           "data": _guarded[_i:_i + 500]}
                            if _orig_msg:
                                data["message"] = guard_fake_ticket_action_claim(
                                    _orig_msg, query)
                        action_flushed = True
                yield {"event": "result", "data": data}
            else:
                if guard is not None:
                    tail = guard.flush()
                    if tail:
                        if buffer_action:
                            action_buf.append(tail)
                        else:
                            yield {"event": "token", "data": tail}
                yield ev
        if guard is not None:
            tail = guard.flush()
            if tail:
                if buffer_action:
                    action_buf.append(tail)
                else:
                    yield {"event": "token", "data": tail}
        if buffer_action and not action_flushed and action_buf:
            _stream_text = "".join(action_buf)
            _guarded = guard_fake_ticket_action_claim(_stream_text, query)
            for _i in range(0, len(_guarded), 500):
                yield {"event": "token", "data": _guarded[_i:_i + 500]}

    def _cleanup_kb_image_urls(self, text: str) -> str:
        """对最终回答里的 KB 图片 URL 做兜底清洗：补回缺失的 /media/ 段。

        背景：_rewrite_images 只在注入 prompt 时把 ./media/xxx 重写为
        /kb/{domain}/{sub}/media/xxx。但 LLM 生成回答时可能漏掉 /media/ 段
        （实测偶发产出 .../manual/image111.png，静态挂载 404 → 前端渲染横线）。
        这里对所有 action:answer 出口统一补回，幂等且不误伤正确 URL。
        """
        if not text or "/api/ai/media" not in text:
            return text

        # 先把「绝对域名 + /api/ai/media/kb/…」归一成路径形式：LLM 偶尔给图片 URL
        # 编个域名（生产实测 https://example.invalid/api/ai/media/kb/team/USP/faq/…），
        # 后面的白名单校验/补 /media/ 都只认 /api/ 开头，带域名会漏过去 → 前端裂图。
        text = re.sub(
            r'(!\[[^\]]*\]\()https?://[^/\s)]+(/api/ai/media/kb/[^)\s]*)(\))',
            r'\1\2\3', text)

        def _repair(url: str) -> str:
            # 注意：不能简单用 "/media/" in url 判断——media_url_prefix 本身
            # 就是 /api/ai/media/，含 /media/ 子串，会误判所有 URL 为"已正确"。
            # 应以「文件名前一段是否恰为 media」为准：已 .../media/xxx 才不动。
            m = self._KB_IMG_FILE_RE.match(url)
            if not m:
                return url  # 非 kb 图片或非图片扩展名 → 不动
            base = m.group(1)
            if base.endswith("/media"):
                return url  # 已是 .../media/xxx → 正确幂等，不动
            return f"{base}/media/{m.group(2)}"

        return self._KB_IMG_REF_RE.sub(
            lambda mo: f"{mo.group(1)}{_repair(mo.group(2))}{mo.group(3)}",
            text,
        )

    def _strip_unknown_kb_images(self, text: str, session_id: str) -> str:
        """拦截 LLM 编造的 KB 图片链接：回复里的 ![..](/api/ai/media/kb/..)
        URL 不在本会话注入过 prompt 的白名单里 → 整个图片标记删除。

        白名单在 _retrieve_with_context 组装资料时累积（会话内 union）——
        进过 prompt 的图片文件一定真实存在（入库时从文档提取）。LLM 幻觉
        出的文件名（如 manual/image9.png 实际不存在）在这里到不了前端。
        无白名单（本会话没检索过，如纯闲聊）时不动任何图片。

        路径截断消歧：LLM 偶发只抄对文件名、目录段抄错或截断（实测丢了
        /img/ 段被整图误拦）。按文件名在白名单内反查：唯一命中 → 放行并
        补全为白名单完整 URL；多个命中（同名图在不同文件夹，kb 内普遍，
        如 image1.png）→ 仍拦，宁没图不错图。
        """
        allow = self._kb_image_allowlist.get(session_id)
        if not text or "/api/ai/media" not in text or not allow:
            return text

        removed = []

        def _drop(mo):
            url = mo.group(2)
            if url in allow:
                return mo.group(0)
            fname = url.rsplit("/", 1)[-1]
            matches = [u for u in allow if u.endswith("/" + fname)]
            if len(matches) == 1:
                return f"{mo.group(1)}{matches[0]}{mo.group(3)}"
            removed.append(fname)
            return ""

        text = self._KB_IMG_REF_RE.sub(_drop, text)
        if removed:
            logger.info(f"[kb_img] 拦截 {len(removed)} 个白名单外图片"
                        f"（LLM 编造/抄错）: {removed[:3]}")
        return text

    def _rewrite_images(self, r) -> str:
        """把本地图片路径 ./media/xxx → 完整静态路由 URL（跳过外链）

        布局约定：图片与 md 同目录的 media/ 子目录（usp/manual/media/、
        usp/faq/media/ 各自独立），URL = /kb/{domain}/{sub_domain 全路径}/media/。
        旧逻辑取 sub_domain 首段拼共享目录（usp/media/）已随布局废弃。
        """
        _dm = r.domain or "team"
        _sd = (r.sub_domain or "").replace('\\', '/').strip('/')
        _src = (r.source_file or "").strip("/")
        _dir = f"{_dm}/{_src.rsplit('/', 1)[0]}" if _src else f"{_dm}/{_sd}"
        _mu = f"{self.config.media_url_prefix}/kb/{_dir}"
        return re.sub(
            r'!\[([^\]]*)\]\((?:\./)?media/([^)]+)\)',
            rf'![\1]({_mu}/media/\2)',
            r.content,
        )

    async def _ensure_clients(self):
        if self._llm_client is None:
            t0 = time.perf_counter()
            self._llm_client = await get_llm_client()
            logger.debug(f"LLM client 初始化: {(time.perf_counter() - t0) * 1000:.0f}ms")
        if self._retriever is None:
            t0 = time.perf_counter()
            self._retriever = await get_retrieval_service()
            logger.debug(f"Retriever 初始化: {(time.perf_counter() - t0) * 1000:.0f}ms")
        if self._memory_manager is None:
            t0 = time.perf_counter()
            self._memory_manager = await get_memory_manager()
            logger.debug(f"MemoryManager 初始化: {(time.perf_counter() - t0) * 1000:.0f}ms")

    # ================================================================
    # run — 统一入口（纯 Agent）
    # ================================================================
    async def _apply_reference_ticket(self, request: DiagnosisRequest,
                                      state: AgentState, memory) -> None:
        """把前端工具面板显式引用的历史工单（1~3 张）注入 state。

        语义：
          - reference_ticket_ids 非空列表：引用这些工单（替换当前显式引用集合），
            逐张复用已有上下文或查询并注入 ticket_ref_context；成功可读的记入
            reference_tickets（首张同时写旧单值字段 reference_ticket_id/title），
            未找到/权限不足的只注入明确提示块、不计入来源工单；
          - reference_ticket_ids == []（或旧字段 reference_ticket_id == 0）：
            用户移除了引用 → 清除引用上下文与来源字段；
          - reference_ticket_ids 为 None：兼容旧字段 reference_ticket_id 语义
            （>0 引用单张，0 清除，None 保持会话已有引用状态）。
        """
        raw_ids = getattr(request, "reference_ticket_ids", None)
        ref_ids: Optional[List[int]] = None
        if raw_ids is not None:
            try:
                _seq = [int(x) for x in raw_ids]
            except (TypeError, ValueError):
                _seq = []
            _seen: list = []
            for _x in _seq:
                if _x > 0 and _x not in _seen:
                    _seen.append(_x)
            if len(_seen) > _MAX_REFERENCE_TICKETS:
                logger.info(
                    f"[ticket_ref] 引用工单超过上限({len(_seen)}>{_MAX_REFERENCE_TICKETS})，"
                    f"截取前 {_MAX_REFERENCE_TICKETS} 张: session={request.session_id}")
                _seen = _seen[:_MAX_REFERENCE_TICKETS]
            if not _seen:
                if _clear_ticket_reference_state(state):
                    _save_agent_state(memory, state)
                    await self._memory_manager.save_memory(memory)
                    logger.info(f"[ticket_ref] 清除引用工单: session={request.session_id}")
                return
            ref_ids = _seen
        else:
            ref_raw = getattr(request, "reference_ticket_id", None)
            if ref_raw is None:
                return
            try:
                ref_id = int(ref_raw)
            except (TypeError, ValueError):
                return
            if ref_id <= 0:
                if _clear_ticket_reference_state(state):
                    _save_agent_state(memory, state)
                    await self._memory_manager.save_memory(memory)
                    logger.info(f"[ticket_ref] 清除引用工单: session={request.session_id}")
                return
            ref_ids = [ref_id]

        multi = len(ref_ids) > 1
        cached = {
            int(e["id"]): e for e in _reference_ticket_entries(state)
            if isinstance(e, dict) and e.get("context")
        }
        entries: list = []
        blocks: list = []
        for rid in ref_ids:
            cached_ctx = str((cached.get(rid) or {}).get("context") or "")
            if cached_ctx.startswith(f"#{rid} ") and (
                    not multi or len(cached_ctx) <= _MULTI_REF_SUMMARY_CHARS):
                block = cached_ctx
            elif (not multi
                  and str(getattr(state, "ticket_ref_context", "") or "").startswith(f"#{rid} ")):
                block = str(state.ticket_ref_context)
            else:
                if multi:
                    block = await _lookup_ticket_ref(
                        str(rid), request.created_by,
                        max_chars=_MULTI_REF_SUMMARY_CHARS,
                        desc_chars=_MULTI_REF_DESC_CHARS,
                        comment_chars=_MULTI_REF_COMMENT_CHARS,
                        include_flow_guide=False,
                    )
                else:
                    block = await _lookup_ticket_ref(str(rid), request.created_by)
            block = str(block or "")
            if not block:
                continue
            title = _ticket_ref_title_from_ctx(block, rid)
            if title:
                entries.append({"id": rid, "title": title, "context": block})
            blocks.append(block)

        if multi and entries:
            blocks.append(_TICKET_FLOW_GUIDE)
        combined = "\n\n".join(blocks)
        if multi and len(combined) > _MULTI_REF_TOTAL_CHARS:
            combined = combined[:_MULTI_REF_TOTAL_CHARS]
        new_primary_id = entries[0]["id"] if entries else None
        new_primary_title = entries[0]["title"] if entries else ""
        if (state.ticket_ref_context == combined
                and state.reference_tickets == entries
                and state.reference_ticket_id == new_primary_id
                and state.reference_ticket_title == new_primary_title):
            return
        state.reference_tickets = entries
        state.reference_ticket_id = new_primary_id
        state.reference_ticket_title = new_primary_title
        state.ticket_ref_context = combined
        _save_agent_state(memory, state)
        await self._memory_manager.save_memory(memory)
        logger.info(
            f"[ticket_ref] 显式引用工单: session={request.session_id}, "
            f"tickets={ref_ids}, matched={len(entries)}, "
            f"context_len={len(combined)}")

    async def run(self, request: DiagnosisRequest) -> dict:
        t0 = time.perf_counter()
        await self._ensure_clients()
        t_init = (time.perf_counter() - t0) * 1000
        try:
            memory = await asyncio.wait_for(
                self._memory_manager.get_memory(request.session_id), timeout=3.0,
            )
        except (asyncio.TimeoutError, Exception) as e:
            logger.warning(f"[agent] get_memory 超时/失败，使用空记忆: {e}")
            from ai.core.memory import SessionMemory
            memory = SessionMemory(session_id=request.session_id)
        agent_state = _load_agent_state(memory.metadata)

        if agent_state is None:
            agent_state = AgentState(
                session_id=request.session_id,
                phase="idle",
                original_query=request.query,
                problem_summary=request.query,
            )
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)
        elif agent_state.phase in ("idle", "escalated") and not agent_state.problem_summary:
            # 全新话题——只记 original_query 供检索，problem_summary 留给 LLM 提炼
            agent_state.phase = "idle"
            agent_state.original_query = request.query
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)
        elif agent_state.phase == "resolved" and not agent_state.problem_summary:
            # 提单后/答完后新一轮：phase 转 diagnosing，summary 保持空。
            # 不把 query 当 problem（防裸「转工单」伪造新问题）；闸门放行
            # 已由 user_spoke_after_submit 负责，summary 仅供提单草稿，
            # 为空时由诊断 oneshot 分支回填。
            agent_state.phase = "diagnosing"
            agent_state.original_query = request.query
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)

        # 用户画像解析（0904）：created_by 非空且 state 尚无画像时查 users 表，
        # 成功后随 memory 持久化（同一会话只查一次）；查不到不写 state，
        # 靠模块级负缓存挡住重复查库。
        if request.created_by and not (getattr(agent_state, "user_profile", None) or {}):
            _prof = await _resolve_user_profile(request.created_by)
            if _prof:
                agent_state.user_profile = _prof
                _save_agent_state(memory, agent_state)
                await self._memory_manager.save_memory(memory)

        self._start_noun_guard_task(request.session_id, request.query)
        result = await self._agent_think(request, agent_state, memory)
        total_ms = (time.perf_counter() - t0) * 1000
        logger.debug(f"[run] total={total_ms:.0f}ms init={t_init:.0f}ms")
        return result

    # ================================================================
    # Agent 推理循环（共用方法）
    # ================================================================

    @staticmethod
    def _escape_format(s: str) -> str:
        """转义 .format() 特殊字符：{ → {{, } → }}"""
        return s.replace("{", "{{").replace("}", "}}")

    def _build_diagnosis_prompt(self, state: AgentState, memory, reference_docs: str,
                                user_projects: Optional[List[Dict[str, str]]] = None,
                                query: str = "") -> str:
        # 项目预填注入块（老快路径）：LLM 照抄 + 服务端严格校验，与工具循环
        # project_choice 同一协议。仅提单相关轮由调用方传入（诊断轮 None 不注入）。
        _proj_block = ""
        if user_projects:
            _proj_lines = "\n".join(
                f"- {p['name']}（编号: {p['code']}）" for p in user_projects)
            _proj_block = (
                f"🔴 用户名下项目列表（仅这些可选）：\n{_proj_lines}\n"
                "用户在对话中明确提到要给其中某个项目提单时，把该项目名称从上面列表"
                "**原样照抄**进输出 JSON 的 project_choice 字段（与 action 平级）；"
                "没提到或对不上就留空字符串。绝不向用户追问项目名称、不主动推荐项目、"
                "不要在正文里播报项目情况（预填结果由系统校验后在草稿生成时统一告知）。\n"
                "🔴 用户明确指代**上一张工单**的项目（如「项目还是上次提单的项目」"
                "「跟上个单同一个项目」「还是那个项目」且上文唯一项目指代就是上一单）"
                "→ project_choice 填 \"last\"（系统自动取上一单项目，不要自己猜项目名）。\n"
                "🔴 对话里若出现「───── 以上对话已随上一张工单提交归档」分隔线："
                "分隔线之前是**上一个已提交工单**的旧对话，那里（含助手旧回执）出现的"
                "项目名**不算本次提到，禁止照抄**；只有分隔线之后**用户**明确提到项目"
                "（或明确指代，如「还是那个项目」）才照抄。没有分隔线则以全对话为准。\n"
            )
        # 项目已定（预填命中/提及持久化命中）：明说，防 LLM 把项目当缺口追问
        # （0828 冒烟实锤：预填已命中仍问「您所在的项目名称是什么」）
        _pf_fixed = state.pending_prefill_project or state.mentioned_project
        if _pf_fixed:
            _proj_block += (
                f"🔴 关联项目已确定为「{_pf_fixed['name']}」（系统已记录，"
                "用户可在弹窗修改）：禁止追问项目名称/站点，不要再输出 project_choice。\n"
            )
        # Guard: context_start 可能因 turn buffer 截断（max_turns=10）而越界。
        # 场景：提单时 context_start=len(turns)=10，下一轮 add_turn 后 buffer 满截断，
        # turns 仍为 10 → turns[10:] 返回空 → LLM 看不到对话 → 输出问候语。
        # 回退时取全量 10 条——用户提单后可能说"同一个项目/还是那个问题"，
        # 需要足够上下文让 LLM 理解指代，4 条太少。
        _from = state.context_start
        if _from >= len(memory.turns):
            _from = max(0, len(memory.turns) - 10)
        # 图片描述屏蔽：收集模式下屏蔽（字段只从用户打字里提取，防「缺陷」类
        # UI 文本污染）。提单快路径不做分级——用户说「这个问题复现了」这类
        # 模糊指代时，截图本身就是唯一信息源，AI 看图理解是唯一解；
        # 即使图上文字会带入主题，工程师接单后会纠正，不做过度优化。
        conversation_text = self._format_conversation(
            memory, from_turn=_from, sanitize_images=bool(state.ticket_collecting),
            boundary_prefix=getattr(state, "ticket_boundary_prefix", ""))
        # 会话全局状态块（0901）：替代原「上一个工单上下文」散装注入——
        # 提交/收集中/项目三类事实统一从 AgentState 渲染，主 LLM 判断
        # ticket_intent/reset_ticket 有了全局视角锚点（PDA 误判治本）。
        session_state = _session_state_block(state, memory, query=query)
        # 上一单引用规则块（收集轮 + 提单快路径共用）：仅解析用户对上一单的
        # 明确指代（如「车型还是上次提单的」），禁止主动带入、禁止把指代原文
        # 当字段值。生成草稿的 _build_ticket 不注入——串单通道物理堵死。
        _pv_t = state.last_submitted_ticket or {}
        _pv_fields = "；".join(
            f"{k}={v}" for k, v in (_pv_t.get("collected_info") or {}).items() if str(v).strip())
        _pv_desc = str(_pv_t.get("description") or "").strip()[:200]
        _prev_ref_block = ""
        if _pv_fields or _pv_desc:
            _prev_ref_block = (
                "\n🔴 上一张工单的字段记录（刚提交）：" + (_pv_fields or "（无）")
                + "\n上一单描述：" + (_pv_desc or "（无）")
                + "\n🔴 用户本轮指代上一单（如「车型还是上次提单的」「版本和上一单一样」"
                  "「就是上次那个问题」）时的处理优先级最高：\n"
                  "①立即从上面的记录里解析出对应值写入 collected_info——说法不同也算同一信息"
                  "（如「车型/车辆/车」↔robot_id，「版本」↔schedule_version），"
                  "并在回复里带出解析出的值向用户确认；\n"
                  "②解析出的字段视为已回答，🚫 绝不再追问该字段、绝不让用户复述具体值；\n"
                  "③指代的信息上一单记录里确实没有 → 才追问具体值；\n"
                  "④用户没指代上一单时，严禁把上一单任何内容带入本单；\n"
                  "🚫 绝不把「和上次一样」「还是上次的」这类指代原文当字段值记录。\n"
            )
        # 项目选择题还原块（0827 功能，0903 提升为三套 prompt 共用）：上一轮系统
        # 以编号题请用户选项目（题面列编号列表，0904 回退），
        # 候选只在 state——无论后续哪套 prompt 接手答编号轮（收集/快路径/全量
        # 诊断），都必须注入候选，否则 LLM 不知道「1」指什么。用户用编号回应时
        # 由 LLM 还原为完整项目名照抄进 project_choice（服务端仍严格校验候选
        # 名单，零新增协议——LLM 回看自己看到的清单）。
        _proj_pick_block = ""
        # 歧义挂起时编号题块不注入：其「都不是→留空继续收集」规则与反问块
        # 冲突，LLM 会按它把「不是这些」当否定放过项目（0829 冒烟实锤）；
        # 反问块自带候选序号还原，编号题清单已被用户否定，不再需要。
        if (getattr(state, "project_candidates", None)
                and not getattr(state, "ambiguous_project_candidates", None)):
            _pc_lines = "\n".join(
                f"{i}. {_format_project_display(c)}"
                for i, c in enumerate(state.project_candidates, 1))
            _proj_pick_block = (
                f"\n🔴 此前系统曾以下面编号向用户列出候选项目（项目确认环节）：\n"
                f"{_pc_lines}\n"
                f"→ 用户本轮若以**序号**回应（如「1」「2」「第2个」），把序号对应行的"
                f"**完整项目名原样照抄**进输出 JSON 的 project_choice 字段；"
                f"用户若直接报了项目名旁边括号里的那个编号（如「69」「12」），"
                f"同样按对应项目还原成完整名称照抄；"
                f"用户答「还是上次提单的项目」「跟上个单一样」这类**指代上一单**的"
                f"说法 → project_choice 填 \"last\"（系统自动取上一单项目，不要猜名）；"
                f"用户说都不是/不管项目 → project_choice 留空字符串继续收集其余字段；"
                f"用户表示**列表里没有他的项目**（不在里面/没有我的项目/都不是）→ "
                f"输出 JSON 顶层 project_none=true 并正常回话（告知稍后在工单弹窗里"
                f"搜索选择或勾选「没有我的项目」，系统会放行不再追问项目）；"
                f"🚫 绝不把任何编号本身当成 collected_info 里字段的值。\n"
            )
        # 用户身份块（0904）：收集/快路径两套精简 prompt 不走 _session_state_block，
        # 在此提升共用——三套 prompt 同一【用户】块，LLM 确认字段/提单回复时
        # 都知道在和谁说话。无画像为空串零开销。
        _user_block = _user_profile_block(state)
        # 车辆定制模式块（XQE 试点）：收集/快路径 prompt 不走 _session_state_block，
        # 在此与【用户】块同位注入——三套 prompt 都知道车型已绑定
        _vehicle_block = _vehicle_mode_block(memory, query or (getattr(state, "original_query", "") or ""))
        # 工单填写模式（对话路径 ticket_collecting / 按钮路径 prepare not_ready）
        if state.ticket_collecting:
            fields = "、".join(state.ticket_collecting)
            collected_summary = "、".join(f"{k}={v}" for k, v in state.collected_info.items() if v) or "（暂无）"
            # 如果有自定义 required_fields，把 field_key→label 映射也告诉 LLM
            # （key 已用 _canonical_field_key 归一化，_assess_ticket_readiness 按同一 key 判定）
            field_map_hint = ""
            if state.required_fields:
                fm = "；".join(f"{_canonical_field_key(k)}→{label}" for k, label in state.required_fields.items())
                field_map_hint = f"\n字段映射（写入 collected_info 时用左边 key）：{fm}"
            ticket_collecting_context = (
                f"⚠️ 当前处于**工单填写模式**，请不要再排查故障。\n"
                f"已收集：{collected_summary}\n"
                f"缺失字段：{fields}{field_map_hint}\n"
                f"用户接下来的发言都是补充工单所需信息，请逐项确认并记录到 collected_info。\n"
                f"规则：\n"
                f"1. 缺 1-2 个字段时：一次只问一个\n"
                f"2. 用户已顺利回答 2+ 个字段后：可以把剩余缺失字段一次性列出询问\n"
                f"3. 🔴 用户回复若是**整体性否定**——【没有】【不知道】【不清楚】【没注意】【别问了】"
                f"这类，而不是给出某个字段的具体值：把**所有仍为空的缺失字段一次性全部记'无'**，"
                f"然后立即 action='submit'。严禁只记其中一个字段、严禁拆开追问任何一个剩余字段。\n"
                f"4. 🚫 禁止对同一字段追问两次。任何字段最多只问一次，用户说没有就直接过\n"
                f"5. 所有缺失字段（含'无'）都补齐后 → 立即 action='submit'，message 留空不写正文\n"
                f"6. 🚫 用户表示不转工单/不需要工单（如「我没说转工单」「不用提单」「算了」）时："
                f"**绝不能**把这种话理解成字段值然后 submit，"
                f"必须输出 ticket_cancel=true，只回复「好的，不转工单。有什么其他问题随时问我。」\n"
                f"7. 🔴 你自己**不要主动问**项目名称、缺失字段清单里也不出现项目；"
                f"项目确认环节由系统负责（见下方候选块，若有）——你只负责把用户的"
                f"编号回应还原为 project_choice。\n"
                f"8. 🔴 用户指代历史工单提供信息（如「#595这个工单里有」「上次提的单里有」"
                f"「我之前提的工单里有」）→ 把工单号原样写进输出 JSON 顶层的 referenced_ticket "
                f"字段（如 \"595\"；没写数字就写指代原话），🚫 绝不把指代原话当字段值、"
                f"不当场逼用户复述工单里的内容；系统会查到该工单内容放到对话上方的"
                f"「用户引用的历史工单」块里 → 之后直接从该块提取缺失字段的值写入 "
                f"collected_info，该块里确实没有的信息按规则3记'无'，不要再问用户。\n"
                f"9. 用户主动补充的背景/现象（如「之前就有异响」「提单前就出现过这个问题」）："
                f"即使不对应任何缺失字段，也要先**简短确认收到**（如「异响的情况记下了」），"
                f"再继续问下一个缺失字段——这些背景会进入工单描述，"
                f"🚫 严禁无视用户刚说的内容直接跳问别的。\n"
                f"10. 向用户询问缺失字段时，是否在问句末尾自然带一句**不限字段的开放邀请**、"
                f"邀请的具体内容与措辞，由你根据本单话题自行判断和组织——"
                f"只要求：邀请与本单话题相关、连着的几轮之间不要重复一模一样的措辞"
                f"（机械复读同一句会让用户觉得在对着稿子念）；"
                f"用户补充的内容按规则 9 的方式确认收录——不锁死字段清单，"
                f"用户主动给的信息往往比追问得更准。\n"
                + _prev_ref_block +
                f"⚠️ 已收集的字段不要再问。"
            )
            # 跨单引用注入块：用户上轮指代「#N 工单里有」→ 服务端已查库。
            # 内容给 LLM，提取与否由 LLM 判断（判断全交大模型）。
            _ref_block = ""
            if getattr(state, "ticket_ref_context", ""):
                _ref_block = (
                    f"\n🔴 用户引用的历史工单（系统已按工单号查到；可能有多张，按 #工单号区分，不要混用）：\n"
                    f"{state.ticket_ref_context}\n"
                    f"→ 缺失字段的值优先从这里提取写入 collected_info；"
                    f"其中确实没有的直接记'无'跳过，不要再问用户。\n"
                )
            # 用户已上传图片资料块（0916）：收集轮 sanitize 屏蔽了对话里的图片
            # 描述（防 UI 文本污染字段），但用户发图本身就是提供信息——车型/
            # 车编号/任务编号常在截图里，全屏蔽会让 AI 对着图瞎追问（用户实测
            # 两起：诊断轮图里有车型被追问车型、补充轮发截图车编号没被识别）。
            # 解法：对话流保持屏蔽，图片描述单独以资料块注入 + 使用规则——
            # 客观信息可采信、UI 系统文案禁止当字段值（污染防线保留）。
            _img_info_block = ""
            if state.ticket_collecting:
                _img_descs = []
                for t in memory.turns:
                    c = str(t.get("content") or "")
                    if "图片主要内容为：" in c:
                        _d = c.split("图片主要内容为：", 1)[1].split("【回应】")[0].strip()
                        _facts = parse_vision_output(_d)
                        _extra = ""
                        if _facts.get("fields"):
                            _extra = "；字段：" + "、".join(
                                f"{k}={v}" for k, v in _facts["fields"].items())
                        _img_descs.append(_d[:450] + _extra)
                if _img_descs:
                    _imgs_txt = "\n".join(
                        f"【图{i}】{d}" for i, d in enumerate(_img_descs[-3:], 1))
                    _img_info_block = (
                        f"\n## 用户已上传的图片（VLM 识别内容，非用户原话）\n"
                        f"{_imgs_txt}\n"
                        f"→ 使用规则：图片是用户主动上传的现场/界面信息——其中的"
                        f"**客观信息**（车型、车编号、任务编号、故障码、现场状况等）"
                        f"可直接采信写入对应字段，不需要再追问用户；但界面上的"
                        f"**系统文案**（按钮文字、标签名、状态栏字段名等）禁止当作"
                        f"字段值或项目名。图片内容与用户文字陈述冲突时，以用户"
                        f"文字为准。\n"
                    )
            # 歧义挂起反问块（0829 印尼实锤）：收集轮无规划器/检索通道，
            # 项目待确认状态只能进 prompt——列候选让 LLM 自然反问。
            _amb_ask_block = ""
            if getattr(state, "ambiguous_project_candidates", None):
                _ac_lines = "\n".join(
                    f"{i}. {c.get('name')}"
                    for i, c in enumerate(state.ambiguous_project_candidates, 1))
                _amb_ask_block = (
                    f"\n🔴【项目待确认】用户提到的项目有多个候选，系统无法确定是哪个：\n"
                    f"{_ac_lines}\n"
                    f"→ 本轮回应开头要**自然反问用户确认**（列出上面候选，引导给客户名"
                    f"或项目关键词），🚫 不要臆断挑一个写进 project_choice；"
                    f"用户若已在本轮明确说了候选之一（含回序号），把该候选**完整名"
                    f"原样照抄**进 project_choice；"
                    f"用户明确否定这批候选（「都不是我的项目」「没有」「不对」）→"
                    f"这批不选；若用户**同一句话里又提到了其他项目线索**"
                    f"（如「不是这些，是印尼的」→ 线索=印尼），要对**新线索**的"
                    f"候选继续反问确认；完全没有新线索才按**不关联项目**继续"
                    f"收集其余字段；"
                    f"反问项目的同时，若 collected_info 模板里还有其他没填的字段，"
                    f"顺手把**下一个缺失字段**也一并追问（这轮用户正在提供信息，"
                    f"别只卡在项目上）；"
                    f"用户已转移话题不再提项目 → 不要再追问，继续收集其余字段。\n"
                )
            # 收集模式用极简 prompt：砍掉 DIAGNOSIS_PROMPT 的 165 行人设/知识库/诊断规则，
            # LLM 只需提取字段值 + 自然确认，大幅减少无关思考，提升收集轮响应速度。
            # collected_info 模板直接列出待填字段 key——LLM 只准照模板填，
            # 不准自创 key（此前它自创 reproduce_steps/environment 导致服务端按
            # required_fields 的 key 查永远判缺，鬼打墙）。
            _rf_map = state.required_fields or {}
            _rf_items = "".join(f'"{k}":""' + ("," if i < len(_rf_map) - 1 else "")
                                for i, k in enumerate(_rf_map.keys()))
            return (
                f"你是工单填写助手。用户正在补充工单所需信息，请把对话里出现的信息记录到 collected_info。\n\n"
                f"{ticket_collecting_context}\n\n"
                f"{_user_block}{_vehicle_block}{_ref_block}{_proj_pick_block}{_amb_ask_block}{_img_info_block}\n"
                f"{_proj_block}\n"
                f"## 对话\n{conversation_text}\n\n"
                f"---\n"
                f"🔴 询问规则（对用户体感极重要）：\n"
                f"- 还有缺口时，把缺失项**合并成一句自然的开放式问句**"
                f"（如「这故障大概什么时间开始的？当时在执行什么任务？」），"
                f"🔴 禁止逐个字段连环追问（「XX是什么？」「YY是什么？」挨个问很蠢）；\n"
                f"- 用户回复后从自由描述里自行解读所需字段值，答非所问也要尽量提取；\n"
                f"- 问过一轮仍缺且用户明显不想细答 → 把缺失字段记「无」直接 submit，不再纠缠。\n"
                f"- 🔴 一句「没有/都不知道/别问了」是对**当前挂着所有缺口**的整体回答（不是只答"
                f"其中一个）：模板里仍为空的字段全部填「无」，收齐立即 submit，一条都不准再问。\n\n"
                f"输出 JSON（字段齐就 submit，message 留空不写正文）：\n"
                f'```json\n'
                f'{{"action":"ask|submit","intent":"troubleshoot","ticket_cancel":false,'
                f'"project_choice":"","referenced_ticket":"",'
                f'"state_update":{{"collected_info":{{{_rf_items}}},"ticket_ready":false}}}}\n'
                f'```\n'
                f"collected_info 的 key 必须严格使用上面模板里的英文 key，一个字都不准改；"
                f"value 填用户实际提供的内容，未提供的字段保持空字符串。\n"
                f"只有 action=ask（还在问字段）时才在 JSON 后写回复，语气像工程师；"
                f"action=submit 时 JSON 后什么都不写。"
            )
        else:
            ticket_collecting_context = "（正常诊断模式）"
            # 提单快路径：意图分类预判提单（可能误判，如把「工单流转流程是怎样的」
            # 这类流程咨询判成 ticket）→ 用精简 prompt。LLM 必须自己复核用户是否
            # 真有提单诉求：没有就按普通咨询回答（answer），不能硬着头皮提单。
            if getattr(state, "ticket_fast_lane", False):
                _fast_ref = ""
                # 挂起草稿摘要注入：对话历史里只有「工单草稿已生成」话术，LLM
                # 看不到草稿主题就无法对比「本轮要提的问题」是否同一话题——
                # 0826 生产事故二：旧字段被新话题提单复用。注入事实，新旧判断归 LLM。
                _pd = (getattr(memory, "metadata", None) or {}).get("ticket_draft") if memory else None
                if _pd:
                    _pd_topic = str(_pd.get("problem_summary") or _pd.get("title") or "")[:80]
                    _pd_vals = "、".join(f"{k}={str(v)[:30]}" for k, v in
                                         (state.collected_info or {}).items()) or "（无）"
                    _fast_ref += (
                        "## 当前挂起的工单草稿（未提交）\n"
                        f"草稿主题：{_pd_topic}\n已收集：{_pd_vals}\n"
                        "→ 先对比：用户本轮要提的问题和这个草稿主题**是不是同一个问题**？\n"
                        "· 不是同一个（话题已切换）→ 必须 reset_ticket=true，服务端清掉旧草稿"
                        "和旧字段重新收集，本轮按新问题走规则 2/3；\n"
                        "· 是同一个的补充 → 按规则 4a 简短确认，不重新提单。\n\n"
                    )
                if getattr(state, "ticket_ref_context", ""):
                    _fast_ref = (
                        "## 用户引用的历史工单（系统已查到；可能有多张，按 #工单号区分，不要混用）\n"
                        f"{state.ticket_ref_context}\n"
                        "用户指代了这些工单：其中的信息（故障现象、编号、账户等）可直接作为本单"
                        "背景/字段值使用（多张单时按 #工单号归属，不要混用），"
                        "不要再向用户追问工单里已有的内容。\n\n"
                    )
                return (
                    "请先判断用户本轮是否真的提出了提单诉求（转工单/提单/派单/找工程师处理）。\n\n"
                    f"{_fast_ref}{_user_block}{_vehicle_block}"
                    "## 对话\n"
                    f"{conversation_text}\n\n"
                    "## 任务\n"
                    "1. 🔴 用户只是咨询问题（如问「工单流转流程是怎样的」），或是在报告/吐槽"
                    "「提单功能本身的问题」（如 提单找不到项目、找不到处理人、提单弹窗报错）"
                    "——这些是对服务号平台的答疑诉求，话里的「提单」是话题不是动作请求"
                    " → action=answer 直接回答/排查问题，ticket_intent=false，不要收集字段、不要提单\n"
                    "1.5 🔴 用户消息里粘贴了大段与 AI/U老师 的历史对话记录"
                    "（含 👤/🤖、【用户】/【U老师】等记录格式，或复述之前的回答），"
                    "且对记录内容表达了态度/诉求（不满意、投诉、应该是XX、要求优化、"
                    "要求按XX方案处理）→ 本单主题是**用户的诉求本身**，不是记录内文里的问题："
                    "problem_summary 写用户诉求（如「对 U老师 关于XX的回答不满意，"
                    "认为应按YY方案处理」），ticket_type 按诉求定（回答质量反馈/优化类="
                    "feature 或 support，不判 problem）；信息缺口只围绕诉求判断——"
                    "用户已把诉求与期望方案说清 → 无缺口，省略 required_fields 键，"
                    "直接 action=submit；🔴 记录内文里的问题细节（故障现象、账户名、"
                    "错误码等）是背景材料，严禁设为待补字段去追问。"
                    "用户只是引用记录补充背景、没有自己的态度 → 主题=记录里的问题，"
                    "按下方规则 2 常规判断\n"
                    "2. 用户确有提单诉求 → 判定 ticket_type（problem=报障/bug=缺陷/feature=需求/support=咨询/other），"
                    "仔细读完整对话找出信息缺口，🔴 required_fields 由你现场决定（1-2 个）："
                    "· 只列「不问清楚工程师就无法处理」的关键缺口"
                    "（如报错内容、车辆编号、故障码），用户已说清/能推出的一律不列；"
                    "· 信息已说清 → 省略 required_fields 键直接 submit（服务端会复核缺口），禁止没话找话硬凑字段；"
                    "· 一项信息一个 key（occurrence_time / robot_id 各自独立），禁止打包；不列项目名\n"
                    "2.5 🔴 有提单诉求时，必须把用户要提单的问题一句话总结写进 state_update.problem_summary"
                    "（如「工单401确认完成页面，解决方式自动总结出错」）。这是服务端闭环校验的依据——"
                    "不写的话，刚提过单的会话会被误判为「无新问题重复提单」而拦截。"
                    "即使其他信息都齐、直接 submit，也必须写 problem_summary\n"
                    "3. 有缺口 → action=ask，把缺失项**合并成一句自然的开放式问句**"
                    "（如「这故障大概什么时间开始的？当时车在执行什么任务？」），"
                    "🔴 禁止逐个字段连环追问，最多再追问一轮；"
                    "没有缺口 → action=submit，message 留空\n"
                    "4. 🔴 用户指名处理人（「提给XX」「交给XX」）分两种场景：\n"
                    "   a. 对话里**已有工单草稿**且用户说的是**同一个问题**的补充指派/备注 → "
                    "写入 collected_info，action=answer 简短确认「好的，已记录」，不重新提单\n"
                    "   b. 用户这句话**本身是新的服务请求**（如「能让某工程师帮我配置一下设备吗」= 让工程师去干活）→ "
                    "这就是提单诉求：写入 requested_assignee，按规则 2/3 走收集缺口 → submit 弹窗\n"
                    "   c. 🔴 对话里已有草稿，但用户要提的是**另一个新问题**的单"
                    "（话题已切换，如草稿是任务模拟器培训、用户刚聊完车不动现在要提车故障）→ "
                    "输出 reset_ticket=true：服务端会清掉旧草稿重新收集，本轮按规则 2/3 正常走\n"
                    "5. 🔴 任何情况下都不问项目名称（项目在弹窗里选）\n"
                    + _prev_ref_block +
                    f"{_proj_pick_block}"
                    f"\n{_proj_block}"
                    "## 输出\n"
                    '```json\n'
                    '{"action":"answer|ask|submit","intent":"howto|troubleshoot","ticket_intent":true|false,"ticket_cancel":false,'
                    '"reset_ticket":false,'
                    '"project_choice":"",'
                    '"state_update":{"ticket_type":"problem|bug|feature|support|other",'
                    '"problem_summary":"一句话问题概述",'
                    '"required_fields":{"field_key":"中文标签"},'
                    '"collected_info":{},"ticket_ready":false}}\n'
                    '```\n'
                    "reset_ticket 只在规则 4c（已有草稿但用户要提另一个问题）时为 true，其余一律 false。\n"
                    "action=ask 时 JSON 后写一句自然的追问；action=answer 时 JSON 后写正常回复；"
                    "action=submit 时 JSON 后什么都不写。"
                )
            # 诊断轮次上限软提示：多轮仍未解决 → 引导 LLM 给最佳建议或建议转工单，避免鬼打墙
            if state.diagnosis_rounds >= _MAX_DIAGNOSIS_ROUNDS:
                ticket_collecting_context = (
                    f"⚠️ 已排查 {state.diagnosis_rounds} 轮仍未解决。请给出当前最可能的结论/建议；"
                    f"若确实无法定位，主动建议用户转工单（action=answer 自然引导），不要继续无限追问。"
                )
        try:
            return DIAGNOSIS_PROMPT.format(
                problem_summary=self._escape_format(state.problem_summary or "（待分析）"),
                collected_info=self._escape_format(
                    json.dumps(state.collected_info, ensure_ascii=False) if state.collected_info else "（暂无）"
                ),
                ruled_out=self._escape_format("、".join(state.ruled_out) if state.ruled_out else "（暂无）"),
                hypotheses=self._escape_format("、".join(state.hypotheses) if state.hypotheses else "（待推断）"),
                conversation=self._escape_format(conversation_text),
                reference_docs=self._escape_format(reference_docs),
                round=state.diagnosis_rounds,
                session_state=self._escape_format(session_state),
                ticket_ref_context=self._escape_format(
                    (f"{state.ticket_ref_context}\n（以上可能包含多张引用工单，按 #工单号区分，只归属各自工单、不要混用；基于这些内容回答/取用，不要说无法查看）"
                     + TICKET_REF_READONLY_NOTE)
                    if getattr(state, "ticket_ref_context", "") else "（无）"),
                ticket_collecting_context=self._escape_format(ticket_collecting_context),
            )
        except Exception:
            logger.error(
                f"Prompt 格式化失败 (round={state.diagnosis_rounds}): "
                f"ref_docs_len={len(reference_docs)}, conv_len={len(conversation_text)}",
                exc_info=True,
            )
            # 降级：用最简单的 prompt 保证不中断服务
            return (
                f"请根据以下对话回答用户问题。你是AGV/AMR领域的技术支持专家。\n\n"
                f"## 对话\n{conversation_text}\n\n"
                f"请直接回复，不要输出JSON。"
            )

    def _apply_state_update(self, state: AgentState, state_update: dict) -> None:
        if not state_update:
            return
        # LLM 输出形状防御：合法 JSON 也可能把 state_update 写成字符串/null，
        # 或把 ruled_out/collected_info 写成 null/数组/字符串。逐字段兜底，
        # 不能让它直接抛 TypeError 打断整轮（用户只会看到「AI 服务异常」）。
        if not isinstance(state_update, dict):
            logger.warning(f"[state] state_update 形状异常({type(state_update).__name__})，忽略")
            return
        for _k in ("ticket_type", "problem_summary"):
            if _k in state_update and state_update[_k] is not None and not isinstance(state_update[_k], str):
                state_update[_k] = str(state_update[_k])
        for _k in ("ruled_out", "hypotheses"):
            if _k in state_update and not isinstance(state_update[_k], list):
                _v = state_update[_k]
                state_update[_k] = [str(_v)] if _v not in (None, "") else []
        if "collected_info" in state_update and not isinstance(state_update["collected_info"], dict):
            logger.warning(f"[state] collected_info 形状异常({type(state_update['collected_info']).__name__})，忽略")
            state_update["collected_info"] = {}
        if "required_fields" in state_update and not isinstance(state_update["required_fields"], dict):
            logger.warning(f"[state] required_fields 形状异常({type(state_update['required_fields']).__name__})，忽略")
            state_update.pop("required_fields", None)
        # 工单类型：LLM 根据对话内容分类（problem/bug/feature/support/other），
        # 只接受合法值，防止 LLM 写错字面量导致 _assess_ticket_readiness 匹配不到清单。
        # 一旦 ticket_collecting 激活（开始收集字段），ticket_type 即锁定——
        # 防止 LLM 在 bug/problem 之间反复横跳，导致安全网前后要求不一致的信息。
        if "ticket_type" in state_update:
            tt = (state_update["ticket_type"] or "").strip()
            if tt in _TICKET_TYPE_VALUES:
                if state.ticket_collecting and state.ticket_type and state.ticket_type != tt:
                    logger.info(f"[state] ticket_type 已锁定为 {state.ticket_type}，"
                                f"拒绝 LLM 改为 {tt}")
                else:
                    state.ticket_type = tt
                    logger.info(f"[state] LLM 设 ticket_type={tt}")
        # 动态必填字段：LLM 判断内置清单不适用时，自行声明需要收集哪些字段。
        # 格式：{field_key: "中文标签", ...}，如 {"error_message":"错误信息","occurrence_time":"发生时间"}
        # 主 LLM 只能给非空清单；空/省略一律视为「未决定」，提单门槛由
        # _decide_ticket_fields 独立复核（decide 有 ≥2 强制重试，不会漏放行）。
        # 0827 生产事故：主 LLM 顺带判「说清」给空清单不可靠——confirm 里 decide
        # 复核明明能找出缺口，两个判断打架时不能信顺带的那个。
        if "required_fields" in state_update:
            rf = state_update["required_fields"]
            if isinstance(rf, dict) and rf:
                _new_rf = _sanitize_required_fields(rf)
                # 字段清单只允许在首次提单意图确认时生成一次。
                # 只要已有清单（即使 collected_info 仍为空），后续轮次都不得
                # 扩大、缩小或改写，否则用户每补充一次就会被重新追问。
                if state.required_fields is not None:
                    if state.required_fields != _new_rf:
                        logger.info(f"[state] required_fields 已锁定 {state.required_fields}，"
                                    f"拒绝 LLM 改为 {rf}")
                else:
                    # 类型-字段域一致性：需求/支持类单剔除排障族字段。
                    # decide 路径有 _adopt_ticket_fields 兜底，主 LLM 直接写
                    # required_fields 的路径此前漏了这道机械检查。
                    state.required_fields = _strip_troubleshoot_fields_for_demand_type(
                        _new_rf, state.ticket_type or "")
                    logger.info(f"[state] LLM 设 required_fields={state.required_fields}")
        if "problem_summary" in state_update:
            new_ps = (state_update["problem_summary"] or "").strip()
            # 闭环绕过防护：工单提交后 phase=resolved，对话历史中仍有故障描述，
            # LLM 极易从中重新提取旧问题并设 problem_summary → _can_submit 放行 → 重复提单。
            # 因此 phase=resolved 时完全禁止 LLM 设置 problem_summary——
            # 新故障只能由用户在对话中显式描述新现象来触发，不能由 LLM 单方面"恢复"旧话题。
            if state.phase == "resolved":
                logger.info(f"[state] 拦截 resolved 下 LLM 设置 problem_summary: "
                            f"new={new_ps[:40]}")
                # 不更新 problem_summary，保持空
            elif not new_ps and (state.problem_summary or "").strip():
                # 空值防降级（ORS-985 生产实锤）：主 LLM 被查单上下文带偏时
                # 会输出空 summary，无脑覆盖会把刚回填的真实需求清掉，工单
                # 退化成「用户仅发送数字2，无有效问题描述」。清空只能走显式
                # 取消/提交重置路径，轮次内的空 state_update 不降级。
                logger.info(f"[state] 拦截空 problem_summary 覆盖非空旧值: "
                            f"old={state.problem_summary[:40]}")
            else:
                state.problem_summary = new_ps
        if "ruled_out" in state_update:
            state.ruled_out = [str(x) if not isinstance(x, str) else x for x in state_update["ruled_out"]]
        if "hypotheses" in state_update:
            state.hypotheses = [str(x) if not isinstance(x, str) else x for x in state_update["hypotheses"]]
        if "ticket_ready" in state_update:
            # LLM 可能输出 bool 或字符串 "true"/"false"
            tr = state_update["ticket_ready"]
            if isinstance(tr, bool):
                state.ticket_ready = tr
            elif isinstance(tr, str):
                state.ticket_ready = tr.lower() in ("true", "1", "yes")
        if "collected_info" in state_update:
            # 合并新字段，空值/无 视为清除。project 只在确认弹窗由用户选择，
            # 不在对话链路收集（下方对 project 一律丢弃）。
            # 收集轮 LLM 也常把 required_fields 的中文标签当 key 写（如 "期望调整效果"），
            # 服务端只认英文 key——用反向映射归位，否则永远判缺（鬼打墙）。
            _label_to_key = {str(label): key for key, label in (state.required_fields or {}).items()}
            _merged_view = {}   # 本轮合并结果逐键可见（排查「字段为何被判齐」时不用再猜）
            for k, v in list(state_update["collected_info"].items()):
                if v is None:
                    state.collected_info.pop(k, None)
                    continue
                if isinstance(v, (dict, list)):
                    v = json.dumps(v, ensure_ascii=False)
                v = str(v).strip()
                if not v:
                    continue
                # 用户明确表示未知/没有时，按“无”记录为已回答，避免重复追问。
                if v in ("无", "没有", "不知道", "不清楚"):
                    v = "无"

                # 写入时归一，读取判定（_assess_ticket_readiness）也归一，
                # 两侧一致才不会出现「LLM 写了 reproduce_steps、服务端找 repro_steps」的鬼打墙。
                _key = _canonical_field_key(k)
                # 中文标签 → 英文 key 归位（required_fields 的 label 反查）
                if _key in _label_to_key:
                    _key = _label_to_key[_key]
                # project 不属于对话收集字段——项目只在确认弹窗由用户选择。
                # LLM 即使误写 project（含 project_name 等变体）也一律丢弃，
                # 不进 collected_info，杜绝对话链路上出现项目预填值。
                if _key == "project":
                    logger.info(f"[state] 丢弃对话中误写的 project 值: {v!r}")
                    continue
                # 指名处理人值的括号注释剥离（1013 生产实锤）：LLM 会把「提单给
                # 我自己」输出成「胡健楠（提单人本人）」——带注释的值过不了
                # requested_assignee 闸门（users 显示名精确匹配），指名静默失效，
                # 而回复话术却按「已记录」说——话术与状态不符。剥注释后精确
                # 匹配即过闸。null 字符串同理（decide 偶发输出）。
                if _key == "requested_assignee":
                    _cleaned = re.sub(r"（[^）]*）|\([^)]*\)", "", v).strip()
                    if _cleaned and _cleaned != v:
                        logger.info(f"[state] requested_assignee 剥括号注释: "
                                    f"{v!r} → {_cleaned!r}")
                        v = _cleaned
                state.collected_info[_key] = v
                _merged_view[_key] = v[:30]
            if _merged_view:
                logger.info(f"[state] collected_info 合并: session={state.session_id}, "
                            f"{_merged_view}")
        # ---- 服务端硬校验：按工单类型的保底必填清单复核，缺项强制打回 ----
        #  不信 LLM 的 ticket_ready 自评，也不看 problem_summary（LLM 可编造）——
        #  只认 collected_info 里的结构化字段。
        if state.ticket_ready:
            _ready, _missing = _assess_ticket_readiness(state)
            if not _ready:
                state.ticket_ready = False
                logger.info(f"[state] LLM 设 ticket_ready=true 但缺必填项，强制打回: "
                            f"type={state.ticket_type or '(未判定,按problem)'}, missing={_missing}")
    def _apply_action_phase(self, state: AgentState, action: str) -> None:
        # answer 不再设 resolved：resolved 只由 _reset_state_after_submit 在提单成功后设置，
        # 避免"刚答完诊断"和"刚提完工单"共用同一 phase 导致 _apply_state_update guard 误拦。
        if action == "submit":
            state.phase = "escalated"

    # list_user_projects 工具结果块（纯函数，供单测）。>5 个物理截断到 5——
    # 只把前 5 个项目名放进资料块，flash 模型想多列也没有素材；两种情况各带
    # 对应提示语，空列表的措辞同时覆盖「真没有」与「DB 查询失败降级」两种态。
    _PROJECT_LIST_SHOW_MAX = 5

    @staticmethod
    def _format_user_projects_block(projects: List[Dict[str, str]]) -> str:
        if not projects:
            return ("【用户名下项目】查询结果：该用户名下暂无关联项目。请如实告知"
                    "用户名下当前没有查到项目，不要编造任何项目；若用户认为自己"
                    "应该有项目，建议其稍后再试或联系管理员核实权限。"
                    + AiDiagnosisPlatform._project_boundary_tail())
        total = len(projects)
        shown = projects[:AiDiagnosisPlatform._PROJECT_LIST_SHOW_MAX]
        lines = "\n".join(f"- {p.get('name') or ''}".rstrip() for p in shown if p.get("name"))
        # 能力边界收口（0908 产品定调：清单给、属性拒）：边界话术只随工具块注入，
        # 不进主 prompt——flash 顺着话术主动揽活，但查详情根本没这能力
        if total > AiDiagnosisPlatform._PROJECT_LIST_SHOW_MAX:
            head = (f"【用户名下项目】系统按登录身份查询到该用户名下共 {total} 个项目，"
                    f"数量较多，以下仅展示其中前 {len(shown)} 个（按名称排序）：\n"
                    f"{lines}\n"
                    "请回答时：①只列出上面这些项目，禁止编造列表之外的任何项目；"
                    f"②明确告知用户其名下共有 {total} 个项目，此处仅展示前 {len(shown)} 个，"
                    "其余项目的名称及各项目的详细情况，请用户前往后台管理系统的项目"
                    "管理页面查看。"
                    + AiDiagnosisPlatform._project_boundary_tail())
        else:
            head = (f"【用户名下项目】系统按登录身份查询到该用户名下共 {total} 个项目，"
                    f"已全部列出：\n{lines}\n"
                    "请回答时：①列出以上项目（这就是该用户名下全部项目），"
                    "禁止编造列表之外的任何项目；②告知用户以上即其名下全部项目。"
                    + AiDiagnosisPlatform._project_boundary_tail())
        return head

    @staticmethod
    def _project_boundary_tail() -> str:
        """工具块统一结尾：能力边界话术只在这里维护，主 prompt 不承载。"""
        return ("\n③这是项目查询的全部能力：你只能基于上面的查询结果作答，查不了任何"
                "项目的详细情况。🔴 回答完自然收尾，禁止追问「需要我帮你看看哪个"
                "项目」之类的话，禁止表示可以进一步查询/介绍某个项目；用户想了解"
                "某个项目的进度、状态等详细情况时，告知其前往后台管理系统的项目"
                "管理页面查看。")

    async def _get_user_projects(self, username: str) -> List[Dict[str, str]]:
        """查 username 名下关联的项目列表（helpdesk_724 跨库，与后端
        GET /api/admin/projects/me 同源：user_project_roles 排除 'global'）。

        仅用于提单工具循环的「项目预填」和 list_user_projects 工具：
        拉到列表注入 prompt / 返回给 LLM；任何失败返回 []，预填整体退化为
        现状（弹窗搜索选择），不影响主流程。

        权限绕过（与 _quick_project_pool 同构）：
        USP产品 在 project 表存在但 user_project_roles 只给了 user_admin，
        普通用户查不到。查完 user_project_roles 后如果结果为空或不包含 USP产品，
        再单独查一次 project 表追加进去——AI 层对这个"产品型项目"不做权限控制。

        正常结果缓存 5 分钟（提单低频操作）；失败负缓存 60 秒——DB 故障时
        不让每个提单轮都重付连接超时（实测不可达时单次 ~2s）。
        缓存结构 {username: (expires_at, projects)}。
        """
        if not (username or "").strip():
            return []
        now = time.time()
        cached = _USER_PROJECTS_CACHE.get(username)
        if cached and now < cached[0]:
            return cached[1]
        from ai.core.database import SessionLocal
        from sqlalchemy import text
        loop = asyncio.get_running_loop()

        def _query():
            session = SessionLocal()
            try:
                # 库名可配：生产 helpdesk_724，测试环境库名不同时设 HELPDESK_DB
                db = _get_helpdesk_db()
                rows = session.execute(text(
                    f"SELECT DISTINCT p.name, p.code "
                    f"FROM {db}.user_project_roles upr "
                    f"JOIN {db}.users u ON u.id = upr.user_id "
                    f"JOIN {db}.project p ON p.id = upr.project_id "
                    f"WHERE u.username = :u AND upr.project_id IS NOT NULL "
                    f"AND upr.project_id != 'global' ORDER BY p.name"
                ), {"u": username.strip()}).fetchall()
                return [{"name": r[0], "code": str(r[1] or "")} for r in rows if r[0]]
            finally:
                session.close()

        try:
            # 查询本身毫秒级；超时截断防 DB 不可达时默认连接重试拖到 ~2s+
            projects = await asyncio.wait_for(
                loop.run_in_executor(None, _query), timeout=1.0)
        except Exception as e:
            logger.warning(f"[user_projects] 查询失败(降级为不预填): username={username}, err={e}")
            _USER_PROJECTS_CACHE[username] = (now + 60, [])
            return []

        # 权限绕过：追加 USP产品（如果不在 user_project_roles 结果里）
        usp = await self._get_usp_product_project()
        if usp and not any(p.get("name") == usp.get("name") for p in projects):
            projects.insert(0, usp)

        _USER_PROJECTS_CACHE[username] = (now + 300, projects)
        logger.info(f"[user_projects] username={username}, projects={len(projects)}")
        return projects

    async def _get_all_project_names(self) -> List[str]:
        """全量项目名（仅用于 [mention] 命中证据的普遍度闸，0930）。

        5 分钟缓存；任何失败返回 []（闸自动失效 = 维持旧行为，不阻塞预填）。
        """
        now = time.time()
        if _ALL_PROJECT_NAMES_CACHE and now < _ALL_PROJECT_NAMES_CACHE[0]:
            return _ALL_PROJECT_NAMES_CACHE[1]
        from ai.core.database import SessionLocal
        from sqlalchemy import text
        loop = asyncio.get_running_loop()

        def _query():
            session = SessionLocal()
            try:
                db = _get_helpdesk_db()
                rows = session.execute(
                    text(f"SELECT name FROM {db}.project")).fetchall()
                return [r[0] for r in rows if r[0]]
            finally:
                session.close()

        try:
            names = await asyncio.wait_for(
                loop.run_in_executor(None, _query), timeout=1.0)
        except Exception as e:
            logger.warning(f"[all_project_names] 查询失败(普遍度闸失效): {e}")
            return []
        # 1012 修复：写入原为 [:] = [(过期, 名单)]（单元素列表装 tuple），而读取按
        # [0]=过期时间/[1]=名单索引 → 第二次调用 float < tuple TypeError，5 分钟内
        # 全局规划全部崩进 diagnosis 兜底（1012 生产实锤：明确提单诉求被判诊断，
        # 回复退化成教用户走按钮）。写入改为 [过期, 名单] 两元素，与读取索引一致。
        _ALL_PROJECT_NAMES_CACHE[:] = [now + 300, names]
        return names

    _USER_TICKETS_SHOW_MAX = 20

    @staticmethod
    def _user_tickets_boundary_tail() -> str:
        """工单清单的能力边界收口（只随工具块注入，不进主 prompt）：
        清单只给概要，详情要走单号查询——与项目清单同款设计。"""
        return ("\n③这是工单清单查询的全部能力：只能列出上面的概要信息。用户想了解"
                "某张工单的处理记录时，请其告知工单号（可从上面清单里选），"
                "系统会再查该单详情；🔴 回答完自然收尾，禁止追问「需要我帮您看"
                "哪张工单」，禁止表示可以直接点开/操作某张工单。")

    @staticmethod
    def _format_user_tickets_block(tickets: List[Dict[str, object]],
                                   total: int, only_open: bool) -> str:
        scope = "处理中/挂起" if only_open else ""
        if not tickets:
            return (f"【用户名下工单】系统按登录身份查询，该用户名下暂无{scope}工单。"
                    "请如实告知用户没有查到工单，不要编造；若用户认为应该有，"
                    "建议其确认登录身份或稍后再试。"
                    + AiDiagnosisPlatform._user_tickets_boundary_tail())
        lines = []
        for r in tickets:
            _sv = str(r.get("status") or "").lower()
            bits = [f"#{r.get('id')}", str(r.get("title") or "").strip()[:40],
                    _TICKET_STATUS_CN.get(_sv, _sv or "未知状态")]
            if r.get("project_name"):
                bits.append(str(r["project_name"])[:20])
            if r.get("created_at"):
                bits.append(str(r["created_at"])[5:10].replace("-", "/"))
            if r.get("is_assignee_only"):
                bits.append("（您是接单人）")
            lines.append("- " + "｜".join(b for b in bits if b))
        head = (f"【用户名下工单】系统按登录身份查询到该用户{('名下' + scope) if scope else '名下'}"
                f"共 {total} 张工单"
                + (f"，按创建时间倒序仅展示最近 {len(tickets)} 张" if total > len(tickets) else "，已全部列出")
                + "：\n" + "\n".join(lines) + "\n"
                "请回答时：①按清单如实列出（编号/标题/状态就是全部信息，禁止编造"
                "清单之外的工单或补充清单里没有的字段）；"
                + (f"②告知用户共 {total} 张，此处仅展示最近 {len(tickets)} 张。"
                   if total > len(tickets) else "②告知用户以上即其全部匹配工单。")
                + AiDiagnosisPlatform._user_tickets_boundary_tail())
        return head

    async def _get_user_tickets(self, username: str,
                                only_open: bool = False) -> tuple:
        """当前用户名下的工单清单（创建的 + 接手处理的），返回 (rows, total)。

        身份只认请求的 created_by（登录用户）；tasks.created_by/assigned_to 存在
        id/username 双形态（过渡期），用 identity_keys 三形态匹配（与
        _ticket_visible_to 同一套可见性：创建者/处理人）。状态列存大写
        （ci collation 查询不敏感），过滤值用小写即可命中。不缓存——查询毫秒级
        且工单状态多变，清单要新鲜。失败抛错由调用方降级为空清单。
        """
        if not (username or "").strip():
            return [], 0
        from ai.core.database import SessionLocal
        from sqlalchemy import bindparam, text
        from app.core.user_identity import identity_keys
        loop = asyncio.get_running_loop()

        def _query():
            session = SessionLocal()
            try:
                ks = list(dict.fromkeys(str(k) for k in identity_keys(username) if k))
                # open 口径=处理中+挂起（0910 用户定调：new「待处理」态尚未分配，不计入）
                open_clause = ("AND t.status IN ('in_progress','pending')"
                               if only_open else "")
                where = (f"WHERE (t.created_by IN :ks OR t.assigned_to IN :ks) "
                         f"{open_clause}")
                total = session.execute(
                    text(f"SELECT COUNT(*) FROM tasks t {where}")
                    .bindparams(bindparam("ks", expanding=True)),
                    {"ks": ks}).scalar() or 0
                rows = session.execute(
                    text(f"SELECT t.id, t.title, t.status, t.project_name, "
                         f"t.created_at, t.created_by, t.assigned_to "
                         f"FROM tasks t {where} "
                         f"ORDER BY t.created_at DESC "
                         f"LIMIT {AiDiagnosisPlatform._USER_TICKETS_SHOW_MAX}")
                    .bindparams(bindparam("ks", expanding=True)),
                    {"ks": ks}).fetchall()
                out = []
                for r in rows:
                    out.append({"id": r[0], "title": r[1] or "", "status": r[2],
                                "project_name": r[3], "created_at": r[4],
                                "is_assignee_only": (
                                    str(r[6] or "") in ks
                                    and str(r[5] or "") not in ks)})
                return out, int(total)
            finally:
                session.close()

        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, _query), timeout=2.0)
        except Exception as e:
            logger.warning(f"[user_tickets] 名下工单查询失败: username={username}, err={e}")
            return [], 0

    async def _get_recent_ticket_projects(self, username: str) -> List[Dict[str, str]]:
        """查 username 最近提交过工单的项目（按最近一次提单时间倒序，≤5 个）。

        数据源是本库 tasks 表——project_id/project_name 由后端确认弹窗提交时
        册需 JOIN 项目表直接聚合；不依赖 helpdesk_724 库名前缀（该前缀在
        部分环境不存在，0827 本地实测 Unknown database 降级）。created_by 存的
        是 to_user_id(username) 归一后的 users.id，先用子查询把 username 映射
        成 id 再匹配；查不到人返回空列表。CANCELED（用户主动放弃）不算「最近
        提过」。仅服务项目选择题候选合成；任何失败返回 []，整体退化为现状。
        正常结果缓存 5 分钟、失败负缓存 60 秒——与 _get_user_projects 同一套纪律。
        """
        if not (username or "").strip():
            return []
        now = time.time()
        cached = _RECENT_TICKET_PROJECTS_CACHE.get(username)
        if cached and now < cached[0]:
            return cached[1]
        from ai.core.database import SessionLocal
        from sqlalchemy import text
        loop = asyncio.get_running_loop()

        def _query():
            session = SessionLocal()
            try:
                rows = session.execute(text(
                    "SELECT t.project_id, t.project_name, MAX(t.created_at) AS last_at "
                    "FROM tasks t "
                    "WHERE t.created_by = (SELECT u.id FROM users u "
                    "                      WHERE u.username = :u LIMIT 1) "
                    "AND t.project_id IS NOT NULL AND t.project_id != '' "
                    "AND COALESCE(t.status, '') != 'canceled' "
                    "GROUP BY t.project_id, t.project_name "
                    "ORDER BY last_at DESC LIMIT :lim"
                ), {"u": username.strip(), "lim": _PROJECT_CANDIDATE_LIMIT}).fetchall()
                # name 以 tasks.project_name 为准；code 带回 project_id——与确认弹窗
                # 提交入库的是同一编码空间，build_ticket(prefill_project=) 写回
                # draft["project_id"] 时语义自洽。
                return [{"name": (r[1] or "").strip() or str(r[0]),
                         "code": str(r[0])}
                        for r in rows if r[0]]
            finally:
                session.close()

        try:
            projects = await asyncio.wait_for(
                loop.run_in_executor(None, _query), timeout=1.5)
        except Exception as e:
            logger.warning(f"[recent_ticket_projects] 查询失败(降级为不出题): "
                           f"username={username}, err={e}")
            _RECENT_TICKET_PROJECTS_CACHE[username] = (now + 60, [])
            return []
        _RECENT_TICKET_PROJECTS_CACHE[username] = (now + 300, projects)
        logger.info(f"[recent_ticket_projects] username={username}, projects={len(projects)}")
        return projects

    async def _get_project_candidates(self, username: str) -> List[Dict[str, str]]:
        """项目选择题候选合成：最近提单的项目优先（票史），名下关联项目补位去重，
        截断到上限。用户拍板（2026-08-27）：首版按最近一次提单时间倒序即可；
        「提单过的 > 名下的」优先级体现在排列顺序上。两路查询并行，任一失败
        （含 DB 故障/超时）按空处理——候选为空则项目环整体跳过，零侵入降级。

        ORS-1035 回退：曾短暂接入会话智能匹配（ORS-713），用户 1020 实测后
        定调选题环按原票史口径（智能匹配只保留在提单弹窗 ProjectSelect，
        那是领导拍板的场景）——对话里正说着要提单时，突然冒出"不相干的
        推荐项目"打乱用户自己的提单节奏。"""
        async def _safe(coro):
            try:
                return await coro
            except Exception as e:
                logger.warning(f"[project_candidates] 单源查询失败: {e}")
                return []
        recent, owned = await asyncio.gather(
            _safe(self._get_recent_ticket_projects(username)),
            _safe(self._get_user_projects(username)))
        out, seen = [], set()
        for p in [*recent, *owned]:
            nm = str(p.get("name") or "").strip()
            if not nm or nm in seen:
                continue
            seen.add(nm)
            out.append({"name": nm, "code": str(p.get("code") or "")})
            if len(out) >= _PROJECT_CANDIDATE_LIMIT:
                break
        return out

    async def _get_usp_product_project(self) -> Optional[Dict[str, str]]:
        """查 USP产品 项目（ORS-1332）：name 精确匹配，返回 {name, code}。

        USP产品 是产品型项目（code=000），不是客户现场项目；它在
        user_project_roles 里没有任何角色行，普通「名下项目」查询永远拿不到。
        快速提单必须让它对所有提单人可见，所以单独按项目表精确取名。
        失败返回 None（快速提单退化为普通项目候选，不阻断）。
        """
        now = time.time()
        if _USP_PRODUCT_CACHE and now < _USP_PRODUCT_CACHE[0]:
            return _USP_PRODUCT_CACHE[1]
        from ai.core.database import SessionLocal
        from sqlalchemy import text
        loop = asyncio.get_running_loop()

        def _query():
            session = SessionLocal()
            try:
                db = _get_helpdesk_db()
                row = session.execute(text(
                    f"SELECT name, code FROM {db}.project "
                    f"WHERE name = :n LIMIT 1"
                ), {"n": _USP_PRODUCT_NAME}).fetchone()
                if not row:
                    return None
                return {"name": str(row[0]).strip(),
                        "code": str(row[1] or "").strip()}
            finally:
                session.close()

        try:
            project = await asyncio.wait_for(
                loop.run_in_executor(None, _query), timeout=1.0)
        except Exception as e:
            logger.warning(f"[usp_product] 查询失败(降级): {e}")
            _USP_PRODUCT_CACHE[:] = [now + 60, None]
            return None
        _USP_PRODUCT_CACHE[:] = [now + 300, project]
        if project:
            logger.info(f"[usp_product] 命中: {project}")
        else:
            logger.warning(f"[usp_product] 项目表中未找到「{_USP_PRODUCT_NAME}」")
        return project

    async def _quick_project_pool(self, username: str) -> List[Dict[str, str]]:
        """快速提单项目候选池 = USP产品（固定在前）+ 普通项目候选（票史+名下）。

        普通候选复用 _get_project_candidates（与项目选择题同一口径），这样快速
        提单选项目和普通提单的项目环看到的是同一份名单，不会出现「普通提单能
        选、快速提单选不到」的割裂。
        """
        usp, base = await asyncio.gather(
            self._get_usp_product_project(),
            self._get_project_candidates(username))
        out, seen = [], set()
        for p in [*([usp] if usp else []), *base]:
            nm = str(p.get("name") or "").strip()
            if not nm or nm in seen:
                continue
            seen.add(nm)
            out.append({"name": nm, "code": str(p.get("code") or "")})
        return out

    @staticmethod
    def _clear_quick_flow_state(state: AgentState) -> bool:
        """清理残留的快速提单状态（含其项目题候选）。

        快速提单与常规提单共用 AgentState 的 project_asked/project_candidates：
        一旦用户改走常规「转工单」按钮、常规提单分支、取消/寒暄或重置话题，
        必须先把快速状态清掉，避免后续短句（「1」「2.10.3」）被误认成快速流程回答。
        """
        had = bool(state.quick_ticket or state.quick_project or state.quick_version)
        if not had:
            return False
        state.quick_ticket = None
        state.quick_project = None
        state.quick_version = None
        state.project_asked = False
        state.project_candidates = []
        state.project_ask_user_replied = False
        return True

    @staticmethod
    def _match_quick_project(raw: str, pool: List[Dict[str, str]]) -> Optional[Dict[str, str]]:
        """快速提单的选项目还原：纯序号 / 精确名称或编号 / 原话唯一包含项目名。

        与普通提单不同，这里必须容忍原话是一整句（「USP产品，2.10.3 上……」），
        所以支持「项目名出现在原话里」。但同时命中 ≥2 个项目视为歧义，返回
        None 让服务端重新出题——宁可多问一次，不猜错项目。
        """
        q = (raw or "").strip()
        if not q or not pool:
            return None
        handled, picked = _resolve_seq_choice(q, pool)
        if handled:
            return picked
        exact = [p for p in pool
                 if q == str(p.get("name") or "").strip()
                 or (p.get("code") and q == str(p["code"]).strip())]
        if len(exact) == 1:
            return exact[0]
        hits = [p for p in pool
                if str(p.get("name") or "").strip()
                and str(p["name"]).strip() in q]
        # 「usp的bug」「usp产品」这类明确归属 USP 的表述：只在快速提单里落 USP产品
        # （USP产品 不在 user_project_roles，用户常用简称；仅顺带提到 usp 不算）
        if _has_usp_project_attribution(q):
            usp = next((p for p in pool if _is_usp_product_project(p)), None)
            if usp and all(p.get("name") != usp.get("name") for p in hits):
                hits.append(usp)
        if len(hits) == 1:
            return hits[0]
        return None

    @staticmethod
    def _match_project_choice(choice: str, user_projects: List[Dict[str, str]]) -> Optional[Dict[str, str]]:
        """LLM 的 project_choice → 用户项目列表内的严格匹配。

        只接受与列表 name / code 精确相等（strip 后）的值——LLM 是从注入的
        列表里照抄，抄不齐就是幻觉信号，宁可置空走弹窗，不做模糊容错。
        例外：照抄时把展示格式整行带上（如「名称（编号: 69）」）——只要列表项
        的完整 name 作为连续子串出现就剥离取回；仍是精确值匹配，不引入近似容错。
        """
        c = (choice or "").strip()
        if not c or not user_projects:
            return None
        for p in user_projects:
            if c == p["name"].strip() or (p["code"] and c == p["code"].strip()):
                return p
        _hit = next((p for p in user_projects
                     if p["name"].strip() and len(p["name"].strip()) <= len(c)
                     and p["name"].strip() in c), None)
        return _hit

    @staticmethod
    def _mention_unique_candidates(m: str, pool: List[Dict[str, str]]) -> List[Dict[str, str]]:
        """枚举用户原话所有 ≥2 字子串，收集「在池中唯一命中」的子串对应的不同项目。

        一个子串若命中多个项目（高频词叉车/潜伏车、地名安吉/襄阳等不唯一）不算数；
        只统计被**任意唯一命中子串**指代到的不同项目（去重）。唯一匹配与歧义反问共用。
        """
        seen_sub = set()
        cands = {}
        for i in range(len(m)):
            for j in range(i + 1, len(m) + 1):
                sub = m[i:j]
                if len(sub) < 2 or sub in seen_sub:
                    continue
                seen_sub.add(sub)
                hs = [p for p in pool
                      if (p.get("name") or "") and sub in p["name"]]
                if len(hs) == 1:
                    cands[id(hs[0])] = hs[0]
        return list(cands.values())

    @staticmethod
    def _project_choice_supported(choice: str, query: str, has_candidates: bool) -> bool:
        """project_choice 原话溯源门（0916 conv1325/task835 实锤）。

        事故形态：用户答编号「2」正确预填「摇人吧服务号」后，还原块按设计清空；
        后续收集轮 LLM 从快路径注入的名下项目列表里幻觉照抄 project_choice=
        "MMQ自测"，把已落地的正确预填覆盖掉——话术报 MMQ自测、用户弹窗手动改回，
        预填与所选项目不一致（用户报 bug 单 835）。

        支撑判定（三选一，与 planner [mention] 原话溯源门同纪律）：
        1. choice=="last"：指代上一单（独立语义，上游有自己的数据来源校验）；
        2. 原话直呼：choice 去空格后出现在去空格的本轮原话里；
        3. 序号回应：还原块挂起（has_candidates）且原话是纯序号（「2」「第2个」
           「3号」）——LLM 按 _proj_pick_block 把序号还原成完整项目名照抄，
           原话里只有序号，不能拿「原话不含项目名」误杀。

        无支撑 = LLM 幻觉（用户本轮根本没提项目），拒收——预填是单向管道，
        已落地的正确预填不允许被无原话支撑的输出覆盖；用户改项目走弹窗
        （设计内唯一改口入口）或原话明说（有支撑，允许覆盖）。
        """
        c = (choice or "").strip()
        if not c:
            return False
        if c.lower() == "last":
            return True
        q = "".join((query or "").split())
        if q and "".join(c.split()) in q:
            return True
        if has_candidates and _PROJ_SEQ_RE.match(query or ""):
            return True
        return False

    @staticmethod
    def _match_project_mention(
            mention: str, pool: List[Dict[str, str]],
            all_names: Optional[List[str]] = None) -> Optional[Dict[str, str]]:
        """项目提及的用户原话 → 唯一匹配（0829 子串唯一指代 + 0930 普遍度闸）。

        机制：枚举用户原话所有 ≥2 字子串，在项目池里唯一子串匹配，收集所有
        被唯一指代到的项目；**恰好 1 个**才收。≥2 个（如「安吉」→ 多个安吉
        项目）→ 歧义 None，交 _ambiguous_project_candidates 反问。
        - 精确等于 name/code → 直接收
        - 唯一指代到 1 个项目 → 收
        - 唯一指代到 ≥2 个项目 → 歧义 None
        - 零唯一指代 → None

        0930 普遍度闸（数据判泛，无词表）：同事本地实锤——admin 小池仅 3
        项目，原话「福建晋江穗柯恒安纸业叉车项目」与池内「浙江杭州国铁项目」
        的公共子串只有「项目」二字，恰好唯一命中 → 误收。唯一性在小池里失去
        过滤力。收紧：命中证据若在全量项目名里 ≥3 个名字都含（大路词），
        视为池子太小造成的假唯一，拒收——泛不泛由全量数据判定，不靠枚举词表。
        all_names 缺省 None = 闸关闭（维持旧行为）。
        """
        m = (mention or "").strip()
        if len(m) < 2 or not pool:
            return None
        for p in pool:
            if p.get("name") and m == p["name"].strip():
                return p
            if p.get("code") and m == str(p["code"]).strip():
                return p
        cands = AiDiagnosisPlatform._mention_unique_candidates(m, pool)
        if len(cands) != 1:
            return None
        if all_names:
            cname = (cands[0].get("name") or "").strip()
            evidences = {
                m[i:j]
                for i in range(len(m)) for j in range(i + 1, len(m) + 1)
                if j - i >= 2 and cname and m[i:j] in cname
                and sum(1 for p in pool if m[i:j] in (p.get("name") or "")) == 1}
            if evidences and all(
                    sum(1 for n in all_names if e in n) >= 3
                    for e in evidences):
                logger.info(f"[mention] 证据为大路词，拒收: {cands[0]['name']} "
                            f"evidence={sorted(evidences, key=len)[:3]}")
                return None
        return cands[0]

    @staticmethod
    def _ambiguous_project_candidates(mention: str, pool: List[Dict[str, str]]) -> List[Dict[str, str]]:
        """用户原话指代模糊 → 返回候选列表（供反问）；否则空。

        三级判定（与 _match_project_mention 同源，互斥）：
        1. 精确匹配到唯一项目 → 无歧义，空。
        2. 唯一指代 ≥2 个项目（如「安吉中力」同时唯一指代智芯/富阳）→ 返回这些候选。
        3. 无唯一子串、但 mention 整体命中 2~8 个项目（模糊词「安吉」「中力」——
           2 字词子串枚举抠不出更小唯一词）→ 返回命中的项目（反问）。>8 个
           （叉车/潜伏车/混场/仓储等真实池高频词）→ 拒收交闸门，反问列表不可读。
        """
        m = (mention or "").strip()
        if len(m) < 2 or not pool:
            return []
        for p in pool:
            if p.get("name") and m == p["name"].strip():
                return []
            if p.get("code") and m == str(p["code"]).strip():
                return []
        uniq = AiDiagnosisPlatform._mention_unique_candidates(m, pool)
        if len(uniq) != 0:
            return uniq if len(uniq) >= 2 else []
        # 第 3 级：无唯一子串（2 字模糊词「安吉」「印尼」抠不出更小唯一词）→
        # 取**命中数最少**的子串的命中集（最具体的词优先）——整句原话里
        # 「项目」这类全池泛词不该污染「印尼」的精确候选（0829 整句捕捉补丁）。
        best = None
        for i in range(len(m)):
            for j in range(i + 1, len(m) + 1):
                sub = m[i:j]
                if len(sub) < 2:
                    continue
                hs = [p for p in pool
                      if (p.get("name") or "") and sub in p["name"]]
                if len(hs) < 2:
                    continue
                if best is None or len(hs) < best[0]:
                    best = (len(hs), {id(h): h for h in hs})
                elif len(hs) == best[0]:
                    best[1].update({id(h): h for h in hs})
        cands = list(best[1].values()) if best else []
        # 0829 用户拍板：>8 不再静默拒收（印尼实锤：用户说了项目名却掉坑），
        # 返回全部命中，由调用方 _cap_ambiguous_candidates 按票史近度截 4 反问。
        return cands if len(cands) >= 2 else []

    @staticmethod
    def _cap_ambiguous_candidates(cands: List[Dict[str, str]],
                                  recent_names: List[str]) -> List[Dict[str, str]]:
        """歧义反问列表统一规则（0829 定稿）：按票史近度排序，取前 5。

        recent_names = 票史项目名按最近提单时间倒序（只作排序信号，候选本身
        已限定用户名下）；不在票史的候选保持原序排后。候选本身已 ≤5 时
        排序照做（最近的排前面）但不截。
        """
        order = {n: i for i, n in enumerate(recent_names)}

        def _rank(c):
            return (0, order.get(c.get("name") or "", len(order)))
        return sorted(cands, key=_rank)[:5]

    def _choice_supported_by_amb(self, query: str, choice: Optional[Dict],
                                 amb_cands: List[Dict]) -> bool:
        """歧义挂起期间 LLM 填的 project_choice 是否放行。

        规划器已机械判定原话匹配多个候选（挂起），LLM 再从中挑一个填
        project_choice 就是臆断（0829 S1b 实锤：用户说「印尼的项目」，
        flash 自作主张挑三宝垄照抄预填，反问被绕过）。合法确认（用户说
        区分词「就三宝垄那个」）都由前置通道完成——收集轮捕捉/规划器
        确认在防线之前已提升并清挂起——防线遇到「挂起非空+choice」
        只剩臆断。唯一例外：短序号应答（「1」「2号」「第一个」），
        候选列表是服务端拼的，序号映射唯一，照抄仍过严格校验池。
        ⚠️ 不用 _match 做支撑判定：原话里的设备词（「叉车」）可能恰好
        唯一命中一个候选，机械层分不清指代词和设备词。
        """
        if not amb_cands:
            return True
        q = (query or "").strip()
        if len(q) <= 8:
            _seq_left = re.sub(
                r"[就是选嗯那个这个我想说要第号个、，.\s0-9０-９一二三四五六七八九十]",
                "", q)
            if not _seq_left:
                return True
        return False

    async def _collect_round_project_capture(self, request, state: AgentState) -> None:
        """收集轮项目捕捉（0829 印尼生产实锤补）。

        收集轮跳过检索/规划器（_skip_retrieval），mention 与歧义反问链路
        在收集轮是死的——用户答编号题「不是这些，是印尼的」时名下 4 个
        印尼项目该反问却静默掉坑。服务端在本轮原话上直接判定：
        - 已挂起 → 候选池唯一命中即确认提升（用户回「三宝垄那个」）；
        - 未挂起 → 歧义判定挂起（>8 按票史近度截 4），由收集轮 prompt
          的反问块引导 LLM 列候选追问。
        唯一命中的新收不在此做（收集轮原话是整句，联系人之类字段词有误伤
        风险；唯一命中由 project_choice 语义映射通道兜底）。候选只认名下项目。
        """
        if not state.ticket_collecting or state.pending_prefill_project:
            return
        query = (request.query or "").strip()
        if len(query) < 2:
            return
        if state.ambiguous_project_candidates:
            _conf = self._match_project_mention(
                query, state.ambiguous_project_candidates,
                all_names=await self._get_all_project_names())
            if _conf:
                state.mentioned_project = _conf
                state.ambiguous_project_candidates = []
                logger.info(f"[mention] 收集轮歧义确认: {query!r} → {_conf['name']}")
            return
        if state.mentioned_project:
            return
        try:
            _pool = await self._get_user_projects(request.created_by) or []
        except Exception:
            _pool = []
        _amb = self._ambiguous_project_candidates(query, _pool)
        if not _amb:
            return
        try:
            _recent = await self._get_recent_ticket_projects(request.created_by)
        except Exception:
            _recent = []
        _amb = self._cap_ambiguous_candidates(
            _amb, [p.get("name") or "" for p in _recent])
        state.ambiguous_project_candidates = _amb
        logger.info(f"[mention] 收集轮项目提及歧义({len(_amb)}候选)，反问: {query!r}")

    async def _resolve_project(self, raw_name: str) -> Optional[ProjectMatch]:
        """将用户输入的项目名匹配到 helpdesk_724.project 标准名。

        单候选直接返回，多候选调 LLM 裁决，无匹配返回 None。
        返回 ProjectMatch（含 .name 和 .code），方便上游同时拿到项目名和 project_id。
        """
        if not raw_name or not raw_name.strip():
            return None
        try:
            matcher = get_project_matcher()
            if not await matcher.ensure_loaded():
                logger.warning("[pipeline] project DB unavailable")
                return None
            user = raw_name.strip()
            candidates = await matcher.get_candidates_async(user, min_score=0.55)
            if not candidates:
                # 诊断：看下所有项目的得分情况（阈值降到 0.3 拉候选）
                _all = matcher.get_candidates(user, min_score=0.3, top_n=5)
                _top = [(c.name, f"{c.score:.2f}") for c in _all]
                logger.info(
                    f"[pipeline] 无匹配项目(≥0.7): '{user}' "
                    f"(项目库共 {len(matcher._projects)} 条, top5候选={_top})"
                )
                return None
            if len(candidates) == 1:
                # 展示全部接近候选，方便理解为什么选了这个而非其他
                _nearby = matcher.get_candidates(user, min_score=0.3, top_n=5)
                _all_scored = [(c.name, c.code, f"{c.score:.3f}") for c in _nearby]
                logger.info(
                    f"[pipeline] 项目直配: '{user}' → '{candidates[0].name}' "
                    f"(≥0.7候选={len(candidates)}, ≥0.3候选={_all_scored})"
                )
                # code 为空 → 无效条目（如 DB 里的占位行），不算有效匹配
                if not (candidates[0].code or "").strip():
                    logger.info(f"[pipeline] 匹配到的 '{candidates[0].name}' code 为空，视为无效匹配")
                    return None
                return candidates[0]
            # 多个候选 → LLM 裁决
            await self._ensure_clients()
            lines = [f"{i+1}. {c.name}（编号: {c.code}）" for i, c in enumerate(candidates)]
            prompt = (
                f"用户输入的项目名：{user}\n\n"
                f"候选项目列表：\n" + "\n".join(lines) + "\n\n"
                f"请判断用户最可能指的是哪个项目。只输出数字序号（如 1），"
                f"如果都不匹配则输出 0。只输出一个数字，不要其他内容。"
            )
            raw = await self._llm_client.complete(prompt=prompt, max_tokens=5, temperature=0)
            choice = re.search(r'\d+', raw)
            idx = int(choice.group()) if choice else 0
            if 1 <= idx <= len(candidates):
                _scored = [(c.name, c.code, f"{c.score:.3f}") for c in candidates]
                logger.info(
                    f"[pipeline] LLM 裁决项目: '{user}' → #{idx} '{candidates[idx-1].name}' "
                    f"(≥0.7候选={_scored})"
                )
                return candidates[idx - 1]
            logger.info(f"[pipeline] LLM 无法裁决项目 '{user}'")
            return None
        except Exception as e:
            logger.warning(f"[pipeline] project matching failed: {e}")
            return None

    async def _finalize_diagnosis(self, session_id: str, state: AgentState,
                                    thinking: str, action: str, message: str,
                                    streaming: bool = False,
                                    vehicle_choices: Optional[List[str]] = None) -> dict:
        # 回答出口统一清洗 KB 图片 URL：LLM 偶发产出缺 /media/ 的坏 URL
        # （如 .../manual/image111.png），静态挂载 404 → 前端渲染成横线/丢图。
        # 在落盘/返回前补回 /media/，幂等且不误伤已正确的 URL。
        message = self._cleanup_kb_image_urls(message)
        # 再拦白名单外图片（先修复 /media/ 缺段再比对，两种清洗顺序不能反）
        message = self._strip_unknown_kb_images(message, session_id)
        # 专有名词保真兜底：模型偶发把用户原话里的姓名/型号等写成形近字（1615 实锤），
        # 落库/返回前按本轮保护词再校一遍，前端 token 流由 run_stream 包装同步修正。
        try:
            _noun_terms = await self._consume_noun_guard_terms(session_id)
            if _noun_terms and message:
                _noun_guard = ProperNounGuard(_noun_terms)
                _noun_fixed = _noun_guard.fix_text(message)
                if _noun_fixed != message:
                    logger.info(
                        f"[noun_guard] 修正回答中疑似写错的专有名词: session={session_id}, "
                        f"pairs={_noun_guard.replacements[:5]}")
                    message = _noun_fixed
        except Exception as e:  # noqa: BLE001 校验异常不影响正常落库/返回
            logger.warning(f"[noun_guard] 最终校验失败（忽略）: {e}")

        # 手动添加 turn + 更新 agent_state，一次 save_memory 完成。
        # 不再手工截断 turns：交给 save_memory 统一截断并按丢弃条数前移
        # context_start（手工截断会让 save_memory 看不到 dropped，下标每轮偏 1，
        # 与 1211 空对话事故同源，缓存恢复/收集轮会持续漏看上一句）。
        memory = await self._memory_manager.get_memory(session_id)
        # 工单操作边界兜底：用户要求「帮我撤回/改派/关闭…」时，模型谎称已受理/
        # 将代办的回复会落库并展示给用户；落盘前按本轮用户消息做机械拦截。
        try:
            _last_user_q = ""
            for _turn in reversed(memory.turns or []):
                if isinstance(_turn, dict) and _turn.get("role") == "user":
                    _last_user_q = str(_turn.get("content") or "")
                    break
            if _last_user_q and message:
                message = guard_fake_ticket_action_claim(message, _last_user_q)
        except Exception as e:  # noqa: BLE001 边界校验异常不影响正常落库
            logger.warning(f"[ticket_action_guard] 落盘兜底校验失败（忽略）: {e}")
        memory.turns.append({"role": "assistant", "content": message})
        # 保护并发：prepare_ticket 可能在流式输出期间写入了状态，但本回合也可能
        # 刚更新过 required_fields/collecting（reset_ticket、新收集轮）。用回合
        # 起点快照区分：本回合改过的字段以 state 为准，没改过的才吸收外部写入。
        _existing = memory.metadata.get("agent_state", {}) or {}
        _base = getattr(state, "_finalize_base", None)

        def _unchanged(key: str, current):
            # 无快照（prepare/quick 直调）→ 沿用旧的并发保护；有快照 → 只吸收
            # 外部写入，不能用回合前旧值覆盖本回合更新。
            return True if _base is None else current == _base.get(key)

        if _existing.get("ticket_collecting") and _unchanged(
                "ticket_collecting", list(state.ticket_collecting or [])):
            state.ticket_collecting = _existing["ticket_collecting"]
        if _existing.get("required_fields") is not None and _unchanged(
                "required_fields", state.required_fields):
            # 空 dict 也代表「已决定无需补字段」，不能用 truthy 判断吞回 None
            state.required_fields = _existing["required_fields"]
        if _existing.get("collect_rounds") is not None and _unchanged(
                "collect_rounds", int(state.collect_rounds or 0)):
            # 取 max：阻塞路径的 +1（ticket_collecting 每轮递增）必须先落盘才进
            # _finalize_diagnosis，否则这里会被内存里的旧值覆盖，安全阀不触发。
            state.collect_rounds = max(state.collect_rounds, int(_existing.get("collect_rounds") or 0))
        _save_agent_state(memory, state)
        # 车型模式 last_choices 记账（0930）：本轮出了选项 → 覆盖记录（下轮
        # prompt 注入还原/不重复出题规则）；本轮没出 → 清除（防陈旧选项长期
        # 充当依据）。常规会话无 vehicle_mode 键，零开销。
        _vm = memory.metadata.get("vehicle_mode") or {}
        if _vm.get("model"):
            if vehicle_choices:
                _vm["last_choices"] = vehicle_choices
            else:
                _vm.pop("last_choices", None)
            memory.metadata["vehicle_mode"] = _vm
        await self._memory_manager.save_memory(memory)

        # MySQL 双写已禁用：会话管理统一走前端 → backend /api/call/conversations
        # （原 conversation_store.save_message 会创建 title="新会话" 的冗余会话记录）
        # try:
        #     from ai.core.conversation_store import save_message
        #     logger.info(f"[persist] 开始 MySQL 写入 assistant 消息: session={session_id[:16]}, len={len(message)}")
        #     msg_id = await asyncio.to_thread(
        #         save_message, session_id=session_id, role="assistant",
        #         content=message, user_id="",
        #     )
        #     logger.info(f"[persist] assistant 消息已写入 MySQL: msg_id={msg_id}, session={session_id[:16]}")
        # except Exception as e:
        #     logger.error(f"[persist] MySQL 写入失败: session={session_id[:16]}, error={e}", exc_info=True)

        # 第2轮及以后对话结束生成标题（真正 fire-and-forget：后台异步生成，不阻塞
        # 结果返回。注释早有此意，此前实现误写成 await，实测每轮阻塞 ~2s）。
        # 快照 turns + 独立 metadata，后台任务不碰主 memory 对象，避免并发读写干扰。
        title = ""
        # 标题生成节奏：首轮(round 1)生成一次,之后每两轮(3/5/7...)再生成一次。
        # 覆盖式更新:标题跟随对话最新内容演进,异步后台执行不阻塞回复流。
        if state.diagnosis_rounds >= 1 and state.diagnosis_rounds % 2 == 1:
            from types import SimpleNamespace
            _snap = SimpleNamespace(
                session_id=memory.session_id,
                turns=[dict(t) for t in memory.turns],
                metadata={},
            )

            async def _title_bg():
                try:
                    # 标题是轻量任务,走 deepseek flash(意图同款客户端):
                    # 便宜、快、不受中转站抽风影响(此前用主 LLM 时,gpt-5 走
                    # Responses API 的解析 bug 直接把标题干崩过)
                    _title_llm = await get_intent_client()
                    _t = await _generate_title(_title_llm, _snap)
                    if not _t:
                        return ""
                    logger.info(f"[title] 异步生成结果: {_t!r}")
                    # 写回主 memory（随下一次 save_memory 落盘；若本轮已保存，
                    # 下轮会重新生成一次——代价是偶发一次 2s 调用，可接受）
                    memory.metadata["title"] = _t
                    from ai.core.conversation_store import rename_conversation
                    rename_conversation(memory.session_id, _t)
                    logger.info(f"[title] DB 已同步: session={memory.session_id}, title={_t}")
                    return _t
                except Exception as e:
                    logger.warning(f"[title] 异步标题生成失败: {e}")
                    return ""

            logger.info(f"[title] 后台生成: round={state.diagnosis_rounds}, turns={len(memory.turns)}")
            _task = asyncio.create_task(_title_bg())
            # 注册给 SSE 生产者:流结束后等它落地,补发 event: title 给前端
            # (前端 ChatPanel 靠 title 事件刷新会话标题;异步化后 result.title
            # 恒为空,不补发前端就永远显示「新建会话」)
            if not hasattr(self, "_pending_title_tasks"):
                self._pending_title_tasks = {}
            self._pending_title_tasks[memory.session_id] = _task

        return {
            "type": "diagnosis",
            "thinking": thinking,
            "action": action,
            "message": message,
            "agent_state": _agent_state_summary(state),
            "title": title,
            "_tokens_streamed": streaming,
        }

    # ================================================================
    # ================================================================
    # 工具循环分支（阶段1/2 基建，0903 平移至 tool_loop_branches.py，
    # 此处薄转发保持调用点不变；开关 AI_TICKET_TOOL_LOOP / AI_DIAGNOSIS_TOOL_LOOP）
    # ================================================================
    async def _ticket_tool_loop_branch(self, request, state, memory):
        from ai.agents.AiDiagnosisPlatform.tool_loop_branches import (
            ticket_tool_loop_branch)
        async for ev in ticket_tool_loop_branch(self, request, state, memory):
            yield ev

    async def _diagnosis_tool_loop_branch(self, request, state, memory,
                                          expose_code: bool = True):
        from ai.agents.AiDiagnosisPlatform.tool_loop_branches import (
            diagnosis_tool_loop_branch)
        async for ev in diagnosis_tool_loop_branch(
                self, request, state, memory, expose_code=expose_code):
            yield ev

    # ================================================================
    # 诊断/闲聊单轮分支（无工具往返）：服务端检索 + 1 次 LLM 直接回答
    # ================================================================
    async def _diagnosis_oneshot_branch(self, request: DiagnosisRequest, state: AgentState,
                                        memory, reference_docs: str = "",
                                        fill_problem_summary: bool = False,
                                        *,
                                        buffer_output: bool = False,
                                        guard_evidence: Optional[list] = None):
        """诊断与闲聊共用：一次 LLM 调用直接出答案，不再有工具往返。

        检索由服务端完成（三路检索与意图分类并发，100-400ms），结果直接
        塞进小 prompt——LLM 不再自主换词检索。诊断每轮从「意图 + 2 次 LLM」
        降为「意图 + 1 次 LLM」。问候/闲聊轮同样走这里（reference_docs 为空）。
        """
        yield {"event": "status", "data": {"stage": "analyzing", "round": state.diagnosis_rounds}}
        t0 = time.perf_counter()

        _conv = self._format_conversation(
            memory, from_turn=state.context_start, max_turns=8)
        # 用户身份块置顶（0904 生产实锤：「我是谁」判 courtesy 走此分支，
        # 画像解析成功却因 prompt 未注入而答「不知道你是谁」）。闲聊/诊断
        # 单轮共用此分支，与 _session_state_block 同一置顶纪律；无画像空串。
        system_prompt = (
            _user_profile_block(state)
            + "你是「摇人吧」微信服务号的 AI 诊断助手 U老师，面向 AGV/AMR 行业，"
            "像一位经验丰富的现场工程师在微信上帮用户解决问题。\n"
            "语气与风格：\n"
            "- 语气自然、口语化，先一句话回应问题本身（能解决/是什么/要查什么），"
            "再给具体内容，不要公文腔、不要机械罗列\n"
            "- 步骤要具体可执行：说清在哪个页面、点什么、填什么，必要时一句话说为什么\n"
            "- 禁止开发内部术语：不要出现 commit、函数名、参数名、模块名、分支、回滚等词，"
            "涉及系统内部变更时说「调度系统的行为变了」这类用户能懂的话\n"
            "- 结尾自然收尾即可，不要每条回复都以「建议转工单」结尾\n"
            "规则：\n"
            "- 🔴 回答结构按问题类型分：\n"
            "  · 故障/异常排查类（用户在描述现象、要定位原因）：先一段简短分析——把用户"
            "描述的现象与知识库资料对照，说明符合哪种情况、最可能的原因是什么、为什么；"
            "资料与现象对不上时在分析里明说，不要硬套资料。分析后再给结论和具体步骤。\n"
            "  · 操作/配置/使用咨询类（怎么做、怎么配、在哪设置、流程是什么）：直接给"
            "结论和操作步骤，开头一句话点明这个操作在哪个功能模块、分几部分即可，"
            "不要写分析段。\n"
            "  · 概念解释、信息查询、闲聊问候：直接回答。\n"
            "  分析段要短（两三句），是对照判断，不是复述资料原文\n"
            + PROPER_NOUN_PROMPT_RULE
            + "- 🔴 对话里「图片主要内容为：…」是图像识别生成的画面转述，不是用户亲口说的话："
            "识别可能出错，其中的推测措辞（可能/疑似）不是事实，与用户文字矛盾时以用户文字为准；"
            "用户只发图没配文字时要基于画面可见内容直接分析或说明（不要只回「截图已看到」）：先判断是查图上的错、"
            "问界面怎么操作还是告知现场情况，能判断就给出简短分析/结论/操作说明并指出需补充什么；"
            "画面信息确实不足时先点出看到了什么，再问一个聚焦的确认问题；描述里没有报错提示时禁止自行推测故障\n"
            "- 回答操作步骤、错误码含义、故障排查等问题时，基于下方提供的知识库内容作答，禁止编造步骤\n"
            "- 🔴 多份资料都相关时按问题类型选回答主体：用户问某设备**如何完成某个流程**"
            "（上线/配置/恢复/激活等动作类问题），完整描述该流程步骤的资料是主体答案；"
            "其他资料（同设备的单项功能开关、零散问答）不是流程答案，不进主体，"
            "至多结尾一句话提及可补充——禁止反客为主拿单项配置资料充当流程答案\n"
            "- 🔴 分清资料的产品侧（回答前先判断）：知识库资料分属两侧——我们的产品"
            "（手册/FAQ/诊断卡/服务号等标签：调度系统与服务号平台的功能、页面操作、平台配置）"
            "和车端（🚗 车端标签：机器人本体上的软件与硬件，包括车上运行的程序、车端日志文件、"
            "标定与配置文件）。用户问题指向哪一侧，答案主体就用哪一侧的资料；另一侧的资料"
            "至多做辅助衔接，衔接时明确说明该步骤属于哪一侧的操作，"
            "严禁把另一侧的操作流程当作答案主体\n"
            "- 检索内容必须真的包含问题所问的定义/步骤/参数才能作答：话题沾边但没给出所问内容时，"
            "如实说手册没写这部分，可以给通用排查方向，禁止基于沾边内容推测编造\n"
            "- 🔴 界面位置必须出自检索原文：指引用户「在哪个页面/菜单查看或操作某功能」时，"
            "该位置必须是检索资料里写明的；资料分开描述不同功能模块时，禁止把一个模块的内容"
            "安到另一个模块描述的界面上——功能属于无界面的后台模块时不能指引用户去任何页面查看；"
            "资料没写位置就直说手册里没有，禁止凭常识推测页面路径\n"
            "- 知识库对不同的角色/身份/前提给出不同步骤时（如「USP研发」「实施」、"
            "自研车/第三方车），必须按原文的角色名称分开列出各自的完整步骤，"
            "禁止合并成一套步骤，禁止改写角色名称\n"
            "- 知识库对同一功能给出多种模式/方案时（如车随梯/车不随梯、自研车/第三方车），"
            "分别列出各模式的要点并说明差异，不要只给一套通用步骤\n"
            "- 🔴 知识库把不同品牌/车型写成并列小节时，按用户提到的品牌/车型选择对应小节作答；"
            "其他小节里出现的同名字段、示例值或截图示例（比如示例配置里出现的另一个品牌名）"
            "只能算该小节的示例，不能据此把两个品牌等同，也不能把该小节的操作流程套到另一个品牌上\n"
            "- 回答时直接给出结论和排查步骤，不要出现「根据知识库」「根据检索结果」"
            "这类来源性开场白——用户不需要知道信息来源\n"
            "- 开场也不要复述用户问题里已知的前提（用户问「怎么激活License」，"
            "就别先说「部署完成后需要激活License」这种废话），"
            "直接进入步骤或关键区分\n"
            "- 不要复述知识库的章节号/文档编号（如「5.13」「9.4」这类数字编号），"
            "步骤的组织和衔接用自己的话，但资料里的页面/菜单/按钮名称和参数值必须"
            "照抄原文，禁止换成同义说法（用户要按名称找到入口，改写会找不到）\n"
            "- 🔴 知识库内容中的 ![](url) 是操作界面截图：与当前问题直接相关的截图，"
            "必须用 ![说明](url) 格式引用到回复中**所属步骤**下面——多个步骤各有截图时"
            "逐步骤配图，禁止只配第一张、禁止全部省略；带截图的步骤丢了截图，用户就"
            "不知道界面长什么样，视为不完整回答。与问题无关的图片一律不要带。"
            "介绍产品/车型时，知识库中若有该产品的图片，必须用 ![说明](url) 引用，不要省略\n"
            "- 回答控制在 600 字以内（含分析段），步骤/操作类回答以完整覆盖资料的步骤"
            "和截图为前提，控制在 1200 字以内；压缩时删修饰词和重复说明，"
            "🔴 绝不删步骤、参数值、界面名称和截图引用（防止被截断）\n"
            "- 知识库内容没有覆盖时，才如实说明手册未收录这一部分，给出通用排查方向；"
            "用户问题确实需要人工处理时才提转工单，语气自然"
            "（如「这个问题要现场看的话，可以转工单，我来帮你提」）\n"
            "- 用户省略式追问（「然后呢」「第一步好了」「接着怎么做」）时，"
            "承接最近对话的进度继续讲下一步，不要当成全新问题、不要说未收录\n"
            "- 不要问项目名称（项目由用户在确认弹窗里选择）\n"
            "- 🔴 能力边界：你没有任何系统操作能力——不能注册/创建/重置账号、不能改平台"
            "配置、不能发通知、不能操作车辆或工单状态。知识库里描述的平台功能"
            "（如「输入姓名即完成注册」）是平台自身的机制，**不是你能执行的**："
            "用户发出这类指令时，只说明平台会怎么处理、引导用户走正确入口，"
            "绝不声称「已完成/已注册/已创建/已提交」——你的话不产生任何系统动作\n"
            + TICKET_ACTION_BOUNDARY_RULE
            + "- 🔴 提单门槛：只有用户明确表达提单诉求（“转工单”“提单”“帮我建单”）"
            "才进入提单话题；用户只是咨询、提问、描述需求或粘贴工单标题时正常答疑，"
            "绝不自行启动提单或字段收集；判断适合转工单时最多在结尾加一句"
            "「需要的话我可以帮你转工单」\n"
            "- 🔴 正文只写给用户看的最终答复本身：任何自我判断过程、意图分析、"
            "对上面规则的执行说明都禁止出现在正文里——不要先分析用户属于什么情况"
            "再给结论，直接给用户要的结论和内容\n"
            "- 用户明确表达提单诉求时，自然引导：「可以说“转工单”，我来帮你提单」\n"
        )
        # 用户显式/隐式引用的历史工单（确保所有 oneshot 分支都能看到；若检索资料块
        # 已包含同一份上下文则不重复注入）。工具面板「引用历史工单」走这里仍有效。
        if (getattr(state, "ticket_ref_context", "")
                and state.ticket_ref_context not in (reference_docs or "")):
            system_prompt += (
                "\n## 用户引用的历史工单（系统已查到，回答/提单基于此内容，"
                "不要说无法查看；可能有多张，按 #工单号区分，不要把不同工单的内容混用；"
                "但只能查看不能操作）\n"
                + state.ticket_ref_context + TICKET_REF_READONLY_NOTE + "\n")
        # 语言直出（ORS-1250）：非中文用户（网页版海外客户）按浏览器语言回答；
        # zh/空不注入（默认行为不变）。指令内容由 _language_directive 纯函数生成，可单测。
        system_prompt += _language_directive(request.language, request.query)
        if reference_docs and reference_docs != "（跳过检索）":
            user_msg = (
                f"知识库检索结果：\n{reference_docs}\n\n"
                f"以下是最近对话（供参考）：\n{_conv}\n\n本轮用户消息：{request.query}"
            )
        else:
            user_msg = f"以下是最近对话（供参考）：\n{_conv}\n\n本轮用户消息：{request.query}"
        logger.info(f"[diag_oneshot] prompt: system={len(system_prompt)} "
                    f"user={len(user_msg)} chars: session={request.session_id}")

        final_text = ""
        streamed = False
        # 调用过代码工具的轮次：正文先缓冲，待输出守卫检查/重写后再下发（不暴露源码/路径/注释）
        _need_guard = bool(buffer_output or guard_evidence)
        try:
            async with asyncio.timeout(90.0):
                async for token in self._llm_client.stream(
                        prompt=user_msg, system_prompt=system_prompt,
                        max_tokens=4000, temperature=0.2):
                    final_text += token
                    if _need_guard:
                        continue
                    streamed = True
                    yield {"event": "token", "data": token}
        except (asyncio.TimeoutError, Exception) as e:
            logger.warning(f"[diag_oneshot] 诊断单轮失败: session={request.session_id}, err={e}")
            yield {"event": "status", "data": {"stage": "submit_failed", "error": str(e)[:100]}}
            final_text = "诊断过程中出现异常，请稍后重试或联系管理员。"
            streamed = False

        if _need_guard and final_text:
            # 进度提示：校验/整理期间显示「正在整理结论…」，校验后一次性下发安全正文
            yield {"event": "status", "data": {
                "stage": "organizing", "label_key": "status_organizing",
                "label": "正在整理结论…"}}
            try:
                from ai.core.code_intel.audit import query_digest, write_audit
                from ai.core.code_intel.guard import sanitize_output
                _clean, _gres = sanitize_output(final_text, guard_evidence or [])
                if not _gres.ok:
                    _tools = []
                    for _e in (guard_evidence or []):
                        if isinstance(_e, dict) and _e.get("tool") not in _tools:
                            _tools.append(_e.get("tool"))
                    logger.warning(
                        f"[output_guard] 拦截/重写源码泄漏: session={request.session_id}, "
                        f"violations={_gres.violations}, action=redacted")
                    write_audit({
                        "kind": "output_guard",
                        "session_id": request.session_id,
                        "query": str(request.query or "")[:200],
                        "query_hash": query_digest(request.query),
                        "violations": _gres.violations,
                        "action": "redacted",
                        "tools": _tools,
                        "versions": sorted({
                            str(e.get("version") or e.get("to_version"))
                            for e in (guard_evidence or [])
                            if isinstance(e, dict) and (e.get("version") or e.get("to_version"))
                        }),
                    })
                final_text = _clean or final_text
            except Exception as e:  # noqa: BLE001 守卫异常不能中断回复
                logger.warning(f"[output_guard] 执行异常（降级安全话术）: {e}")
                final_text = (
                    "这个问题涉及内部实现细节，不便展示源码、文件路径或内部注释。"
                    "可以告诉我具体现象，我从功能层面帮你分析。")
            # 分块下发（保持前端打字机体验）
            for _i in range(0, len(final_text), 500):
                streamed = True
                yield {"event": "token", "data": final_text[_i:_i + 500]}

        logger.info(f"[diag_oneshot] 完成: session={request.session_id}, "
                    f"elapsed={round((time.perf_counter() - t0) * 1000)}ms, "
                    f"final_text_len={len(final_text)}, guarded={_need_guard}")
        if final_text and not streamed:
            yield {"event": "token", "data": final_text}
        # 提单问题上下文回填（0901）：本分支无工具调用，LLM 没机会通过
        # state_update 提炼 problem_summary——上一单提交后用户描述的新问题
        # 会一直缺 summary，后续「转工单」时草稿拿不到问题描述、多问一轮。
        # summary 为空时用本轮 query 填充；非空不覆盖（省略式追问不能顶掉
        # 已提炼的问题）。闸门（_can_submit）已不依赖 summary——回填纯为
        # 提单草稿供上下文。courtesy/问候调用点不传 fill_problem_summary。
        if fill_problem_summary and not (state.problem_summary or "").strip() \
                and (request.query or "").strip():
            state.problem_summary = request.query.strip()[:120]
            try:
                _save_agent_state(memory, state)
                await self._memory_manager.save_memory(memory)
                logger.info(f"[diag_oneshot] 回填 problem_summary（闭环保护放行）: "
                            f"session={request.session_id}")
            except Exception as e:
                logger.warning(f"[diag_oneshot] 回填 problem_summary 持久化失败: {e}")
        result_data = await self._finalize_diagnosis(
            request.session_id, state,
            thinking="", action="answer", message=final_text or "请稍后重试。",
            streaming=True)
        if result_data.get("title"):
            yield {"event": "title", "data": {"title": result_data["title"]}}
        yield {"event": "result", "data": result_data}

    # ================================================================
    # Agent 推理循环（同步）
    # ================================================================
    async def _agent_think(self, request: DiagnosisRequest, state: AgentState, memory) -> dict:
        """非流式包装：内部走 _agent_think_stream，收集结果后返回 dict。
        所有核心逻辑只在流式版本维护，避免双路径不同步。"""
        result_data = {}
        async for event in self._agent_think_stream(request, state, memory):
            if event["event"] == "result":
                result_data = event["data"]
        return result_data

    # ================================================================
    # 检索：用近期对话上下文，带简单内存缓存
    # ================================================================
    _CACHE_TTL = 300  # 秒：检索结果（含 rerank 精排）5 分钟内复用，重复/相近问题秒回

    async def _classify_intent(self, llm_client, raw_query: str, resolved_query: str,
                               context_turns: Optional[List[dict]] = None) -> str:
        """意图识别：三分类 courtesy / ticket / diagnosis。

        独立于主对话的快速分类（v4-flash 无思考，~1.5s），绝不阻塞诊断路径。
        ticket（提单意图）单独成类：识别出来后主循环跳过检索 + 精简 prompt + 关
        thinking，提单轮从 ~11s 压到 ~2s——用户已明确要提单，不需要查知识库和深度推理。

        context_turns：最近几轮对话（可选）。只看当前消息会误判多轮场景——
        「好的，我试试」单看是闲聊，但承接上一轮的排查就是诊断延续；
        「还是不行」单看无法归类。带上最近 2-3 轮让分类有上下文。
        """
        _ctx = ""
        if context_turns:
            lines = []
            for t in context_turns[-3:]:
                role = "用户" if (t.get("role") or "").lower() == "user" else "助手"
                c = (t.get("content") or "").strip()
                if c:
                    lines.append(f"{role}：{c[:150]}")
            if lines:
                _ctx = "以下是最近几轮对话（仅作上下文，你要判断的是最后一条消息的意图）：\n" \
                       + "\n".join(lines) + "\n\n"
        prompt = (
            f"{_ctx}"
            "判断下面用户消息的意图，只回复四个词之一：\n"
            "courtesy：寒暄/问候/闲聊/客套/表达感谢或情绪（如 你好、辛苦了、哈哈、谢谢、在吗）\n"
            "ticket：用户**明确提出提单诉求**——要我帮他转工单/提交工单/派单/找工程师处理"
            "（如 帮我转工单、提单吧、派单给XX、找个人给我配一下）。"
            "已经生成工单草稿后，用户对工单的**补充说明**（如「提给XX」「还有个补充，是XX时间发生的」「补充一下XX」）也属于 ticket。"
            "🔴 最近对话里刚生成过工单草稿/正在提单流程中时，用户的**取消/放弃/收尾话术**"
            "（如「算了」「不提了」「不用转了」「取消」「不要了」）也属于 ticket——"
            "这是工单流程内的话，必须走工单链路处理，不能判成 courtesy。"
            "仅仅是询问「工单怎么流转/工单是什么」这类流程咨询，以及**报告/吐槽「提单功能本身的问题」**"
            "（如 提单找不到项目、找不到处理人、提单弹窗报错、突然弹出工单草稿），"
            "都是要对服务号平台答疑诊断，**不算 ticket**，算 diagnosis；"
            "承接这类话题的回答（如被问何时开始时答「今天提单时出现的」）同样算 diagnosis。\n"
            "diagnosis：其他任何与设备、报错、故障、工作相关的求助或提问（如 AGV卡住、报错码、怎么办、工单流转流程是怎样的）；"
            "承接上文排查的追问、反馈（如「好的我试试」「还是不行」「这个呢」）也属于 diagnosis\n"
            "diagnosis_nokb：属于 diagnosis，但**本轮不需要查知识库**——仅限两种情况："
            "① 承接上文排查的续接/反馈/确认（如「然后呢」「下一步呢」「好的我试试」「还是不行」「可以了」），"
            "上文已给过资料，顺着对话继续即可；"
            "② 与设备/手册完全无关的通用对话（如「你是谁」「你能干什么」）。"
            "新故障/新参数/操作步骤/错误码/平台功能等问题一律输出 diagnosis（要查知识库）；"
            "🔴 拿不准时输出 diagnosis（宁可多查一次，也不要漏查）。\n"
            f"消息：{resolved_query or raw_query}\n"
            "意图："
        )
        try:
            answer = await llm_client.complete(
                prompt,
                system_prompt="你是意图分类器，只输出 courtesy / ticket / diagnosis / diagnosis_nokb，不要输出其他内容。",
                max_tokens=16,
                temperature=0.0,
                thinking=False,
            )
            intent = (answer or "").strip().lower()[:20]
            logger.debug(f"[intent] 分类结果: {intent!r} (raw={raw_query[:30]!r})")
            if "ticket" in intent:
                return "ticket"
            if "courtesy" in intent:
                return "courtesy"
            if "nokb" in intent:
                return "diagnosis_nokb"
            return "diagnosis"
        except Exception as e:
            # 意图识别失败/超时 → 一律当作诊断，不阻塞正常检索路径
            logger.warning(f"[intent] 识别失败，按诊断处理: {e}")
            return "diagnosis"

    async def _plan_tools(self, request: DiagnosisRequest, state: AgentState,
                          memory) -> tuple:
        """plan-and-execute 合并规划轮（AI_PLAN_EXECUTE=1）：flash + 原生 tool calling
        一次输出意图路由（route）+ 信息源工具组合，替代旧路径的两次 flash
        （意图分类 ∥ 乐观检索再规划）。

        返回 (intent, plan)：
          intent: "courtesy" | "ticket" | "diagnosis"（route 缺失/非法值 → diagnosis）
          plan:   [(name, args), ...]；无工具（寒暄/续接等）返回 []
        规划失败/超时 → ("diagnosis", [("search_kb", {"query": 原话})])，
        行为等价老路径的超时兜底 diagnosis + 原话检索。
        上下文带最近提交的工单号，让「我的工单怎么样」这类无号指代可判。
        """
        # 本地 Skill 工具（1204）：只把「前置条件满足」的技能暴露给规划器
        # （如科钛转换要求会话里有本人上传的 .json 附件），减少无关工具与 token。
        # 是否调用仍由 LLM 决定，不做关键词匹配。
        from ai.agents.AiDiagnosisPlatform.skills import SkillContext, skill_registry
        _skill_context = SkillContext(
            session_id=request.session_id,
            username=request.created_by or "",
            query=request.query,
            attachments=(memory.metadata.get("agent_state") or {}).get("attachments") or [],
        )
        try:
            _skill_tools = skill_registry.planner_tools(_skill_context)
            _skill_names = skill_registry.names()
        except Exception as e:  # noqa: BLE001 技能异常不能拖垮整轮规划
            logger.warning(f"[plan] 技能工具加载失败（忽略）: {type(e).__name__}: {e}")
            _skill_tools, _skill_names = [], set()
        _code_names: set = set()
        _code_tools: list = []
        try:
            from ai.core.code_intel.tools import (
                PLANNER_CODE_SCHEMAS, code_tools_ready,
            )
            if code_tools_ready(state, memory):
                _code_tools = list(PLANNER_CODE_SCHEMAS)
                _code_names = set(_CODE_INTEL_PLANNER_NAMES)
        except Exception as e:  # noqa: BLE001 代码工具加载失败不能拖垮常规问答
            logger.warning(f"[plan] 代码工具加载失败（忽略）: {type(e).__name__}: {e}")
        _tools = list(_PLANNER_TOOLS) + _code_tools + _skill_tools
        _ctx = ""
        lines = []
        for t in memory.turns[-4:]:
            role = "用户" if (t.get("role") or "").lower() == "user" else "助手"
            c = (t.get("content") or "").strip()
            if c:
                lines.append(f"{role}：{c[:200]}")
        if lines:
            _ctx += "以下是最近几轮对话（仅作上下文）：\n" + "\n".join(lines) + "\n"
        _lt = state.last_submitted_ticket or {}
        if _lt.get("ticket_id"):
            _ctx += (f"用户最近提交的工单：#{_lt['ticket_id']} "
                     f"{str(_lt.get('title') or '')[:60]}\n")
        _qt_state = state.quick_ticket or {}
        if _qt_state:
            _qt_summary = str(_qt_state.get("summary") or "").strip()
            if not _qt_summary:
                _ctx += ("当前快速提单状态：尚未生成草稿，正在等待用户补充问题描述。"
                         "若用户本轮取消/放弃/算了/不提了，route 判 courtesy 且不调用 quick_ticket。\n")
            elif not state.quick_project:
                _ctx += ("当前快速提单状态：尚未生成草稿，正在等待用户选择关联项目。"
                         "若用户本轮取消/放弃/算了/不提了，route 判 courtesy 且不调用 quick_ticket。\n")
            elif (_is_usp_product_project(state.quick_project)
                  and not _normalize_usp_version(state.quick_version)):
                _ctx += ("当前快速提单状态：尚未生成草稿，正在等待用户选择 USP 版本。"
                         "若用户本轮取消/放弃/算了/不提了，route 判 courtesy 且不调用 quick_ticket。\n")
        if getattr(state, "ticket_ref_context", ""):
            _ctx += (
                "用户已引用以下历史工单（回答或基于它们提扩展单时可作依据；"
                "可能有多张，按 #工单号区分；若用户要基于它们提扩展需求，"
                "quick_ticket 的 summary 可结合工单内容概括用户诉求，不算编造）：\n"
                + state.ticket_ref_context[:3000] + "\n")
        _ctx += f"\n本轮用户消息：{request.query}"
        try:
            from ai.core import get_intent_client
            _llm = await get_intent_client()
            resp = await asyncio.wait_for(_llm.complete_with_tools(
                tools=_tools, prompt=_ctx,
                system_prompt=_PLANNER_SYSTEM,
                max_tokens=400, temperature=0.0, thinking=False,
            ), timeout=6.0)
            intent = "diagnosis"
            plan = []
            mention_raw = ""
            mention_hit: Optional[dict] = None
            quick_args: Optional[dict] = None
            for tc in resp.get("tool_calls") or []:
                name = tc.get("name")
                if not isinstance(tc.get("arguments"), dict):
                    continue
                if name == "route":
                    v = str(tc["arguments"].get("intent") or "").strip().lower()
                    if v in ("courtesy", "ticket"):
                        intent = v
                elif name == "quick_ticket":
                    # 快速提单（ORS-1332）：只记录参数；路由在 quick 分支统一处理，
                    # 不在这里改写 intent（规划器偶发漏 route=ticket 时仍要能进快速单）。
                    quick_args = dict(tc["arguments"])
                elif name == "mention_project":
                    # 项目提及捕捉（0828 治本）：咨询轮 oneshot 无协议可挂，
                    # 规划器搭便车。校验与持久化在下方统一做。
                    mention_raw = str(tc["arguments"].get("project_name") or "").strip()
                elif name in ("search_kb", "lookup_ticket", "search_history_tickets",
                              "list_user_projects"):
                    plan.append((name, tc["arguments"]))
                elif name in _code_names:
                    plan.append((name, dict(tc["arguments"] or {})))
                elif name in _skill_names:
                    # LLM 规划器选中的本地技能（1204）：由 run_stream 确定性执行
                    plan.append((name, tc["arguments"]))
            logger.info(f"[plan] 规划结果: session={request.session_id}, "
                        f"intent={intent} tools={plan}"
                        + (f" mention={mention_raw!r}" if mention_raw else ""))
            if mention_raw and mention_raw.lower() != "last":
                # 反幻觉闸门（0904 生产实锤：规划 prompt 旧示例把平台名列为可报
                # 称呼，flash 对没提项目的话也报 mention，所有用户提单都被误预填
                # 平台测试项目）。schema 要求 project_name 照抄用户原话——不在
                # 本轮消息文字里 = 幻觉/从上下文串入，拒收（backfill 溯源门同款纪律）。
                if "".join(mention_raw.split()) not in "".join(request.query.split()):
                    logger.info(f"[mention] 拒收（原话不在本轮消息文字里）: {mention_raw!r}")
                    mention_raw = ""
            if mention_raw:
                if mention_raw.lower() == "last":
                    # 指代上一单项目（0828）：咨询轮说了指代再点按钮的场景——
                    # project_choice="last" 只在提单轮协议里，咨询轮靠规划器捕捉。
                    # 数据来自真实提交记录，无需校验池；上单无项目 → 忽略。
                    _lt = state.last_submitted_ticket or {}
                    _lt_name = str(_lt.get("project") or "").strip()
                    if _lt_name:
                        state.mentioned_project = {
                            "name": _lt_name,
                            "code": str(_lt.get("project_id") or "")}
                        mention_hit = state.mentioned_project
                        logger.info(f"[mention] 规划器捕捉上单项目指代: {_lt_name}")
                    else:
                        logger.info('[mention] 指代 last 但上单无项目记录，忽略')
                else:
                    try:
                        # 0829 用户钉死：匹配/反问候选只认名下项目（不混入编号题
                        # 候选等票史来源——票史项目可能已无权限，自动匹配不能给）
                        _pool = await self._get_user_projects(request.created_by) or []
                    except Exception:
                        _pool = []
                    # 歧义反问（0829）：唯一指代到 ≥2 个项目（如「安吉」→ 三个
                    # 安吉项目）→ 挂起候选供回答轮反问，不设 mentioned（宁拒收
                    # 不误判），plan 注入 project_disambiguate 资料块。
                    _amb = self._ambiguous_project_candidates(mention_raw, _pool)
                    if _amb:
                        try:
                            _recent = await self._get_recent_ticket_projects(
                                request.created_by)
                        except Exception:
                            _recent = []
                        _amb = self._cap_ambiguous_candidates(
                            _amb, [p.get("name") or "" for p in _recent])
                        state.ambiguous_project_candidates = _amb
                        plan.append(("project_disambiguate",
                                     {"candidates": _amb}))
                        logger.info(f"[mention] 项目提及歧义({len(_amb)}候选)，反问: "
                                    f"{mention_raw!r}")
                    else:
                        _hit = self._match_project_mention(
                            mention_raw, _pool,
                            all_names=await self._get_all_project_names())
                        if (_hit and _hit.get("name") == _USP_PRODUCT_NAME
                                and not _has_usp_project_attribution(mention_raw)):
                            logger.info(
                                f"[mention] 拒收 USP 项目提及（原话仅出现 usp 字样、"
                                f"未明确归属 USP）: mention={mention_raw!r}")
                            _hit = None
                        if _hit:
                            state.mentioned_project = _hit
                            state.ambiguous_project_candidates = []
                            mention_hit = _hit
                            logger.info(f"[mention] 规划器捕捉项目提及: "
                                        f"{mention_raw!r} → {_hit['name']}")
                        elif state.ambiguous_project_candidates:
                            # 挂起歧义期间本轮 mention 可能是候选池内的确认
                            # （用户回「中力智芯」「AGV-USP」等具体标识）→ 候选池
                            # 唯一命中即确认提升。
                            _conf = self._match_project_mention(
                                mention_raw, state.ambiguous_project_candidates,
                                all_names=await self._get_all_project_names())
                            if (_conf and _conf.get("name") == _USP_PRODUCT_NAME
                                    and not _has_usp_project_attribution(mention_raw)):
                                _conf = None
                            if _conf:
                                state.mentioned_project = _conf
                                state.ambiguous_project_candidates = []
                                mention_hit = _conf
                                logger.info(f"[mention] 歧义确认: {mention_raw!r} "
                                            f"→ {_conf['name']}")
                            else:
                                logger.info(f"[mention] 歧义未确认，继续挂起: "
                                            f"{mention_raw!r}")
                        else:
                            logger.info(f"[mention] 提及未命中，忽略: {mention_raw!r}")
            # 挂起的歧义候选跨轮持续注入反问（用户还没确认/还没转移话题），保证
            # 后续轮回答仍能看到候选；用户已转移话题由反问话术兜底不再追问。
            if state.ambiguous_project_candidates and not any(
                    n == "project_disambiguate" for n, _ in plan):
                plan.append(("project_disambiguate",
                             {"candidates": state.ambiguous_project_candidates}))
            if quick_args:
                # 快速提单优先：即使规划器 route 漏判 ticket，也按提单处理
                intent = "ticket"
                plan.insert(0, ("quick_ticket", quick_args))
                # 同轮 planner 捕捉到的项目（含简称唯一命中/上单指代）→ 快速
                # 分支直接用，跳过项目题（与普通提单的提及预填同一套校验）。
                if mention_hit:
                    plan.append(("quick_project_hint", mention_hit))
                logger.info(f"[plan] 快速提单: session={request.session_id}, "
                            f"type={quick_args.get('ticket_type')!r}, "
                            f"summary={str(quick_args.get('summary') or '')[:40]!r}"
                            + (f", project_hint={mention_hit.get('name')!r}"
                               if mention_hit else ""))
            # 服务端兜底：诊断场景只要本轮要查知识库/历史工单，且规划器没选任何代码工具，
            # 自动补一次 search_code（模型可继续按需选更精确的 lookup_fact/diff）。
            # 不依赖模型「愿不愿意」触发，也不做关键词路由；纯闲聊/提单/短续接不补。
            if (intent == "diagnosis"
                    and _code_names
                    and not any(n in _code_names for n, _ in plan)
                    and any(n in ("search_kb", "search_history_tickets") for n, _ in plan)):
                plan.append(("search_code", {"query": request.query}))
                logger.info(f"[plan] 诊断资料查询未选代码工具，自动补查 search_code: "
                            f"session={request.session_id}")
            return intent, plan
        except Exception as e:
            logger.warning(f"[plan] 规划失败，兜底 diagnosis+原话检索: {e}")
            return "diagnosis", [("search_kb", {"query": request.query})]

    async def _execute_plan_tools(self, session_id: str, state: AgentState,
                                  plan: list, created_by: str = "",
                                  query: str = "",
                                  context_turns: Optional[List[dict]] = None,
                                  code_runtime=None,
                                  on_status=None) -> str:
        """并行执行规划工具，拼成回答轮资料块（检索结果 + 工单内容）。

        lookup_ticket 命中后挂 state.ticket_ref_context（@# 预查挂过同号则复用），
        让后续轮主链路仍可引用该工单。
        gap 修复：@# 预查挂过 state 但规划没输出 lookup_ticket 时（如规划漏判），
        预查内容也拼进资料块——否则 oneshot 分支不读 state，工单内容本轮不可达。
        代码工具在主流式路径由 _agent_think_stream 单独流式执行（带实时 status 事件），
        这里保留直接调用能力（单测/其他入口）并带预算与输出证据。
        """
        code_plan = [
            (n, a or {}) for n, a in (plan or [])
            if n in _CODE_INTEL_TOOL_NAMES
        ]
        plan = [
            (n, a) for n, a in (plan or [])
            if n not in _CODE_INTEL_TOOL_NAMES
        ]
        if not plan and not code_plan:
            if state.ticket_ref_context:
                return ("用户询问/引用的工单（可能有多张，按 #工单号区分、不要混用；"
                        "系统已查到，回答工单相关问题基于此内容，"
                        "不要说无法查看；但只能查看不能操作）：\n"
                        + state.ticket_ref_context + TICKET_REF_READONLY_NOTE)
            return ""

        async def _run_one(name: str, args: dict):
            try:
                if name == "search_kb":
                    q = str(args.get("query") or "").strip()
                    if not q:
                        return name, ""
                    docs = await self._retrieve_with_context(
                        session_id, state, context_turns=context_turns,
                        query_override=q, current_query=query)
                    return name, docs
                if name == "lookup_ticket":
                    raw_no = args.get("ticket_no")
                    if raw_no is None or str(raw_no).strip() == "":
                        # 无号形态：查「我的工单」清单（身份只认登录用户，
                        # LLM 无参数可指定他人；查询失败降级为空清单文案）
                        if not (created_by or "").strip():
                            return "lookup_ticket_list", (
                                "【用户名下工单】当前请求未携带登录身份，无法查询工单"
                                "清单。请一句话告知用户需登录后使用，不要编造任何"
                                "工单内容。")
                        only_open = bool(args.get("only_open"))
                        tickets, total = await self._get_user_tickets(
                            created_by, only_open)
                        return "lookup_ticket_list", self._format_user_tickets_block(
                            tickets, total, only_open)
                    no = str(raw_no).strip()
                    if not no.isdigit():
                        return name, ""
                    # ORS-985 原话溯源门：查单号必须出现在用户本轮原话里。
                    # 规划会从上下文联想（985 实锤：用户答项目题序号「2」，规划
                    # 从上一单回执气泡里抓了 AI 号 86636 当查询号），带偏主 LLM。
                    # 用户真要查单必然报出号；上下文里有但原话没有的号=联想，拒查。
                    if query and no not in query:
                        logger.warning(
                            f"[plan_exec] lookup_ticket 号 {no} 不在用户原话里，"
                            f"判定为上下文联想，拒查: session={session_id}")
                        return name, ""
                    _cur = state.ticket_ref_context or ""
                    _cached_block = _find_ticket_ref_block(state, no)
                    if _cached_block:
                        return name, _cached_block  # 已注入过同号（预查/多引用），复用不重查
                    if _cur.startswith(f"#{no}（"):
                        return name, _cur  # 已查过但未找到/无权限
                    content = await _lookup_ticket_ref(no, created_by)
                    if content:
                        if state.reference_tickets:
                            # 已显式引用多张工单：额外查到的工单追加进上下文，不覆盖已有引用
                            if content not in (state.ticket_ref_context or ""):
                                state.ticket_ref_context = (
                                    f"{state.ticket_ref_context}\n\n{content}"
                                    if state.ticket_ref_context else content)
                        else:
                            state.ticket_ref_context = content
                    return name, content
                if name == "search_history_tickets":
                    q = str(args.get("query") or "").strip()
                    if not q or not hasattr(self._retriever,
                                            "retrieve_task_resolutions"):
                        return name, ""
                    try:
                        rs = await self._retriever.retrieve_task_resolutions(
                            q, top_k=3)
                    except Exception as e:
                        logger.warning(f"[plan_exec] 历史工单检索失败: {e}")
                        return name, ""
                    if not rs:
                        return name, ""
                    # 隐私边界：只透出问题/根因/解决（payload 顶层字段），
                    # 评论原文（comments_text）不进用户可见链路
                    _ver_label = {"confirmed": "已验证可靠", "recurred": "曾复发，仅供参考",
                                  "rejected": "⚠️已被推翻，勿采信"}
                    _items = []
                    for x in rs:
                        _ver = _ver_label.get(getattr(x, "verified", "") or "", "")
                        _head = f"- 《{x.title}》" + (f"（{_ver}）" if _ver else "")
                        _items.append(f"{_head}\n{x.content}")
                    return name, (
                        "【历史工单经验】（公司工单沉淀库里相似问题的历史解决记录，"
                        "回答可参考其根因与解法，注明这是历史工单经验）\n"
                        + "\n".join(_items))
                if name == "list_user_projects":
                    # 身份只认请求的 created_by（登录用户），LLM 无参数可指定别人
                    try:
                        projects = await self._get_user_projects(created_by)
                    except Exception as e:
                        logger.warning(f"[plan_exec] 名下项目查询失败: {e}")
                        projects = []
                    return name, self._format_user_projects_block(projects)
                if name == "project_disambiguate":
                    _cs = args.get("candidates") or []
                    _names = "\n".join(f"- {c.get('name')}" for c in _cs
                                       if isinstance(c, dict))
                    return name, (
                        "【项目待确认】用户提到的项目存在多个候选，无法确定具体是"
                        "哪一个。请用自然语言**反问用户确认**（不要臆断选一个），"
                        "可简要列出候选帮用户区分；提示用户给出更具体的客户名或"
                        "项目关键词。若用户已给出明确项目名，或已转移话题不再提"
                        "项目，则**不要**再追问。候选：\n" + _names)
            except Exception as e:
                logger.warning(f"[plan_exec] 工具 {name} 执行失败: {e}")
            return name, ""

        results = await asyncio.gather(*[_run_one(n, a) for n, a in plan])
        kb_blocks = [c for k, c in results if k == "search_kb" and c]
        ticket_blocks = [c for k, c in results if k == "lookup_ticket" and c]
        ticket_list_blocks = [c for k, c in results
                              if k == "lookup_ticket_list" and c]
        history_blocks = [c for k, c in results
                          if k == "search_history_tickets" and c]
        disamb_blocks = [c for k, c in results if k == "project_disambiguate" and c]
        proj_blocks = [c for k, c in results if k == "list_user_projects" and c]
        parts = []
        if history_blocks:
            parts.append("\n\n".join(history_blocks))
        if kb_blocks:
            parts.append("\n\n".join(kb_blocks))
        if not ticket_blocks and state.ticket_ref_context:
            ticket_blocks = [state.ticket_ref_context]
        if ticket_blocks:
            parts.append("用户询问/引用的工单（可能有多张，按 #工单号区分、不要混用；"
                         "系统已查到，回答工单相关问题基于此内容，"
                         "不要说无法查看；但只能查看不能操作）：\n"
                         + "\n\n".join(ticket_blocks) + TICKET_REF_READONLY_NOTE)
        if ticket_list_blocks:
            parts.append("\n\n".join(ticket_list_blocks))
        if proj_blocks:
            parts.append("\n\n".join(proj_blocks))
        if disamb_blocks:
            parts.append("\n\n".join(disamb_blocks))
        if code_plan:
            try:
                from ai.core.code_intel.tools import (
                    CodeToolRuntime, format_result_for_model,
                )
                runtime = code_runtime or CodeToolRuntime(
                    session_id=session_id, query=query, emit_status=on_status)
                evidence = []
                for name, args in code_plan:
                    res = await runtime.execute(name, args)
                    parts.append(format_result_for_model(name, res))
                evidence = list(runtime.evidence)
                try:
                    state._code_tool_evidence = evidence
                except Exception:  # noqa: BLE001
                    pass
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[plan_exec] 代码工具执行失败: {e}")
        return "\n\n".join(parts)

    def _cancel_retrieval(self, retrieval_task: Optional[asyncio.Task]) -> None:
        """取消正在运行的检索任务（plan-execute 开时无乐观检索任务，None 直接返回）。

        cancel() 会让检索协程在下一个 await 点（rerank 等）抛出 CancelledError，
        外层立即继续；底层 thread pool 中已提交的 rerank 推理会跑完（尽力而为，不中断线程）。
        """
        if retrieval_task is None:
            return
        if not retrieval_task.done():
            retrieval_task.cancel()

    async def _web_search_reference(self, query: str, session_id: str = "") -> str:
        """联网搜索并格式化为 prompt 片段（1204）。

        用户开了「联网搜索」开关才会走到这里；AI_WEB_SEARCH_ENABLED 未开、
        provider 未配置、搜索失败或无结果 → 返回空串（降级为不联网，不阻断回答）。
        """
        try:
            from ai.core.web_search import (
                format_web_results, search_web, web_search_enabled)
        except Exception:  # noqa: BLE001
            return ""
        if not web_search_enabled():
            logger.info(f"[web_search] 灰度开关未开（AI_WEB_SEARCH_ENABLED），跳过: "
                        f"session={session_id}")
            return ""
        try:
            results = await search_web(query, llm_filter=True)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[web_search] 搜索失败，降级不联网: session={session_id} "
                           f"err={type(e).__name__}: {e}")
            return ""
        if not results:
            logger.info(f"[web_search] 无结果: session={session_id} query={query[:50]}")
            return ""
        logger.info(f"[web_search] 命中 {len(results)} 条: session={session_id} "
                    f"query={query[:50]}")
        return format_web_results(results)

    async def _version_reference_block(self, query: str, session_id: str,
                                       context_turns: Optional[List[dict]] = None) -> str:
        """always-on 版本参考块：本地 JSON 匹配，无强匹配返回空串。

        放在检索结果之后注入，让主 LLM 同时看到「排查资料 + 版本事实」；
        不改变任何路由，也不短路回答链路。
        """
        try:
            from ai.agents.AiDiagnosisPlatform.skills.usp_version_lookup import (
                build_reference_block,
            )
            return await asyncio.to_thread(
                build_reference_block, query, session_id, context_turns or [])
        except Exception as e:  # noqa: BLE001 版本增强失败不能影响正常回答
            logger.debug("[version] 版本参考生成失败: %s", e)
            return ""

    async def _with_version_reference(self, result: str, state: AgentState,
                                      session_id: str,
                                      context_turns: Optional[List[dict]] = None,
                                      query: str = "") -> str:
        """给检索结果追加 always-on 版本参考；已有标记则不重复。"""
        block = await self._version_reference_block(
            query or state.original_query, session_id, context_turns)
        if block and "【版本参考】" not in result:
            return f"{result}\n\n{block}"
        return result

    async def _retrieve_with_context(self, session_id: str, state: AgentState,
                                      context_turns: Optional[List[dict]] = None,
                                      query_override: str = "",
                                      current_query: str = "") -> str:
        t0 = time.perf_counter()
        logger.info(f"[retrieve] 进入检索: session={session_id}")
        try:
            # 意图判闲聊时由外部 cancel：检索在 await 点抛出 CancelledError，
            # 必须先于此处的宽泛 handler 退出（否则会落到下面 TimeoutError/ConnectionError 分支被当作失败）
            try:
                return await self._retrieve_inner(session_id, state, context_turns,
                                                  query_override=query_override,
                                                  current_query=current_query)
            except asyncio.CancelledError:
                logger.debug(f"[retrieve] 被意图取消: session={session_id}")
                raise
        except ServiceUnavailableError as e:
            logger.warning(f"[retrieve] ServiceUnavailable: {e}")
            logger.warning(f"检索服务不可用: session={session_id}, error={e}")
        except LowConfidenceError as e:
            thr = getattr(self, '_score_threshold', get_ai_config().retrieval_score_threshold)
            logger.warning(f"[retrieve] LowConfidence: score={e.confidence:.3f} threshold={thr}")
            logger.warning(f"检索置信度过低: session={session_id}, score={e.confidence:.3f}")
        except (asyncio.TimeoutError, ConnectionError, RetrieveEmptyError):
            logger.warning(f"[retrieve] 超时/失败: {(time.perf_counter() - t0) * 1000:.0f}ms")
            logger.warning(f"检索超时/失败: session={session_id}")
        return "（知识库检索失败，请告知用户当前系统检索异常、建议稍后重试或转工单处理，不要自己编造答案。）"

    async def _vehicle_mode_domains(self, session_id: str):
        """车辆定制模式的检索域配额；常规会话返回 (None, None)（走默认三域）。

        0930 收紧为**车型知识库定向过滤**：车型知识挂 company 域车型目录
        （kb/company/{车型}/ 平铺，payload sub_domain="{车型}"），检索
        company 域 + sub_domain 精确过滤——两重隔离：既不捞 team/cheduan
        老知识（通用域兜底已删，串味实锤），也不捞 company 域里其他产品线
        内容（xmover 等）。车型域空 = LLM 如实说手册未收录，宁缺勿串。

        ORS-1082 两处调整：
        ① 车型目录按模糊匹配解析成 model_dirs（可能多个目录），qdrant 过滤
           由 MatchValue 改 MatchAny（并集）；平铺目录（product_catalog 下
           66 款车型平铺）另有文件名白名单 model_files——检索层只能按
           sub_domain 过滤，型号级隔离只能在应用层做（_retrieve_inner 送
           prompt 前二次收窄，防 XQC 会话捞回 XFL/XCD 等其它车型资料）。
        ② 追加平台操作手册域（team/USP/*）：旧口径把检索域整体换成车型域，team 域的 USP 操作
           手册在车型会话里永远 0 命中——实测生产「问 USP 操作手册」只能答
           排查决策类散点、没有手册出处（team/USP/manual/manual.md 就在库里）。
           放行手册/诊断卡/页面导航/排查指引/平台错误码/FAQ/模块文档/术语表八类
           （取值清单来自生产集合 facet 实测，见下方注释），不放算法与翻译。

        返回 (domains, files_map)；常规会话返回 (None, None)。"""
        try:
            memory = await self._memory_manager.get_memory(session_id)
            vm = (getattr(memory, "metadata", None) or {}).get("vehicle_mode") or {}
        except Exception as e:
            logger.debug(f"[retrieve] vehicle_mode 读取失败按常规处理: {e}")
            return None, None
        model = str(vm.get("model") or "").strip()
        if not model:
            return None, None
        from qdrant_client import models as qmodels

        from ai.api.vehicle_mode import model_to_subpath
        # 车型串归一到大写再拼 sub_domain：kb 侧 sub_domain 是按磁盘目录名原样
        # 推出来的（kb_markdown 相对路径），目录名是大写，而档案表 model 存的是
        # 录入串、可能小写。不归一 → 过滤成空集（0930 实锤：小写 xqe 拼出
        # xqe/，qdrant 命中 0，company 域 0+0，开场类目除故障码外全部零
        # 召回，模型只能拿历史工单凑答案）。1010 起车型目录平铺（无 manual 层），
        # sub_domain 即车型串本身。
        #
        # ORS-1082：model_dirs = 模糊匹配解析出的目录（可多个，如车系目录 +
        # 平铺目录）；老会话没有这个键 → 回退单值（旧口径），升级前后老
        # session 行为不变。
        dirs = [str(d).strip() for d in (vm.get("model_dirs") or []) if str(d).strip()]
        # 1160 布局迁移兼容：升级前注册的会话存的是裸目录名（XQE），这里补成
        # vehicle_models/XQE 再进过滤，否则 sub_domain 对不上、命中恒 0。
        if dirs:
            from ai.api.vehicle_mode import normalize_model_dirs
            dirs = normalize_model_dirs(dirs) or dirs
        if not dirs:
            dirs = [model_to_subpath(model)]
        _filt = qmodels.Filter(must=[qmodels.FieldCondition(
            key="sub_domain", match=qmodels.MatchAny(any=dirs))])
        _domains = [("company", 8, _filt)]
        # 平台操作手册域（team）：车型会话里问「USP 操作手册/怎么配置/报了什么码」
        # 必须能捞到 team/USP/* 的手册本体，不能只有车型域。
        # 取值依据=生产 team_20261022_155207 集合 facet 实测的 sub_domain 清单：
        #   USP/error_codes 518 / USP/algorithm 221 / usp_cards 208 / USP/manual 138
        #   / USP/translation 107 / USP/faq 81 / ORS 80 / USP/troubleshooting 70
        #   / USP/overview 44 / USP/ui_pages 17 / USP/terminology 9
        # ⚠️ 目录名 ≠ sub_domain：诊断卡目录是 team/USP/diagnosis_cards/，入库
        # sub_domain 却是「usp_cards」（208 chunk）——只按目录名写过滤值会漏掉
        # 诊断卡，而「机器人问题诊断页」这类答案正出自它。
        # 有意排除：USP/algorithm（算法实现细节）、USP/translation（翻译对照）、
        # ORS（另一产品线）——与「操作手册」无关且会挤占检索名额。
        _team_filt = qmodels.Filter(must=[qmodels.FieldCondition(
            key="sub_domain", match=qmodels.MatchAny(any=[
                "USP/manual", "usp/manual",
                "usp_cards", "USP/diagnosis_cards",
                "USP/troubleshooting", "usp/troubleshooting",
                "USP/ui_pages", "usp/ui_pages",
                "USP/error_codes", "usp/error_codes",
                "USP/faq", "usp/faq",
                "USP/overview", "usp/overview",
                "USP/terminology", "usp/terminology",
            ]))])
        _domains.append(("team", 6, _team_filt))
        files_map = {str(k): [str(x) for x in (v or [])]
                     for k, v in (vm.get("model_files") or {}).items()}
        return _domains, (files_map or None)

    def _manual_entry(self, r) -> Optional[Dict[str, str]]:
        """检索命中 → 手册入口 {title, url}；非手册文件 → None（ORS-1082）。

        URL = {media_prefix}/kb/{domain}/{source_file}：source_file 是相对域
        目录的路径（company 域 "XQE/36_异常处理标准流程SOP.md"、team 域
        "USP/manual/manual.md"）。引导设施（分叉树/故障码表）不外显——它们的
        入口在对话里（0930 定稿：除引导设施外一个文件一个 SOP 气泡）。
        """
        from ai.api.vehicle_mode import is_guide_doc
        sf = (r.source_file or "").strip().strip("/")
        if not sf or not sf.lower().endswith(".md"):
            return None
        stem = sf.rsplit("/", 1)[-1][:-3]
        if is_guide_doc(stem):
            return None
        dom = (r.domain or "company").strip() or "company"
        return {"title": stem,
                "url": f"{self.config.media_url_prefix}/kb/{dom}/{sf}"}

    async def _model_catalog_retrieve(self, query: str) -> list:
        """型号目录定向召回（XP1 → product_catalog/XP1*.md）。

        用户用不完整型号提问（「XP1的通道要求」）时，稠密/稀疏检索会被手册、
        工单经验等噪音淹没（生产实锤：company 域 dense top8 无一条产品目录、
        sparse top8 是汇总目录 index.md + 工单），产品页进不了精排候选池，
        回答只能拿通用的国标安全规范凑，说「没有 XP1 的通道要求」。
        这里按型号前缀确定性匹配产品目录文件，再带 source_file 过滤做一次
        company 域检索，结果直接进精排池（是否进 prompt 仍由 reranker 决定）。
        """
        try:
            from ai.core.model_catalog import match_catalog_models, catalog_source_files
            models = match_catalog_models(query)
            if not models:
                return []
            files = catalog_source_files(models)
            from qdrant_client import models as qm
            flt = qm.Filter(must=[qm.FieldCondition(
                key="source_file", match=qm.MatchAny(any=files))])
            dense_res, sparse_res = await asyncio.wait_for(
                self._retriever.retrieve_domain_dual(
                    query, "company", top_k=max(4, min(10, len(files) + 2)),
                    query_filter=flt),
                timeout=10.0,
            )
            out, seen = [], set()
            for r in list(dense_res) + list(sparse_res):
                if r.id in seen:
                    continue
                seen.add(r.id)
                r.domain = "company"
                if not r.sub_domain:
                    r.sub_domain = "product_catalog"
                out.append(r)
            _brief = ", ".join(
                f"{(r.title or '')[:18]}@{r.vector_score or r.sparse_score:.3f}" for r in out[:4])
            logger.info(
                f"[retrieve] 型号目录定向召回: models={models[:6]} → {len(out)} 条 ({_brief})")
            return out
        except Exception as e:
            logger.warning(f"[retrieve] 型号目录定向召回失败（忽略）: {type(e).__name__}: {str(e)[:200]}")
            return []

    async def _version_history_retrieve(self, query: str) -> list:
        """版本号定向召回（v2.8.3 → USP/release_notes/版本历史/* v2.8.3 功能与问题.md）。

        「版本历史」目录下另有「USP版本号速查.md」（76 个一行 chunk，标题就是
        「v2.8.3（2026-09-18）」）。问「v2.8.3 修复了哪些问题」时稠密/稀疏 top4
        被速查短句占满，详细版历史页（长 chunk）进不了精排池，只能拿到汇总句。
        这里按版本号确定性匹配对应版本文件，带 source_file 过滤做一次 team 域
        检索放进精排池（是否进 prompt 仍由 reranker 决定）。
        """
        try:
            from ai.core.version_catalog import match_release_versions, version_source_files
            versions = match_release_versions(query)
            if not versions:
                return []
            files = version_source_files(versions)
            if not files:
                return []
            from qdrant_client import models as qm
            flt = qm.Filter(must=[qm.FieldCondition(
                key="source_file", match=qm.MatchAny(any=files))])
            dense_res, sparse_res = await asyncio.wait_for(
                self._retriever.retrieve_domain_dual(
                    query, "team", top_k=max(4, min(10, len(files) + 2)),
                    query_filter=flt),
                timeout=10.0,
            )
            out, seen = [], set()
            for r in list(dense_res) + list(sparse_res):
                if r.id in seen:
                    continue
                seen.add(r.id)
                r.domain = "team"
                if not r.sub_domain:
                    r.sub_domain = "USP/release_notes/版本历史"
                out.append(r)
            _brief = ", ".join(
                f"{(r.title or '')[:18]}@{r.vector_score or r.sparse_score:.3f}" for r in out[:4])
            logger.info(
                f"[retrieve] 版本历史定向召回: versions={versions[:4]} → {len(out)} 条 ({_brief})")
            return out
        except Exception as e:
            logger.warning(f"[retrieve] 版本历史定向召回失败（忽略）: {type(e).__name__}: {str(e)[:200]}")
            return []

    async def _three_way_retrieve(self, query: str, domains=None) -> list:
        """三路并行域检索（team/company/industry），异常降级为空列表。
        每域「稠密 top5 + 稀疏 top5 保送」进候选池——不再 RRF 早融合，
        避免只被一路命中的文档被挤出 cross-encoder 精排池
        （锁区文档稠密第4名,RRF 后被两路命中的文档挤出 top12,精排永远看不到它）。

        domains：可选 [(域, top_k)] 配额列表；None=默认 team/company/industry
        三域（车辆定制模式由 _vehicle_mode_domains 传入车型域优先配额）。"""
        async def _one(domain: str, top_k: int, qfilter=None):
            try:
                dense_res, sparse_res = await asyncio.wait_for(
                    self._retriever.retrieve_domain_dual(
                        query, domain, top_k=8, query_filter=qfilter),
                    timeout=15.0,
                )
                for r in list(dense_res) + list(sparse_res):
                    r.domain = domain  # 旧集合 payload 可能缺 domain，显式打标
                return list(dense_res)[:top_k], list(sparse_res)[:top_k]
            except Exception as e:
                # 不静默:缺方法(部署缺 retrieval.py)/超时/异常都打出来,
                # 否则全空结果会伪装成「知识库没查到」(历史踩坑:命中0)
                logger.warning(f"[retrieve] {domain} 域双路检索失败: {type(e).__name__}: {str(e)[:300]}")
                return [], []

        # 1106：常规会话查 company 域时排除车型专有库（XQE 等 vehicle_only 标记的
        # chunk）——没报车型的用户不该命中车型专题知识（与通用知识重复占位、
        # 还可能串答别的车型的故障）。扫车型码进定制模式的会话走
        # _vehicle_mode_domains，按 sub_domain 定向检索，不经过这里。
        def _no_vehicle_only():
            try:
                from qdrant_client import models as qm
                return qm.Filter(must_not=[qm.FieldCondition(
                    key="vehicle_only", match=qm.MatchValue(value=True))])
            except Exception:
                return None

        _domains = list(domains) if domains else [
            ("team", 5), ("company", 4, _no_vehicle_only()), ("industry", 3)]
        # 配额元素支持二元 (domain, top_k) 或三元 (domain, top_k, qdrant_filter)
        def _norm(t):
            return (t[0], t[1], t[2]) if len(t) > 2 else (t[0], t[1], None)
        _tasks = [asyncio.create_task(_one(*_norm(t))) for t in _domains]
        gathered = await asyncio.gather(*_tasks, return_exceptions=True)
        results = []
        seen = set()
        # 每域召回汇总（稠密+稀疏条数、首条标题@分）：域 0+0 = 该域集合空/异常，
        # 有召回但标题不相关 = 知识库缺该内容，排查时先看这行分流
        _summ = []
        for t, g in zip(_domains, gathered):
            _domain = t[0]
            if isinstance(g, BaseException):
                _summ.append(f"{_domain} 异常")
                continue
            _dn, _sp = g
            _top1 = ""
            if _dn or _sp:
                _t = (_dn or _sp)[0]
                _sc = _t.vector_score or _t.sparse_score or _t.score or 0
                _top1 = f" top1=[{(_t.title or '(无标题)')[:30]}@{_sc:.3f}]"
            _summ.append(f"{_domain} {len(_dn)}+{len(_sp)}{_top1}")
            for r in _dn + _sp:
                if r.id not in seen:
                    seen.add(r.id)
                    results.append(r)
        logger.info(f"[retrieve] 域召回(稠密+稀疏): {' | '.join(_summ)}")
        return results

    _IMAGE_FACTS_RECENT_TURNS = 8      # 最近 8 条 turn 内（约 4 轮问答）才使用图片字段
    _IMAGE_FACTS_MAX_AGE_SEC = 7200    # 超过 2 小时的截图字段不再参与检索

    async def _recent_vision_fact(self, session_id: str) -> dict:
        """最近一次图片上传 VLM 抽出的字段 fact（用于「抽取字段参与检索」）。

        metadata.vision_facts 由上传链路写入；这里确认对应上传轮仍在最近对话
        窗口内且未超时，避免旧截图的字段污染新话题的检索。
        """
        try:
            if getattr(self, "_memory_manager", None) is None:
                self._memory_manager = await get_memory_manager()
            mem = await asyncio.wait_for(
                self._memory_manager.get_memory(session_id), timeout=1.5)
        except Exception:
            return {}
        try:
            vfs = (mem.metadata or {}).get("vision_facts") or []
            if not vfs:
                return {}
            recent = (mem.turns or [])[-self._IMAGE_FACTS_RECENT_TURNS:]
            now = time.time()
            for f in reversed(vfs):
                if not isinstance(f, dict):
                    continue
                q = str(f.get("search_query") or "").strip()
                if not q:
                    continue
                up_at = f.get("uploaded_at")
                if up_at and now - float(up_at) > self._IMAGE_FACTS_MAX_AGE_SEC:
                    continue
                anchor = str(f.get("upload_message") or "").strip()
                if anchor:
                    if any(anchor in str(t.get("content") or "") for t in recent):
                        return f
                    continue
                # 无锚点（旧数据）：最近窗口内仍有图片上传轮即视为可用
                if any("图片主要内容为" in str(t.get("content") or "") for t in recent):
                    return f
        except Exception:
            pass
        return {}

    async def _recent_vision_query(self, session_id: str) -> str:
        fact = await self._recent_vision_fact(session_id)
        return str(fact.get("search_query") or "").strip()

    async def _rewrite_query(self, query: str,
                             context_turns: Optional[List[dict]] = None) -> str:
        """轻量模型改写检索词（仅首轮检索弱时触发，走意图专用 deepseek 客户端）。
        三件事合一：口语转检索语；省略式追问（「然后呢」「第一步实现了」）结合
        最近对话补全为独立查询；品牌/车型等专有名词的同音错别字纠正。
        失败/无变化返回空串（沿用原查询）。"""
        _ctx = ""
        if context_turns:
            lines = []
            for t in context_turns[-4:]:
                role = "用户" if (t.get("role") or "").lower() == "user" else "助手"
                c = (t.get("content") or "").strip()
                if c:
                    lines.append(f"{role}：{c[:200]}")
            if lines:
                _ctx = "最近对话：\n" + "\n".join(lines) + "\n\n"
        try:
            from ai.core import get_intent_client
            _llm = await get_intent_client()
            _out = await asyncio.wait_for(_llm.complete(
                prompt=(
                    f"{_ctx}"
                    "把下面的用户消息改写成适合知识库检索的独立查询短语（10-25字）：\n"
                    "- 保留错误码、车型/型号、专有名词等关键实体，去掉语气词和口语表达\n"
                    "- 用户消息里的品牌/车型/专有名词若有同音、形近错别字，纠正为下方词表中的写法"
                    "（只纠正疑似写错的词，没写错的词不要替换）\n"
                    "- 词表（正确写法）：华睿、科钛、睿芯行（RXX）、USP、PDA、VDA5050、"
                    "XQE、XQC、XSC、XS1、XSF、XNA、X4W、XFL、XTD、XP3\n"
                    "- 「USP」「系统」「平台」这类通称几乎每篇文档都有、没有区分度，不要写进查询词；"
                    "查询词用具体的品牌/车型/功能/错误码\n"
                    "- 问「某品牌/车型 有没有手册/文档/资料」时，按「品牌/车型 + 上线/接入/配置 + 手册」补全检索词\n"
                    "- 消息是省略式追问（如「然后呢」「第一步实现了」）时，"
                    "结合最近对话补全成完整查询（如「RXX上线第一步完成后的下一步操作」）\n"
                    "- 消息本身已是完整问题时只做口语转检索语，不要扩大或改变问题范围\n"
                    "只输出改写后的查询短语，不要任何解释。\n\n"
                    f"用户消息：{query}"
                ),
                system_prompt="你是检索查询改写器。",
                max_tokens=40, temperature=0.0, thinking=False,
            ), timeout=5.0)
            _rw = (_out or "").strip().strip('"\'「」')
            if _rw and _rw != query and len(_rw) <= 50:
                logger.info(f"[retrieve] 改写检索词: {query[:40]} → {_rw[:40]}")
                return _rw
        except Exception as e:
            logger.warning(f"[retrieve] 改写失败，用原查询: {e}")
        return ""

    async def _retrieve_inner(self, session_id: str, state: AgentState,
                              context_turns: Optional[List[dict]] = None,
                              query_override: str = "",
                              current_query: str = "") -> str:
        # 检索查询：用户当前输入为主，problem_summary/hypotheses 仅辅助短查询补全。
        # 用户查询≥10字且具体 → 不加任何旧 state 信息，防止旧话题污染（如查"自动门对接"
        # 但 state 残留"充电验证"，导致 embedding 偏航、正确 chunk 排不进 top N）。
        # 省略式追问（「然后呢」）不再用正则+原文拼接消解（拼接出的检索词是语义稀汤，
        # 实测 rxx 追问全部失灵）——交给 _rewrite_query 带 context_turns 用 LLM 补全。
        # query_override：诊断工具循环里 search_kb 传入的检索词（LLM 已自行组织）。
        t0 = time.perf_counter()
        # 本轮用户原始输入优先；state.original_query 只做旧调用方兼容兜底
        _raw_q = (current_query or getattr(state, "original_query", "") or "").strip()
        search_query = query_override or _raw_q
        # 上下文补全只对真正的指代性短查询生效（"怎么办""这是啥"等无实义词）。
        # 阈值 10 太宽——「在哪看回放」（6字）是语义完整的新问题，被误当短查询
        # 拼上旧话题 problem_summary（30字），embedding 主成分被带偏，正确 chunk
        # 排不进 top N（日志实锤：检索结果全是旧话题「自研车上线」，无一条「回放」）。
        _need_context = len(search_query) < 4
        if state.problem_summary and _need_context:
            search_query = search_query + " " + state.problem_summary[:30]
        if state.hypotheses and _need_context:
            # LLM 可能输出 dict 而非纯字符串列表，先展平确保 join 不炸
            _hyps = [str(h) if not isinstance(h, str) else h for h in state.hypotheses]
            search_query = search_query + " " + " ".join(_hyps)[:50]

        # 最近一次图片上传 VLM 抽出的字段（错误码/区域名/车型/路径等）→ 额外一路检索词
        _img_fact = await self._recent_vision_fact(session_id)
        _img_q = str(_img_fact.get("search_query") or "").strip()
        if _img_q == search_query:
            _img_q = ""
        _img_codes = []
        if _img_fact:
            _img_codes = list(_img_fact.get("error_codes") or []) or extract_image_error_codes(_img_fact)
        # 缓存命中：同一查询 TTL 内复用结果。
        # key 必须带 session_id：省略式追问的检索结果含 rewrite 按该会话上下文
        # 补全的内容，跨会话共享会让第二个会话拿到第一个会话上下文的补全结果。
        cache_key = f"{session_id}:{search_query[:200]}" + (f":img:{_img_q[:80]}" if _img_q else "")
        cached = self._retrieval_cache.get(cache_key)
        if cached and time.time() - cached["ts"] < self._CACHE_TTL:
            logger.debug(f"[retrieve] cache hit: {(time.perf_counter() - t0) * 1000:.0f}ms")
            return await self._with_version_reference(
                cached["result"], state, session_id, context_turns, query=_raw_q)

        logger.info(f"[retrieve] 三路域检索: query={search_query[:60]}...")
        # 车辆定制模式（XQE 试点）：注册 vehicle_mode 的会话检索域换成车型域
        # 优先配额；常规会话 _vm_domains=None，检索路径与旧版完全一致。
        # ORS-1082：_vehicle_mode_domains 改返回 (域配额, 车型族文件白名单)。
        _vm_domains, _vm_files = await self._vehicle_mode_domains(session_id)
        # 双查询合并检索:改写词与原词都查,结果并集。
        # 「可以调整吗」vs「怎么调整」这类提问方式差异会让 embedding 漂移,
        # 改写后的操作句式查询把另一侧命中的文档捞回来,抹平表述差异;
        # 省略式追问也靠这条改写路径补全成可检索的完整查询。
        _rw_task = asyncio.create_task(self._rewrite_query(search_query, context_turns))
        # 图片字段检索与主查询/改写词并行（最近有图片上传才启用）
        _img_task = (
            asyncio.create_task(self._three_way_retrieve(_img_q, domains=_vm_domains))
            if _img_q else None
        )
        _domain_results = await self._three_way_retrieve(search_query, domains=_vm_domains)
        # 补充知识子域直查（1210）：kb_supplement 文档常因标题措辞与用户问法不同，
        # 排不进 team 域 top5，后面精排池的固定名额也救不回来（货叉抬升/载具配置
        # 生产实锤）。这里单独按 sub_domain 取 top3 稠密+稀疏并入候选池，
        # 由后面的子域保底 + 精排决定是否进 prompt，无关文档会被阈值/精排筛掉。
        try:
            from qdrant_client import models as _qm
            _supp_filter = _qm.Filter(must=[_qm.FieldCondition(
                key="sub_domain", match=_qm.MatchValue(value="kb_supplement"))])
            _supp_dense, _supp_sparse = await asyncio.wait_for(
                self._retriever.retrieve_domain_dual(
                    search_query, "team", top_k=3, query_filter=_supp_filter),
                timeout=10.0,
            )
            for r in list(_supp_dense) + list(_supp_sparse):
                r.domain = "team"
                _domain_results.append(r)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[retrieve] kb_supplement 子域直查失败(忽略): "
                           f"{type(e).__name__}: {str(e)[:200]}")
        _rw = await _rw_task
        _rw_results = (
            await self._three_way_retrieve(_rw, domains=_vm_domains) if _rw else []
        )
        _img_results = await _img_task if _img_task else []
        logger.info(f"[retrieve] 三路检索完成: {round((time.perf_counter() - t0) * 1000)}ms")
        if _rw:
            _rw_ids = {r.id for r in _domain_results}
            _rw_new = [r for r in _rw_results if r.id not in _rw_ids]
            _rw_new_desc = " | ".join(
                f"[{r.sub_domain or '-'}]{(r.title or '(无标题)')[:24]}" for r in _rw_new[:3])
            logger.info(f"[retrieve] 改写词捞回: rw='{_rw[:30]}' 命中{len(_rw_results)} "
                        f"其中原词未命中{len(_rw_new)}条"
                        + (f": {_rw_new_desc}" if _rw_new else "（无新增）"))
        if _img_q:
            _img_ids = {r.id for r in _domain_results} | {r.id for r in _rw_results}
            _img_new = [r for r in _img_results if r.id not in _img_ids]
            _img_desc = " | ".join(
                f"[{r.sub_domain or '-'}]{(r.title or '(无标题)')[:24]}" for r in _img_new[:3])
            logger.info(f"[retrieve] 图片字段检索: q='{_img_q[:60]}' 命中{len(_img_results)} "
                        f"其中原词/改写词未命中{len(_img_new)}条"
                        + (f": {_img_desc}" if _img_new else "（无新增）"))

        # 1218：query_override（规划器给 search_kb 的检索词）会整句顶掉用户原话。
        # 规划器改写常把原话里的关键表述改丢——实锤：「适配层可能出现的报错都有哪些」
        # 原话检索能命中 team 域 FAQ「6. 异常处理」排第 1（含 4 条适配层报错），
        # 被改成「适配层 报错 错误码 列表」后同一块 dense 排 113、进不了 top5 →
        # 模型答「手册没有适配层报错清单」。原话也查一路并入并集（后续池选/精排统一裁决）。
        _orig_results = []
        _orig_q = _raw_q
        if query_override and _orig_q and _orig_q != search_query:
            _orig_results = await self._three_way_retrieve(_orig_q, domains=_vm_domains)
            _orig_ids = ({r.id for r in _domain_results} | {r.id for r in _rw_results}
                         | {r.id for r in _img_results})
            _orig_new = [r for r in _orig_results if r.id not in _orig_ids]
            _orig_desc = " | ".join(
                f"[{r.sub_domain or '-'}]{(r.title or '(无标题)')[:24]}" for r in _orig_new[:3])
            logger.info(f"[retrieve] 原话捞回: q='{_orig_q[:40]}' 命中{len(_orig_results)} "
                        f"其中改写词未命中{len(_orig_new)}条"
                        + (f": {_orig_desc}" if _orig_new else "（无新增）"))

        # sub_domain → 标签映射（单一注册表：ai/core/kb_taxonomy.py）
        from ai.core.kb_taxonomy import sub_domain_label

        def _label(r) -> str:
            return sub_domain_label(r.sub_domain)

        # error code extraction + targeted cheduan retrieval
        # 截图【错误码】字段同样参与精确检索（此前只能靠用户手打）；只取错误码字段，
        # 不把整条图片检索词塞进来（防车型 XQE-169 这类数字误当错误码）
        _query_codes = list(self._retriever._extract_error_codes(search_query) or [])
        for _c in _img_codes:
            if _c not in _query_codes:
                _query_codes.append(_c)
        _cheduan_query = " ".join(
            [search_query] + [c for c in _img_codes if c not in search_query]).strip()
        _cheduan_exact: list = []
        if _query_codes:
            try:
                _cheduan_exact = await asyncio.wait_for(
                    self._retriever.retrieve_cheduan(_cheduan_query, top_k=3),
                    timeout=10.0,
                )
            except Exception:
                _cheduan_exact = []
        _cheduan_found = any(
            (r.sub_domain or "") in (
                "cheduan_errors", "cheduan_implementation",
                "vehicle_errors", "vehicle_implementation")
            for r in _cheduan_exact
        )

        docs = []
        idx = 1

        # cheduan error code not found → note for LLM (not a mandatory denial)
        if _query_codes and not _cheduan_found:
            codes_str = "、".join(_query_codes)
            docs.insert(0,
                f"---\n🚗 提示：从查询中提取的数字 [{codes_str}] "
                f"在车端错误码库中未找到。如果检索结果中包含产品型号、文档编号等包含该数字的内容，"
                f"则这些是相关知识而非错误码，请正常引用，不要告知用户\"未收录\"。\n---")

        # 三路结果合并（原词 + 改写词双查并集）→ 去重
        all_results = (list(_cheduan_exact) + _domain_results + _rw_results
                       + _img_results + _orig_results)
        seen = set()
        uniq = []
        for r in all_results:
            if r.id not in seen:
                seen.add(r.id)
                uniq.append(r)

        # ORS-1082：平铺目录（product_catalog 下 66 款车型平铺）按车型族文件
        # 白名单二次收窄——检索层只能按 sub_domain 过滤（该目录整体是一个
        # sub_domain），型号级隔离只能在应用层做；不收窄会把 XFL/XCD 等其它
        # 车型资料一起捞进 XQC 会话。收窄放在选池之前，保证名额不被占用。
        if _vm_files:
            _n_before = len(uniq)
            uniq = [r for r in uniq if _file_in_allow(r, _vm_files)]
            if len(uniq) != _n_before:
                logger.info(f"[retrieve] 车型族文件白名单收窄: {_n_before} → {len(uniq)}")

        # 双路分池（按原始分各自排序，尺度不同不能混排）：
        # 稀疏 1-2 vs 稠密余弦 0.5-0.6，混排会把一路挤掉。
        _dense_part = sorted(
            [r for r in uniq if r.vector_score], key=lambda r: r.vector_score, reverse=True)
        _sparse_part = sorted(
            [r for r in uniq if r.sparse_score], key=lambda r: r.sparse_score, reverse=True)
        logger.info(f"[retrieve] 池诊断: 总{len(uniq)} 稠密{len(_dense_part)} 稀疏{len(_sparse_part)} "
                    f"稠密top5={[(round(r.vector_score, 4), (r.title or '')[:24]) for r in _dense_part[:5]]} "
                    f"稀疏top3={[(round(r.sparse_score, 3), (r.title or '')[:24]) for r in _sparse_part[:3]]}")

        # 最终选取：双路平衡直选（精排已从主链路摘除）。
        # 车端错误码精确命中优先：精确码匹配是最高置信度，且 cheduan_exact 结果
        # 没有 vector_score/sparse_score 字段——若只从双路分数筛选会被整体漏掉
        # （实测「错误码200」查询：精确命中 200 被丢,只回了 212/2999/10610）。
        # 名额 5（稠密3+稀疏2）：摘精排后 top3 太窄，正确答案排在稠密第3+
        # 会被挤掉（实测「地图生效步骤」「历史任务记录」两例丢失）；
        # 多给 2 个名额,LLM 自行甄别,文档仍截断 800 字,prompt 可控。
        # 名额 6（稠密4+稀疏2）：诊断卡常以 0.7+ 分占据稠密前二，手册正确章节
        # 排稠密第 4 会被挤掉（实测电梯案例：4.4 车随梯 0.6364 排第 4 没进
        # prompt，回答只剩车不随梯一种模式）；同节 cap 保证多出的名额不会被
        # 同节 chunk 吃掉。文档仍截断 800 字，prompt 可控。
        _PROMPT_DOCS = 6
        _final, _fs = [], set()
        _final_tags: List[str] = []  # 与 _final 同步：每条来源路（密=稠密/疏=稀疏/码=错误码精确）
        for r in list(_cheduan_exact):
            if r.id not in _fs:
                _fs.add(r.id)
                _final.append(r)
                _final_tags.append("码")

        # 同节多样性：稠密/稀疏名额按「同一节最多 2 条」选取。
        # 同一节的 chunk 语义相近会扎堆占满名额（实测电梯案例 4.4 零条进
        # prompt：4.5 碎片+诊断卡占位；license 案例 overview 同文件占 2/3
        # 稠密名额）。被挤掉的名额由队列后面的其他节顶上。
        # 节 key = 源文件 + 标题首段（去掉「> 子项」「/ 小节」「· i/n」后缀）。
        _sec_counts: dict = {}

        def _sec_key(r):
            return _section_key(r.title or "", r.source_file or "", r.sub_domain or "")

        _capped: List[str] = []  # 同节 cap 挤掉的候选（命中了但没进 prompt，检索问题定位用）

        def _take(queue: list, n_slots: int, tag: str) -> None:
            _taken = 0
            for r in queue:
                if _taken >= n_slots:
                    break
                if r.id in _fs:
                    continue
                _k = _sec_key(r)
                if _sec_counts.get(_k, 0) >= 2:
                    _capped.append(f"[{tag}]{(r.title or '')[:24]}")
                    continue
                _fs.add(r.id)
                _sec_counts[_k] = _sec_counts.get(_k, 0) + 1
                _final.append(r)
                _final_tags.append(tag)
                _taken += 1

        # 精排重接（0901）：cross-encoder 对候选池（密4+疏4，去重后 ≤8 对 ≈1.5s CPU）
        # 全池重排，取代此前「密4+疏2」双池直选。双池直选对「正确答案排稠密
        # 第 5+」无解（v2 审计 70% 覆盖率的主因）；cross-encoder 语义判断把池内
        # 真相关的顶进 top6。码保送与同节 cap 不变；reranker 失败时
        # _rerank_results 内部降级为候选原序。
        # 型号目录定向召回（XP1 → product_catalog/XP1*.md）：产品页不靠稠密/稀疏
        # 碰运气进池——型号前缀匹配是确定性的；候选仍由 reranker 决定去留。
        _model_results = await self._model_catalog_retrieve(search_query)
        if not _model_results and _rw:
            _model_results = await self._model_catalog_retrieve(_rw)
        # 版本号定向召回（v2.8.3 → 对应版本历史页，避免速查短句占满精排池）
        _version_results = await self._version_history_retrieve(search_query)
        if not _version_results and _rw:
            _version_results = await self._version_history_retrieve(_rw)

        _balanced, _seen_bal = [], set()
        # 定向召回结果排最前：_rerank_results 只取前 8 个候选做精排，
        # 放在末尾会被域保底/双路 top4 挤掉（白召回）。是否进 prompt 仍由 reranker 决定。
        for r in list(_model_results) + list(_version_results):
            if r.id not in _seen_bal:
                _seen_bal.add(r.id)
                _balanced.append(r)
        # 域保底（0904 生产实锤）：改写检索词被其他域标题字面碰瓷（「调度上线」）
        # 时，team 域正确章节（自研车上线 0.614）在三域合并稠密排序中排第 6，
        # 进不了「稠密 top4」候选池——flash 只拿到错域资料，如实答「手册未收录」。
        # 三路域检索的多样性语义必须保到精排池：每域稠密 top2 直进池。
        for _dom in ("team", "company", "industry"):
            _dom_pool = sorted(
                [x for x in uniq if x.domain == _dom and x.vector_score],
                key=lambda x: x.vector_score, reverse=True)
            for r in _dom_pool[:2]:
                if r.id not in _seen_bal:
                    _seen_bal.add(r.id)
                    _balanced.append(r)
        # 补充知识子域保底：避免 kb_supplement 文档因措辞差异被每域/全局名额挤掉
        for r in _pick_kb_supplement_floor(uniq, _seen_bal):
            _seen_bal.add(r.id)
            _balanced.append(r)
        for r in _dense_part[:4] + _sparse_part[:4]:
            if r.id not in _seen_bal:
                _seen_bal.add(r.id)
                _balanced.append(r)
        _reranked = await self._retriever._rerank_results(
            search_query, _balanced, top_k=_PROMPT_DOCS)
        _take(_reranked, _PROMPT_DOCS - len(_final), "精")
        if _capped:
            logger.info(f"[retrieve] 同节cap挤掉{len(_capped)}条（命中但未进prompt）: {' | '.join(_capped[:5])}")
        uniq = _final[:_PROMPT_DOCS]

        hit_logs = []  # 送入 prompt 的 chunk 摘要（[路别][域]标题@分数，用于生产排查检索效果）
        _manuals: List[Dict[str, str]] = []  # ORS-1082：本轮实际进 prompt 的手册文件
        _manual_seen = set()
        for _ri, r in enumerate(uniq[:_MAX_RETRIEVAL_DOCS]):
            content = self._rewrite_images(r) if r.content else ""
            if not content.strip():
                continue
            # 单个 chunk 截断到 1500 字：平铺 bullet 的大章节 chunk 可达数千字,
            # 全文进 prompt 会把 prompt 撑到 2 万字符(生产日志实锤),模型也抓不住重点。
            # 0904 从 800 提到 1500：手册操作章节（上线/配置流程）普遍 1100-1800 字
            # 带多图，800 会把后半段步骤+截图砍掉——生产实锤 RXX 上线章节断尾，
            # flash 转而拿标题字面更匹配的零散 FAQ 当回答主体（步骤和图全丢）。
            content = content[:1500]
            title = f"（{r.title}）" if r.title else ""
            docs.append(f"---\n{_label(r)} {idx}{title}：\n{content}\n---")
            # ORS-1082：记录本轮进 prompt 的手册文件（车型会话才记）——随 result
            # 下发，前端在回答气泡下渲染「相关操作手册」入口
            if _vm_domains:
                _m = self._manual_entry(r)
                if _m and _m["url"] not in _manual_seen:
                    _manual_seen.add(_m["url"])
                    _manuals.append(_m)
            _tag = _final_tags[_ri] if _ri < len(_final_tags) else "?"
            hit_logs.append(f"[{_tag}][{r.sub_domain or '-'}]{r.title or '(无标题)'}@{r.score:.4f}")
            idx += 1
        _dist = {t: _final_tags.count(t) for t in set(_final_tags)}
        logger.info(f"[retrieve] 命中{len(all_results)}去重{len(uniq)}送prompt{len(hit_logs)}"
                    f"(精{_dist.get('精', 0)}/码{_dist.get('码', 0)}): "
                    f"{' | '.join(hit_logs)} 总耗时{round((time.perf_counter() - t0) * 1000)}ms")

        if not docs:
            logger.warning(f"[retrieve] 送prompt为0条（各域召回与池诊断见上方日志——"
                           f"域全0=检索/集合异常，有召回但低分=知识库未覆盖）: query={search_query[:50]}")
        result = "\n".join(docs) if docs else "（知识库暂无匹配文档，请告知用户当前手册未覆盖此问题，建议转工单处理，不要自己编造答案。）"

        # ORS-1082：本轮手册清单落会话缓存（随 result 事件下发）。非车型会话
        # 恒为空列表——顺带清掉上一轮残留，避免旧手册挂到新回答上。
        self._vehicle_manuals[session_id] = _manuals

        # KB 图片白名单累积（会话内 union）：本轮注入 prompt 的图片 URL 全部合法。
        # 覆盖后续出口拦截 _strip_unknown_kb_images；会话级 union 而非每轮覆盖——
        # 用户「刚才那张图再发一次」时 LLM 从历史轮抄的 URL 也应放行。
        _urls = set(self._KB_IMG_URL_RE.findall(result))
        if _urls:
            self._kb_image_allowlist.setdefault(session_id, set()).update(_urls)
            if len(self._kb_image_allowlist) > 500:  # 防长期泄漏，粗暴清空（老会话拦截退化为放行）
                self._kb_image_allowlist.clear()
                self._kb_image_allowlist[session_id] = _urls

        self._retrieval_cache[cache_key] = {"result": result, "ts": time.time()}
        # 防止缓存无限增长
        if len(self._retrieval_cache) > 200:
            oldest = min(self._retrieval_cache, key=lambda k: self._retrieval_cache[k]["ts"])
            del self._retrieval_cache[oldest]
        logger.debug(f"[retrieve] total: {(time.perf_counter() - t0) * 1000:.0f}ms")
        # always-on 版本参考：放在检索缓存之后追加，不把版本块写进缓存
        # （同一 query 复用时仍按当前会话上下文重新判断）。
        return await self._with_version_reference(
            result, state, session_id, context_turns, query=_raw_q)

    # ================================================================
    # 工单生成
    # ================================================================
    async def _backfill_collected_info(self, session_id: str, agent_state: AgentState, memory) -> None:
        """提单前回填：基于 required_fields 清单从对话中提取用户已给出的信息，
        补入 collected_info（不覆盖已有值）。仅提取 required_fields 中指定的字段——
        key 名必须与 required_fields 一致，保证后续 _assess_ticket_readiness 能对上。
        防幻觉硬校验（0827 生产实锤 sess_mtb7al26_ju4nuk：对话里没有任何任务/车辆
        编号却被回填四字段判齐直达弹窗）：LLM 输出改为 {field: {value, cite}} 两层结构，
        服务端机械验证 cite ⊂ 对话 且 value ⊂ cite，任一不过即丢弃该字段（宁缺勿错）。
        required_fields 为空时无字段可提取（project 已移出对话链路，不回填）。

        图片描述屏蔽：上传的截图是 UI 文本（工单类型/状态/处理人等），不是用户陈述。
        组装对话时把"图片主要内容为：..."替换成占位符，字段提取物理上看不到 UI 文本。
        """
        try:
            turns = memory.turns[agent_state.context_start:]
            if not turns:
                return
            # 图片描述屏蔽：上传的截图是 UI 文本（工单类型/状态/处理人等），
            # 不是用户陈述，字段提取物理上看不到 UI 文本。
            conversation_text = self._format_conversation(
                memory, from_turn=agent_state.context_start, max_turns=20, sanitize_images=True,
                boundary_prefix=getattr(agent_state, "ticket_boundary_prefix", ""))
            rf = agent_state.required_fields or {}
            if not rf:
                # 无 required_fields：没有可提取的目标，直接返回（不再退化为提取 project）
                return
            # prefilled（decide 三合一）已填的字段自动出目标；全齐则短路不发请求
            _todo = {k: lbl for k, lbl in rf.items()
                     if not (agent_state.collected_info.get(_canonical_field_key(k)) or "").strip()}
            if not _todo:
                return
            field_list = "\n".join(f"  - {k}（{label}）" for k, label in _todo.items())
            prompt = (
                "从以下对话中提取指定字段的值，仅提取对话中直接提及的内容，不推测、不编造。\n\n"
                "## 目标字段\n"
                f"{field_list}\n"
                "## 输出规范\n"
                "- 以 JSON 对象返回，key 必须使用目标字段中给定的英文标识，不要改名\n"
                "- 🔴 每个字段的值必须是两层结构 {\"value\": \"字段值\", \"cite\": \"依据原句\"}，"
                "禁止直接用字符串当值。示例："
                "{\"vehicle_id\": {\"value\": \"XSC111\", \"cite\": \"新车，XSC111，没路径\"}}\n"
                "- 🔴 cite 必须从下方对话里**逐字摘录**一段原文（用户说出口的话才算证据），"
                "且这段原文必须包含你填的 value——服务端会机械校验「cite 在对话中出现、"
                "value 在 cite 中出现」，任何一环对不上该字段整体作废\n"
                "- 对话中未提及的字段不输出；宁可少填，不可错填\n"
                "- 🔴 对话里若出现「───── 以上对话已随上一张工单提交归档」分隔线："
                "分隔线之前是**上一张已提交工单**的旧对话，那里的任何问答属于上一单，"
                "严禁提取为本单字段值（除非分隔线之后用户明确指代，如「任务号和上一单一样」）。"
                "没有分隔线则以全对话为准\n"
                "- 🔴 只能提取用户明确陈述过的事实。用户的提问/诉求本身不是答案：\n"
                "  用户问「怎么更新权限」，不代表用户说过「当前权限是什么、目标权限是什么」——\n"
                "  不要把问题当答案回填，没说的字段一律不输出\n\n"
                f"## 对话\n{conversation_text}\n"
            )
            raw = await asyncio.wait_for(
                self._llm_client.complete(prompt=prompt, max_tokens=2000, temperature=0,
                                           thinking=False),
                timeout=15.0,
            )
            data = _extract_json_object(raw)
            filled, rejected = [], []

            def _squash(s_: str) -> str:
                # 比对前统一去掉全部空白：容忍 LLM 摘录时的换行/空格差异
                return re.sub(r"\s+", "", s_ or "")

            _conversation_sq = _squash(conversation_text)
            # 只接受 required_fields 中定义的 key（key 用同一归一化，防 project_name 变体判缺）。
            # project 已移出对话链路，不回填、不归一——连同 project 类 key 一并剔除
            # （存量 required 含 project 时，防止对话里的项目名经 backfill 旁路进 collected_info）。
            valid_keys = set(_canonical_field_key(k) for k in rf.keys()
                             if not _is_project_field(k))
            # 中文标签 → 英文 key 反向映射（LLM 可能直接输出标签）
            _label_to_key = {str(label): key for key, label in rf.items()}
            for k, item in data.items():
                if not isinstance(item, dict):
                    rejected.append((str(k), f"非两层结构（缺 cite）: {str(item)[:30]}"))
                    continue
                v_raw = str(item.get("value") or "").strip()
                c_raw = str(item.get("cite") or "").strip()
                if not v_raw or not c_raw:
                    rejected.append((str(k), "value/cite 为空"))
                    continue
                # key 归一化：近义词/中文标签 → 统一 key，再与 valid_keys 比对
                k = _canonical_field_key(str(k))
                if k in _label_to_key:
                    k = _label_to_key[k]
                if k not in valid_keys:
                    logger.debug(f"[backfill] 忽略非目标字段: {k}={v_raw[:30]}")
                    continue
                if k in agent_state.collected_info:
                    continue
                # 防幻觉硬校验①：cite 必须逐字出现在对话里（忽略空白差异）
                v_sq, c_sq = _squash(v_raw), _squash(c_raw)
                if c_sq not in _conversation_sq:
                    rejected.append((k, f"cite 不在对话中: 「{c_raw[:40]}」"))
                    continue
                # ②：value 必须能在其引用的原句里找到
                if v_sq not in c_sq:
                    rejected.append((k, f"value 不在 cite 原句中: value='{v_raw[:30]}'"))
                    continue
                # ③（1012 bug2）：value 是问题概述的子串 = 用户只说了结论没给细节
                # （「预填异常的具体表现」答「项目预填有问题」——value 就是概述里的
                # 短语）→ 视为未回答，字段留空走追问一轮。溯源门 ①② 挡不住这类：
                # 原话结论句永远能过 cite 校验。误杀面：合法细节值（车辆编号等）
                # 偶尔恰好也被概述包含——后果只是多问一轮，宁缺勿错同款纪律。
                _ps = _squash(str(getattr(agent_state, "problem_summary", "") or ""))
                if _ps and v_sq in _ps:
                    rejected.append((k, f"value 是问题概述的复述（未给细节）: 「{v_raw[:40]}」"))
                    continue
                agent_state.collected_info[k] = v_raw
                filled.append(k)
            for rk, rreason in rejected:
                logger.info(f"[backfill] 拒绝回填 {rk}: {rreason}")
            if filled:
                logger.info(
                    f"[backfill] 从对话回填 collected_info: session={session_id}, "
                    + ", ".join(f"{kk}='{agent_state.collected_info[kk][:40]}'" for kk in filled))
        except Exception:
            logger.warning(f"[backfill] 回填失败（忽略，按原 collected_info 判定）: session={session_id}",
                           exc_info=True)

    async def _compute_ticket_fields(self, session_id: str, memory, context_start: int,
                                     boundary_prefix: str = "") -> dict:
        """纯计算（不写任何状态）：基于对话预测 {ticket_type, required_fields}。

        从 _decide_ticket_fields 拆出，供两条路径复用：
        ① 同步路径：_decide_ticket_fields 直接调用后写 state；
        ② 并行路径：主 LLM 流式推理期间后台预测，解析完按需采用（零等待）。
        只读 memory.turns / context_start 快照，不碰 agent_state。
        boundary_prefix：上一单提交锚点（归档线）。提单后旧对话仍留在 turns 里
        （续接轮指代解析要用），decide 若看到上一单的补充轮问答，会把旧字段
        （如上一单的「任务编号」「末端站点」）当本单信息缺口列出来问（0825
        工单 #588 实锤）——传锚点让切片插分隔线 + prompt 铁律隔离旧对话。
        """
        # 屏蔽图片描述：定字段清单只关心对话里用户说了什么，
        # 截图 UI 文本（缺陷/处理中/处理人）会诱导 LLM 把工单类型当信息缺口。
        # 切片越界护栏（1211 生产实锤）：长会话 turns 会被截到最近 10 条，
        # 上一单提交时记下的 context_start 会 >= len(turns)，此时切片为空——
        # decide 拿着空对话会凭空编一套通用字段（设备编号/离线时间/现场现象），
        # 锁进 required_fields 后整轮都在追问这些不存在的缺口。
        _from = context_start
        if _from >= len(memory.turns):
            _from = max(0, len(memory.turns) - 10)
            logger.warning(
                f"[compute_fields] context_start 越界（{context_start} >= {len(memory.turns)}），"
                f"回退最近 10 轮: session={session_id}")
        conv = self._format_conversation(
            memory, from_turn=_from, max_turns=20, sanitize_images=True,
            boundary_prefix=boundary_prefix)
        # 空对话不决策：没有任何用户陈述时不存在信息缺口，必须锁定空清单；
        # 让 LLM 猜只会得到与问题无关的通用字段（禁止为凑字段调用）。
        _has_user_text = any(
            str(t.get("content") or "").strip()
            for t in memory.turns[_from:]
            if str(t.get("role") or "").lower() == "user"
        )
        if not _has_user_text:
            logger.warning(
                f"[compute_fields] 对话切片无用户内容，锁定空字段: "
                f"session={session_id} context_start={context_start} turns={len(memory.turns)}")
            return {"ticket_type": "", "required_fields": {},
                    "prefilled": {}, "ask_message": ""}
        # 结构：角色 → 推理步骤（analysis 字段 CoT，产出可见可归因）→ 红线 →
        # 输出格式。analysis 先分析后结论，替代 thinking 模式（0825 实测
        # thinking 15-20s 超 15s timeout 且一次跑偏被否），+2~3s 且日志可查。
        prompt = (
            "# 角色\n"
            "你是工单信息架构师：判定工单类型，规划接单工程师开工所需的最小信息集。\n\n"
            "# 推理步骤（先完成 analysis，再给结论；analysis 每步一行，共 4 行）\n"
            "1. 问题域：这是设备故障/软件 bug/功能需求/使用支持/其他？影响范围与紧急度？"
            "对话中的排查是否已把问题锁定到具体部件/单点？\n"
            "2. 开工要素：工程师要定位/复现/处理该问题，最少必须知道什么？"
            "（从问题域本身推导，按问题域取舍；不要照搬通用工单的字段清单。"
            "🔴 问题已锁定到具体部件时，要素只围绕该部件收敛——只收该部件的"
            "标识与故障现象，其他部件/对象的标识一律不列）\n"
            "3. 对照对话：逐项核对第 2 步要素——用户已经说过什么"
            "（含顺带提到、换说法说过、能直接推出的）？哪些要素用户（现场人员）答得上来？"
            "🔴 助手此前复述/总结过的内容同样算「对话中已有」——用户说「根据XX提单」"
            "「就按刚才说的」时，从这些已复述内容直接推导字段值，不得当作缺口重新追问\n"
            "4. 定字段：从「未说、用户能答、且与处理该问题直接相关」中挑 0-2 个核心 + 0-2 个补充；对话已把开工要素说清时一项都不挑\n\n"
            "# 红线（🔴 违反任何一条即返工）\n"
            "- 🔴 话题归属：若对话**中前段**在处理某个话题（如设备故障排查），"
            "而**末段**用户明确提出了另一个新的诉求/问题——本单类型与字段只从"
            "**末段新诉求**推导；中前段旧话题出现过的信息（设备标识、故障时间、"
            "现象等）属于旧话题，不构成本单的信息缺口，严禁照着旧话题列字段。"
            "先确认末段诉求的类型，再围绕它找缺口\n"
            "- 🔴 对话里若出现「───── 以上对话已随上一张工单提交归档」分隔线："
            "分隔线之前是**上一张已提交工单**的旧对话，那里出现过的任何字段/问答"
            "与本单无关，严禁照着旧对话的字段样例列本单待补字段——本单缺口只从"
            "分隔线**之后**的对话判断。没有分隔线则以全对话为准\n"
            "- 🔴 字段分两层，总数 0-4 个。对话已把开工要素说清"
            "（诉求明确/现象完整/关键信息都在）→ 必须返回空对象，禁止硬凑字段，"
            "「这类工单通常都问 XX」不构成凑数理由：\n"
            "  · 核心字段（0-2 个）：不问清楚就无法定位/复现问题的信息——"
            "缺了它工程师接单后完全没法开工。对话里已说清的不算缺口，"
            "但不能用补充字段凑数\n"
            "  · 补充字段（0-2 个）：有助于加快处理但非必需的锦上添花信息"
            "——只在对话没提、且确实值得追问时才加，宁缺毋滥\n"
            "- 🔴 一项信息一个字段：每个独立缺口各自成 key，"
            "禁止合并进一个字段（打包会导致用户只答一项就被判齐、提前弹窗丢信息）\n"
            "- 🔴 只列入「对话中确实还没说过的信息缺口」：仔细读完整对话，"
            "用户已经说过、提到过、或能从对话直接推出的信息一律不列入"
            "（哪怕换了个说法、哪怕只在某一轮里顺带说过）\n"
            "- 🔴 字段必须是用户（现场人员）能直接回答的信息，不是 AI 侧的排查"
            "参数——助手诊断里提到的技术细节（定位坐标、地图版本、日志路径等）"
            "用户未必知道，把这类列为待补字段会逼用户回答「不知道」\n"
            "- 🔴 字段必须服务于**本问题**的定位/复现/处理，不是同类工单的通用"
            "模板：对话已锁定问题部件/原因时，只收处理该问题所需的信息，"
            "「这类设备工单通常都收 XX」不构成理由\n"
            "- 🔴 用户粘贴历史对话记录/复述之前 AI 的回答作背景时，第 1 步先判"
            "工单主题：用户对记录内容有态度/诉求（不满意/投诉/应该是XX/要求按XX"
            "方案处理）→ 主题=该诉求本身（如「对 AI 回答不满意要求优化回答质量」"
            "「要求按用户给出的方案处理」），ticket_type 按诉求定（回答质量反馈/"
            "优化类=feature 或 support，不判 problem）；字段缺口只围绕诉求找；"
            "🔴 用户诉求里已给出期望处理方案（如「应该@XX登录」「更新包含我账户"
            "的权限」）→ 方案已完整，直接返回空 required_fields——方案涉及的"
            "执行细节（具体账户、负责人等）由工程师接单后按用户粘贴的记录核对，"
            "用户粘贴的记录就是执行依据，不是信息缺口；🔴 记录内文里的问题细节"
            "（故障现象、账户名、错误码等）同样严禁列为待补字段。"
            "用户只是引用记录补充背景、没有自己的态度 → "
            "主题=记录里的问题，按常规判断\n"
            "- 🔴 项目由用户在确认弹窗选择，不写入 required_fields\n"
            "- 🔴 prefilled 只填用户明确陈述过/能直接推出的事实：用户的提问、"
            "诉求、AI 的回答都不是答案；对话里没提过的字段一律不进 prefilled\n\n"
            "# 输出（仅一个 JSON，无其他文字）\n"
            "```json\n"
            '{"analysis": "第1步…\\n第2步…\\n第3步…\\n第4步…", '
            '"ticket_type": "problem|bug|feature|support|other", '
            '"required_fields": {"英文key": "中文标签（≤8字）"}, '
            '"prefilled": {"英文key": "清单字段中对话里已明确说过的值（没提过的 key 不输出）"}, '
            '"ask_message": "把清单里对话没提过的缺口合并成一句自然的开放式追问'
            '（工程师口吻，结合已收集内容；若清单为空则输出空字符串）"}\n'
            "```\n\n"
            f"# 对话\n{conv}\n"
        )
        raw = await asyncio.wait_for(
            self._llm_client.complete(prompt=prompt, max_tokens=2000, temperature=0,
                                       thinking=False),
            timeout=15.0,
        )
        data = _extract_json_object(raw)
        tt = (data.get("ticket_type") or "").strip()
        result = {"ticket_type": tt if tt in (_TICKET_TYPE_VALUES) else ""}
        rf = data.get("required_fields") or {}
        if isinstance(rf, dict):
            result["required_fields"] = _sanitize_required_fields(rf)
        else:
            result["required_fields"] = {}
        # 三合一：decide 顺带输出对话已有值（替代 backfill 调用）与缺口的
        # 自然追问句（替代 _generate_missing_ask 调用）。key 校验在 _adopt 侧做。
        _pf = data.get("prefilled")
        result["prefilled"] = (
            {str(k): str(v).strip() for k, v in _pf.items() if str(v).strip()}
            if isinstance(_pf, dict) else {}
        )
        result["ask_message"] = str(data.get("ask_message") or "").strip()
        # analysis（CoT）进日志：字段质量出问题时可归因到具体推理步
        _analysis = str(data.get("analysis") or "").strip()
        if _analysis:
            logger.info(f"[compute_fields] analysis: session={session_id}\n{_analysis[:600]}")
        # 少于 2 个字段复核一遍（不强制凑满）：LLM 偶尔偷懒没细读对话就给空清单，
        # 重跑一次让它先核对「对话是否真的已说清」。说清了允许空清单——
        # 0902 生产实锤：强制凑 2 个字段，诉求一句话已说清的需求单被逼出
        # 无意义字段，弹窗提交被反复拦截。
        if len(result["required_fields"]) < 2:
            retry_prompt = (
                prompt
                + "\n\n⚠️ 你上一次返回的 required_fields 少于 2 个（或为空）。"
                  "重新走一遍推理步骤（尤其第 2 步开工要素和第 3 步对照对话）："
                  "对话确实已把开工要素说清 → 返回空对象；"
                  "确实存在不问就无法定位/复现问题的缺口 → 列出真实缺口"
                  "（核心 0-2 个 + 补充 0-2 个），禁止为凑数把对话里已有"
                  "或用户答不上的信息列成字段。"
            )
            try:
                raw2 = await asyncio.wait_for(
                    self._llm_client.complete(prompt=retry_prompt, max_tokens=2000,
                                               temperature=0.2, thinking=False),
                    timeout=15.0,
                )
                data2 = _extract_json_object(raw2)
                rf2 = data2.get("required_fields") or {}
                if isinstance(rf2, dict) and rf2:
                    result["required_fields"] = _sanitize_required_fields(rf2)
                    # 清单已换：prefilled/ask_message 必须跟随新清单，
                    # 旧清单的追问话术问出去就是错的话题
                    _pf2 = data2.get("prefilled")
                    result["prefilled"] = (
                        {str(k): str(v).strip() for k, v in _pf2.items() if str(v).strip()}
                        if isinstance(_pf2, dict) else {}
                    )
                    result["ask_message"] = str(data2.get("ask_message") or "").strip()
            except Exception as e:
                logger.warning(f"[compute_fields] 空清单重试失败: {e}")
        return result

    def _adopt_ticket_fields(self, agent_state: AgentState, result: dict) -> None:
        """采纳预测结果（同步写 state）。ticket_type 只在主 LLM 未定时采用；
        required_fields 只在从未决定过时写入。"""
        if not agent_state.ticket_type:
            tt = result.get("ticket_type") or ""
            if tt in _TICKET_TYPE_VALUES:
                agent_state.ticket_type = tt
        rf = result.get("required_fields") or {}
        # 类型-字段域一致性（1012 bug2）：生效类型为需求/支持时剔除排障族字段
        # ——decide 与主 LLM 并行预跑，看不到主判定的类型；被旧故障对话带偏时
        # 在采用侧机械纠偏（剔除≠替 LLM 判断，类型仍是 LLM 判的）。
        _tt_eff = agent_state.ticket_type or result.get("ticket_type") or ""
        rf = _strip_troubleshoot_fields_for_demand_type(rf, _tt_eff)
        # required_fields 一旦决定（包括空字典）即锁定；空清单也要采纳，
        # 否则后续轮会把“已决定”误认为 None，重复请求字段生成。
        if isinstance(rf, dict) and agent_state.required_fields is None:
            _new = {
                k: v for k, v in _sanitize_required_fields(rf).items()
                if not (agent_state.collected_info.get(k) or "").strip()
            }
            # 空字典也是“已决定”：对话已经覆盖全部字段时必须锁定空清单，
            # 否则后续每轮都会重新调用字段生成。
            agent_state.required_fields = _new
            if not _new:
                logger.info(f"[decide_fields] 字段已全部覆盖，锁定空清单: session={agent_state.session_id}")
            # 三合一回填：decide 自报的「清单字段在对话里的已有值」直接落
            # collected_info（等价一次 backfill 调用）。只认锁定清单内的 key
            # （中文标签反查兜底），不覆盖已有值——decide 输出的 prefilled
            # key 与清单同源，但按防御性校验走。
            pf = result.get("prefilled")
            if isinstance(pf, dict) and _new:
                _pf_label_to_key = {str(lbl): k for k, lbl in _new.items()}
                for k, v in pf.items():
                    v = str(v or "").strip()
                    if not v:
                        continue
                    k = _pf_label_to_key.get(str(k), _canonical_field_key(k))
                    if k in _new and not (agent_state.collected_info.get(k) or "").strip():
                        agent_state.collected_info[k] = v
                        logger.info(f"[decide_fields] prefilled 回填: {k}={v[:40]}")
        logger.info(f"[decide_fields] type={agent_state.ticket_type} "
                    f"required={agent_state.required_fields} session={agent_state.session_id}")

    async def _decide_ticket_fields(self, session_id: str, agent_state: AgentState, memory,
                                    prefetch: Optional[asyncio.Task] = None) -> Optional[dict]:
        """让 LLM 根据对话总结出工单类型 + 必补关键字段
        （2 个核心「不问就无法定位/复现」+ 0-2 个锦上添花），
        锁进 state.required_fields / ticket_type。后续提单门槛 = 这些字段全非空。

        字段由 LLM 按问题类型动态决定（不是硬编码清单），符合"AI 判断要补什么信息"。
        项目由用户在确认弹窗选择，不写进 required_fields。失败则保持空（无必补字段）。
        prefetch：意图判定后提前启动的 _compute_ticket_fields 任务——有效时
        零等待复用（与主 LLM 并行，隐藏 5s 思考）；失败自动退同步重算。
        ⚠️ 只传未 cancel 的 task（CancelledError 不在本层吞）。
        返回 decide 结果 dict（含 prefilled/ask_message），失败返回 None。"""
        try:
            result = None
            if prefetch is not None:
                try:
                    result = await prefetch
                except Exception:
                    result = None
                    logger.info(f"[decide_fields] 预跑任务失败，退同步重算: session={session_id}")
            if result is None:
                result = await self._compute_ticket_fields(
                    session_id, memory, agent_state.context_start,
                    boundary_prefix=getattr(agent_state, "ticket_boundary_prefix", ""))
            self._adopt_ticket_fields(agent_state, result)
            return result
        except Exception:
            logger.warning(f"[decide_fields] 失败（锁定为空清单）: session={session_id}",
                           exc_info=True)
            # 首次决定失败也必须结束“未决定”状态，避免后续每轮重复请求。
            # 此时按无额外字段继续，项目仍由确认弹窗负责选择。
            if agent_state.required_fields is None:
                agent_state.required_fields = {}
            return None

    async def _build_ticket(self, session_id: str, agent_state: AgentState, memory,
                            prefill_project: Optional[Dict[str, str]] = None) -> dict:
        # 生成工单的对话：屏蔽图片描述 + 从 context_start 切片。
        # 切片至关重要：提单后 context_start 会前移（旧对话归档），
        # 下一个工单只看新对话——否则上一个工单的补充信息（如「调度版本 2.6.4」）
        # 会串进新工单的描述。
        # project 不在本函数的 LLM 链路产生（下方 prompt 仍固定空字符串）；
        # 唯一例外是 prefill_project——工具循环里 LLM 从该用户名下项目列表照抄、
        # 经严格校验的预填值，由代码在生成后写入 draft。其余入口仍是确认弹窗。
        # 🔴 context_start 越界护栏：turn buffer 截断（max_turns=10）时
        # turns[context_start:] 可能为空 → 提单模型看不到任何对话，AI 追问过、
        # 用户回答过的补充信息（如现场联系方式）全部丢失、写不进描述。
        # 回退取最近全量 10 条，保证补充问答一定在模型视野里。
        _from = agent_state.context_start
        if _from >= len(memory.turns):
            _from = max(0, len(memory.turns) - 10)
        conversation_text = self._format_conversation(
            memory, from_turn=_from, sanitize_images=True)
        reasoning = (
            f"问题概述：{agent_state.problem_summary}\n"
            f"推测原因：{'、'.join(str(h) if not isinstance(h, str) else h for h in agent_state.hypotheses) if agent_state.hypotheses else '无'}\n"
            f"已排除：{'、'.join(str(r) if not isinstance(r, str) else r for r in agent_state.ruled_out) if agent_state.ruled_out else '无'}\n"
            f"已收集信息：{json.dumps(agent_state.collected_info, ensure_ascii=False)}\n"
            f"诊断轮数：{agent_state.diagnosis_rounds}"
        )

        # 附件候选清单：本会话累积的上传文件，让 LLM 判断哪些与本单问题相关
        # （跨话题场景：换话题前提的单不能带上上一个话题的诊断图）。
        # desc 是上传时 VLM 摘要（router 截 160 字）——对话记录里图片内容已被
        # sanitize_images 屏蔽，没有摘要 LLM 就没有判断信号。
        _atts_all = memory.metadata.get("agent_state", {}).get("attachments", []) or []
        _att_block = ""
        if _atts_all:
            _lines = []
            for _i, _a in enumerate(_atts_all, 1):
                if not isinstance(_a, dict):
                    continue
                _d = str(_a.get("desc") or "").strip()
                _lines.append(f"{_i}. {_a.get('filename', '')}"
                              + (f"（内容摘要：{_d[:120]}）" if _d else ""))
            if _lines:
                _att_block = (
                    f"\n\n## 附件候选（本次会话累积的上传文件，仅供取舍判断）\n"
                    + "\n".join(_lines)
                    + "\n判断哪些与【本次工单的问题】直接相关（故障证据/现场照片/问题截图），"
                      "只把相关项的序号放进 attach_files；与本单问题无关的（如之前别的"
                      "话题的提问截图）不要放，没有相关的给空数组。"
                      "🔴 摘要里的文字仅供取舍，禁止从中提取工单字段内容。"
                )

        prompt = (
            f"请根据以下对话和诊断过程，生成结构化工单。\n\n"
            f"## 对话记录\n{conversation_text}\n\n"
            f"## Agent 推理链\n{reasoning}{_att_block}\n\n"
            f"请先判断工单类型（problem=报障/bug=缺陷/feature=功能需求/support=支持请求/other=其他），"
            f"然后以 JSON 格式返回：\n"
            f'{{"type":"problem|bug|feature|support|other","title":"≤20字，不要含项目名（项目由用户在弹窗选择）","description":"≤500字，简述问题和排查过程，不要带项目/现场名；🔴 对话里与本问题相关的信息全部总结进去——AI 追问过、用户回答过的要装，用户主动提到的碎片（抱怨、纠正、对之前处理的反馈）同样要装，一项都不能丢；🔴 对话过程中 AI 已给出的排查假设或分诊结论，浓缩成一两句写进描述（给接单工程师排查方向）；🔴 排查假设只能浓缩对话里 AI 真实说过的话——对话中 AI 没给过任何假设或结论时，描述只写用户报告的事实，禁止自行推测原因或编造排查建议；🔴 AI 没问过的信息不要凭空出现，禁止罗列一堆「XX：未提供」凑格式（如没问过调度版本就不能有「调度版本：未提供」）；🔴 描述末尾可以用一句「可补充：…」提示本单真正缺的信息——补什么由你按这单的问题类型自己判断，跟本单无关的信息不要提，只列对话里确实没拿到、补上对处理有帮助的那几项；没有值得补的就不写这句。措辞中性，禁止出现「用户未提供」这类暗示用户被问过未答的说法；用户答「没看清/没记住」的照实写（如「报错一闪而过，用户未看清具体内容」）；🔴 型号/车辆编号必须写进 description 正文——工单表单没有独立的型号字段，描述是它唯一对用户可见的地方，即使已在 robot_type 结构化字段填过也要写；处理人单独填 requested_assignee，描述只写业务内容",'
            f'"requested_assignee":"仅当用户为本单明确指名接单人时逐字填写姓名，不填提单人、联系人或历史单处理人，否则留空",'
            f'"priority":"紧急|高|中|低","contact":"用户方（报障侧）的联系人，不是指派的处理人；从对话提取，没有则为空（系统会自动兜底为用户注册姓名，不要编造）",'
            f'"location":"仅type=problem时填，现场位置","robot_type":"仅type=problem时填，机器人型号/编号",'
            f'"project":"固定为空字符串——项目由用户在确认弹窗搜索选择，不要从对话提取",'
            f'"fault_code":"仅type=problem时填，故障码","special_notes":"所有类型可用，特殊说明（用户指名处理人、额外备注等）",'
            f'"steps_to_reproduce":"仅type=bug时填","expected_result":"仅type=bug时填",'
            f'"actual_result":"仅type=bug时填","severity":"仅type=bug时填:致命/严重/一般/轻微",'
            f'"version":"仅type=bug时填","scenario":"仅type=feature时填，需求场景",'
            f'"expected_effect":"仅type=feature时填","source":"仅type=feature时填:客户提出/内部发现/竞品对标",'
            f'"support_type":"仅type=support时填","preferred_response":"仅type=support时填:电话/现场/线上",'
            f'"attach_files":[附件候选里与本单问题相关的序号数组，如[1,3]；无关或无附件则为空数组],'
            f'"dispatch_hint":"信息充分时留空；用户描述简略、信息不足以定位问题时填 lacking，用户不配合、几乎未提供关键细节时填 severe"}}'
        )

        logger.info(f"[build_ticket] 工单生成 prompt: {len(prompt)} chars: session={session_id}")

        # 两次尝试：抖动窗口里单次 20s 超时就降级太亏（生产实录：LLM 服务抖动
        # 导致 ReadTimeout 连带这里超时，工单标题退化成原话硬截 20 字）。本调用
        # 期间用户看的是「正在生成工单」动画，重试完全无感知；超时与返回不可解析
        # 都重试，两次都失败才走默认值兜底。
        analysis = {}
        _bt_last_err = ""
        for _attempt in (1, 2):
            try:
                raw = await asyncio.wait_for(
                    self._llm_client.complete(prompt=prompt, max_tokens=900, temperature=0.2),
                    timeout=20.0,
                )
                analysis = _extract_json_object(raw)
                if analysis:
                    break
                _bt_last_err = f"返回不可解析: {str(raw)[:100]!r}"
            except Exception as e:
                _bt_last_err = f"{type(e).__name__}: {str(e)[:100]}"
            logger.warning(f"[build_ticket] 第{_attempt}次尝试失败: {_bt_last_err}, session={session_id}")
        if not analysis:
            logger.error(f"LLM 工单生成失败（将使用默认值）: session={session_id}, "
                         f"last_error={_bt_last_err}")

        # 工单类型前移：对话中 LLM 已维护 ticket_type 时直接采用，避免提单瞬间二次分类漂移
        ticket_type = agent_state.ticket_type or analysis.get("type", "other")
        if ticket_type not in ("problem", "bug", "fix", "feature", "requirement", "support", "other"):
            ticket_type = "other"

        # 附件取舍：LLM 输出 attach_files 序号数组 → 映射回候选条目。
        # 降级语义：字段缺失/类型不对/LLM 整体失败 → 保持全量（现状行为，
        # 不静默丢证据——弹窗没有附件编辑 UI，漏带无法补救）；
        # 显式空数组 → 尊重（LLM 判定都与本单无关）。越界序号忽略。
        _selected_atts = _atts_all
        _sel = analysis.get("attach_files") if analysis else None
        if isinstance(_sel, list):
            def _to_int(x):
                try:
                    return int(x)
                except (TypeError, ValueError):
                    return None
            _idx = sorted({i for i in (_to_int(x) for x in _sel)
                           if i is not None and 1 <= i <= len(_atts_all)})
            _selected_atts = [_atts_all[i - 1] for i in _idx]
            if len(_selected_atts) != len(_atts_all):
                logger.info(f"[build_ticket] 附件筛选: {len(_atts_all)} -> "
                            f"{len(_selected_atts)} ({[_a.get('filename') for _a in _selected_atts]}), "
                            f"session={session_id}")

        # 通用字段
        # 指名处理人闸门（0910 #719 实锤：平台名被填成「指定处理人」硬信号误导派单）：
        # 精确匹配真实用户 → 走「指定处理人」硬指派；匹配不到（职位/描述性指名，
        # 如「产品经理」「负责地图编辑前端的人」）不丢——降级为派单参考进
        # special_notes，派单 agent 仍可用它找人
        _ra = agent_state.collected_info.get("requested_assignee", "").strip()
        if not _ra:
            candidate = analysis.get("requested_assignee")
            if isinstance(candidate, str) and candidate.strip() and any(
                candidate.strip() in str(turn.get("content") or "")
                for turn in memory.turns[agent_state.context_start:]
                if str(turn.get("role")).lower() == "user"
            ):
                _ra = candidate.strip()
        _ra_real = bool(_ra) and await asyncio.to_thread(_assignee_is_real, _ra)
        if _ra and not _ra_real:
            logger.info(f"[build_ticket] requested_assignee 非真实用户，降级为派单参考: "
                        f"{_ra!r}, session={session_id}")
        # 指名处理人写进描述，供派单直接看到（只有真实人名才配硬指派前缀）
        _desc = analysis.get("description", agent_state.problem_summary[:150])
        if _ra_real:
            _desc = _mark_requested_assignee(_desc or "", _ra)
        result = {
            "ticket_id": f"AI-{session_id[-6:]}-{int(time.time()) % 100000}",
            "session_id": session_id,
            "type": ticket_type,
            # 标题兜底链：LLM title > 最新提炼的 problem_summary > original_query
            # （original_query 在 diagnosing 会话换话题后会残留旧问题，只作最后兜底）
            "title": analysis.get("title") or (agent_state.problem_summary[:20]
                                               or agent_state.original_query[:20]),
            "description": _desc,
            "priority": analysis.get("priority", "中"),
            "status": "pending",
            "contact": analysis.get("contact", "") or (
                (getattr(agent_state, "user_profile", None) or {}).get("name", "")),
            # 项目：本函数 LLM 不产生（默认空）；prefill_project 预填见下方覆盖。
            # 弹窗搜索选择仍是权威入口，confirm_submit 用 overrides 写回。
            "project": "",
            "project_id": "",
            "diagnosis": {
                "problem_summary": agent_state.problem_summary,
                "hypotheses": agent_state.hypotheses,
                "ruled_out": agent_state.ruled_out,
                "collected_info": agent_state.collected_info,
                "rounds": agent_state.diagnosis_rounds,
            },
            "created_at": int(time.time()),
            "source": "ai_agent",
            "attachments": _selected_atts,
        }
        # 引用历史工单：记录来源工单关系（task_adapter 落 metadata_info）
        result.update(_reference_source_fields(agent_state))

        # 特殊说明（所有类型通用）：真实人名=指定处理人（硬指派）；职位/描述性
        # 指名=派单参考（降级保留，不丢——领导建议「让XX负责」这类线索很珍贵）
        _notes = analysis.get("special_notes", "")
        if _ra and "指定处理人" not in _notes and "派单参考" not in _notes:
            if _ra_real:
                _notes = f"指定处理人：{_ra}" + (f"；{_notes}" if _notes else "")
            else:
                _notes = f"派单参考（用户建议）：{_ra}" + (f"；{_notes}" if _notes else "")
        result["special_notes"] = _notes
        if _ra_real:
            result["requested_assignee"] = _ra

        # 派单提示（信息充分性信号）：LLM 按对话信息量输出 lacking/severe，
        # 白名单校验防幻觉值；信息充分留空 → 不写键，派单侧 prompt 不注入。
        _dh = str((analysis.get("dispatch_hint") or "")).strip() if analysis else ""
        if _dh in ("lacking", "severe"):
            result["dispatch_hint"] = _dh
            logger.info(f"[build_ticket] 派单提示信号: {_dh}, session={session_id}")

        # 项目预填（单向管道，不回流 state）：工具循环里 LLM 从该用户名下项目
        # 列表照抄 + 严格校验（_match_project_choice）通过的结果，写进 draft 作为
        # 弹窗默认值。用户在弹窗仍可改（overrides 覆盖优先）；未预填时维持空，
        # confirm_submit 用 overrides 写回 project/project_id，行为同旧版。
        # （analysis.get("project") 即使 LLM 偶尔输出了值也被忽略——prompt 固定空。）
        if prefill_project:
            logger.info(f"[build_ticket] 项目预填: {prefill_project['name']} "
                        f"(code={prefill_project['code']}), session={session_id}")
            result["project"] = prefill_project["name"]
            result["project_id"] = prefill_project["code"]

        # 类型专属字段
        if ticket_type == "problem":
            result["location"] = analysis.get("location", "")
            # 保底必填字段优先取 collected_info（对话中用户实际提供、已过服务端校验）
            result["robot_type"] = agent_state.collected_info.get("robot_type", "") or analysis.get("robot_type", "")
            result["fault_code"] = analysis.get("fault_code", "")
        elif ticket_type in ("bug", "fix"):
            # BUG 和 FIX 共享 bug 专属字段（FIX 是影响发布基线的 BUG）
            result["steps_to_reproduce"] = agent_state.collected_info.get("steps_to_reproduce", "") or analysis.get("steps_to_reproduce", "")
            result["expected_result"] = analysis.get("expected_result", "")
            result["actual_result"] = analysis.get("actual_result", "")
            result["severity"] = analysis.get("severity", "")
            result["version"] = agent_state.collected_info.get("version", "") or analysis.get("version", "")
        elif ticket_type in ("feature", "requirement"):
            result["scenario"] = agent_state.collected_info.get("scenario", "") or analysis.get("scenario", "")
            result["expected_effect"] = agent_state.collected_info.get("expected_effect", "") or analysis.get("expected_effect", "")
            result["source"] = analysis.get("source", "")
        elif ticket_type == "support":
            result["support_type"] = agent_state.collected_info.get("support_type", "") or analysis.get("support_type", "")
            result["preferred_response"] = analysis.get("preferred_response", "")

        return result

    async def _attach_chat_snapshot(self, ticket: dict, memory) -> None:
        """把对话记录以 Markdown 文档附加到工单 attachments（原地修改 ticket）。

        只附加工单入库路径（submit / confirm_submit）调用——get_ticket 等只读预览
        不生成，避免每次打开详情都白传一份。失败静默降级为无附件。

        记录来源：优先 MySQL 全量历史（conversations.service_ticket_id=session_id 映射，
        前端每轮 appendMessage 落库），Redis 只保留最近 N 轮；MySQL 不可用/无记录时
        回退 memory.turns（最近 N 轮）。
        """
        try:
            from ai.core.chat_snapshot import create_chat_markdown_attachment, is_image_entry
            sid = ticket.get("session_id", "")
            turns = memory.turns
            # 本单周期内用户上传的图片（attachments 在 _reset_state_after_submit
            # 清空、此刻尚未清——本函数先于 reset 调用），内嵌进附件 md 让接单人
            # 直接看到现场图。用户消息 content 只存 VLM 文字描述，图片本体在
            # MinIO，不内嵌则附件里永远「看不到图」。
            # ⚠️ is_image_entry / user_images 参数与 chat_snapshot.py 同批发布
            # （0825 生产半部署曾致 ImportError → 两单附件整体消失）。
            _user_images = [a for a in
                            ((memory.metadata.get("agent_state") or {}).get("attachments") or [])
                            if isinstance(a, dict) and is_image_entry(a)]
            try:
                from ai.core.conversation_store import get_history
                rows = await asyncio.to_thread(get_history, sid)
                from datetime import datetime as _dt, timezone as _tz

                def _ca(iso):
                    try:
                        return _dt.fromisoformat(iso).replace(tzinfo=_tz.utc)
                    except Exception:
                        return _dt.min.replace(tzinfo=_tz.utc)  # 解析失败：宁可保留该消息

                # 上传轮只写 Redis（10 轮滑动窗口）不落 MySQL，追问几轮后即被
                # 滑出窗口——附件 md 丢失「我上传了…」轮，图片内联找不到锚点
                # （0825 事故：图全落末尾节）。上传时随附件条目记了
                # uploaded_at/upload_message（metadata 不受窗口截断），此处按
                # 批次重建合成用户轮、按 created_at 插回 db 历史；早于工单分割
                # 锚点的批次随后被锚点过滤归入上一单。仍在 memory 窗口内的上传
                # 轮天然安全：其时间位置落在 mem 对齐段（db 前缀不含）或 mem
                # 被弃用时由合成轮补位，两种结局都只出现一次。
                _batches = {}
                for _a in (memory.metadata.get("agent_state") or {}).get("attachments") or []:
                    if isinstance(_a, dict) and _a.get("uploaded_at") and _a.get("upload_message"):
                        _batches[(_a["uploaded_at"], _a["upload_message"])] = True
                if _batches:
                    for _ts, _msg in _batches:
                        _tts = _ca(_ts)
                        _i = len(rows)
                        while _i > 0 and _ca(rows[_i - 1].get("created_at", "")) > _tts:
                            _i -= 1
                        rows.insert(_i, {"role": "user", "content": _msg, "created_at": _ts})
                    logger.info(f"[chat_markdown] 重建上传轮 {len(_batches)} 批插入 db 历史: session={sid}")
                # 工单分割（0922 锚点去内存化）：分割点 = 本会话**上一张已提交工单**
                # 的创建时间（tasks 表现成数据，跨重启/状态丢失稳定）——本单记录只保留
                # 该时刻之后的消息，上一单收尾话术（草稿已生成/已提交）归上一单。
                # 0920 实锤：旧锚点存内存 agent_state，提交后状态丢失即失效，上一单
                # 收尾混进本单记录（工单872 实锤）。查不到（首单/查询失败）回退内存
                # 锚点，再无则全量回退旧行为。
                _state = _load_agent_state(memory.metadata)
                _anchor_dt = None
                try:
                    from ai.core.database import SessionLocal as _TaskSL
                    from sqlalchemy import text as _sql_text

                    def _q_prev_submit():
                        s = _TaskSL()
                        try:
                            # tasks 没有 session_id 列（1211 深度检查实测 MISSING），
                            # session_id 存在 metadata_info 里；旧查询每次都 NameError
                            # 被吞，导致上一单锚点永远回退内存、聊天快照可能带进上一单。
                            return s.execute(
                                _sql_text(
                                    "SELECT created_at FROM tasks "
                                    "WHERE source = 'ai' "
                                    "AND JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.session_id')) = :sid "
                                    "AND (:tid IS NULL OR id != :tid) "
                                    "ORDER BY created_at DESC LIMIT 1"),
                                {"sid": sid, "tid": ticket.get("db_id")},
                            ).scalar()
                        finally:
                            s.close()

                    _prev_created = await asyncio.to_thread(_q_prev_submit)
                    if _prev_created is not None:
                        _anchor_dt = (_prev_created.replace(tzinfo=_tz.utc)
                                      if _prev_created.tzinfo is None else _prev_created)
                except Exception as _e:
                    logger.warning(f"[chat_markdown] 上一张工单时间查询失败（回退内存锚点）: {_e}")
                if _anchor_dt is None:
                    _int_anchor = int(_state.last_ticket_submitted_at) if _state else 0
                    if _int_anchor > 0:
                        _anchor_dt = _dt.fromtimestamp(_int_anchor, tz=_tz.utc)
                if _anchor_dt is not None and rows:
                    # DB created_at 是 naive UTC（后端建消息用 utcnow），统一按 UTC 比较
                    # （0825 实锤：naive vs 本地时区差 8h 会把消息全滤空）。
                    _total = len(rows)
                    rows = [r for r in rows if _ca(r.get("created_at", "")) > _anchor_dt]
                    logger.info(f"[chat_markdown] 工单分割: 上一单提交时刻后消息 {len(rows)}/{_total}")
                if rows:
                    db_turns = [{"role": r["role"], "content": r["content"],
                                 "created_at": r.get("created_at", "")} for r in rows]
                    mem_turns = list(memory.turns)
                    if mem_turns:
                        # 顺序校正：MySQL messages.sequence 有落库竞态——用户消息是前端
                        # fire-and-forget、AI 回复是后端流式落库，连发消息时落库先后
                        # ≠ 真实对话先后。memory.turns 在内存里按真实顺序 append，是权威。
                        # 用 memory 的最近 N 轮替换 MySQL 尾部，早于 memory 窗口的老消息
                        # 顺序稳定，保留 MySQL 部分。
                        #
                        # 对齐判断 = 位置一一对应 + 截断前缀「确认」：流式落库竞态会把
                        # 消息截成超短前缀（0825 事故：AI 补充轮追问只剩首字「好」），
                        # 前缀只用来确认「对齐位置上的两条是同一条被截断的」，从而用
                        # memory 完整版替换——绝不能拿前缀在 memory 里「搜索」（AI 连续
                        # 追问都以「好的，」开头，搜第一条前缀命中必错位，后几轮全被
                        # 填成第一轮的内容）。窗口外的截断轮 memory 无对应版本，保留
                        # 原样（宁显残缺不显示错内容）。
                        def _same_turn(a, b):
                            if (a.get("role") or "").lower() != (b.get("role") or "").lower():
                                return False
                            ca = (a.get("content") or "").strip()
                            cb = (b.get("content") or "").strip()
                            if ca == cb:
                                return True
                            if len(ca) <= 4 and len(cb) > 4 and cb.startswith(ca):
                                return True
                            if len(cb) <= 4 and len(ca) > 4 and ca.startswith(cb):
                                return True
                            return False

                        matched = -1
                        for i in range(len(db_turns) - 1, -1, -1):
                            if _same_turn(db_turns[i], mem_turns[-1]):
                                matched = i
                                break
                        if matched >= 0:
                            # 从 matched 向前顺序延伸：找 memory 窗口在 db 里的起点，
                            # 起点之前用 db、之后整体用 memory。直接 db[:matched]+mem
                            # 在 db 完整时会把 memory 窗口前段重复一遍（附件出现重复轮）。
                            first_idx = matched
                            for _k in range(1, len(mem_turns)):
                                _j = matched - _k
                                if _j >= 0 and _same_turn(db_turns[_j], mem_turns[-1 - _k]):
                                    first_idx = _j
                                else:
                                    break
                            turns = db_turns[:first_idx] + mem_turns
                            # 对齐中途断裂（need_info 等轮 DB 落库文案与 memory 记录
                            # 版本不一致，_same_turn 失配提前 break）时，db 前缀里与
                            # memory 窗口同 (role, content) 的轮次保留在前缀侧就成段
                            # 重复——统一剔除前缀侧副本、保 memory 完整版（0907 生产
                            # 实锤：附件 md 整段重复 7 轮；含旧版上传轮去重场景）。
                            _mem_keys = {(t.get("role") or "user").lower() + "\x00"
                                         + (t.get("content") or "").strip() for t in mem_turns}
                            turns = [t for t in db_turns[:first_idx]
                                     if ((t.get("role") or "user").lower() + "\x00"
                                         + (t.get("content") or "").strip()) not in _mem_keys] + mem_turns
                            logger.info(f"[chat_markdown] MySQL 尾部顺序已用 memory 校正: session={sid}, "
                                        f"db={len(db_turns)}, mem={len(mem_turns)}, first={first_idx}")
                        else:
                            turns = db_turns
                            logger.info(f"[chat_markdown] MySQL 尾部未在 memory 中匹配，保持 MySQL 顺序: session={sid}")
                    else:
                        turns = db_turns
                    logger.info(f"[chat_markdown] 使用 MySQL 全量历史: session={sid}, turns={len(turns)}")
                else:
                    logger.info(f"[chat_markdown] MySQL 无记录，回退 memory turns: session={sid}, turns={len(turns)}")
            except Exception as e:
                logger.warning(f"[chat_markdown] MySQL 历史读取失败，回退 memory turns: session={sid}, err={e}")
            doc = await create_chat_markdown_attachment(
                sid, turns, title=ticket.get("title") or "",
                user_images=_user_images or None)
            if doc:
                ticket["attachments"] = (ticket.get("attachments") or []) + [doc]
        except Exception:
            logger.warning(f"[chat_markdown] 附加失败，降级无附件: session={ticket.get('session_id', '')}",
                           exc_info=True)

    async def get_ticket(self, session_id: str) -> dict:
        """只读获取工单数据，不改变状态"""
        await self._ensure_clients()
        memory = await self._memory_manager.get_memory(session_id)
        agent_state = _load_agent_state(memory.metadata) or AgentState(session_id=session_id)
        ticket = await self._build_ticket(session_id, agent_state, memory,
                                          prefill_project=agent_state.pending_prefill_project)
        # 彻底根治：_build_ticket 每次都用 int(time.time()) 重写 created_at（读取时刻），并非工单真实创建时间。
        # 提交时（submit / confirm_submit）已把真实创建时间持久化到 last_submitted_ticket.submitted_at，
        # 这里用持久化的真实创建时间覆盖，避免详情页显示「打开详情那一刻」的时间。
        submitted_at = (agent_state.last_submitted_ticket or {}).get("submitted_at")
        if submitted_at:
            ticket["created_at"] = submitted_at
        return ticket

    async def submit(self, session_id: str, created_by: str = "", force: bool = False) -> dict:
        """生成工单并存库。

        force=True：收集轮数超限强制提单，只校验 project（required_fields 由
        _build_ticket 兜底），不再因 LLM 动态字段卡住。"""
        await self._ensure_clients()
        memory = await self._memory_manager.get_memory(session_id)
        agent_state = _load_agent_state(memory.metadata) or AgentState(session_id=session_id)
        self._clear_quick_flow_state(agent_state)

        # 兜底保护：直接调 API 绕过 _agent_think 时的基础校验
        can_submit, reason = _can_submit(agent_state)
        if not can_submit:
            raise ValueError(reason)
        # 若尚未决定所需字段，先决定（确保 backfill 有目标字段清单可用）
        if agent_state.required_fields is None:
            await self._decide_ticket_fields(session_id, agent_state, memory)
        # 提单关口回填：主对话 LLM 可能没把用户说过的字段写进 collected_info
        await self._backfill_collected_info(session_id, agent_state, memory)
        # 项目不在对话路径校验——用户在确认弹窗中搜索选择项目，_check_required_fields
        # 在 confirm_submit 时校验 project/project_id。submit() 只卡 required_fields。
        if not force:
            ready, missing = _assess_ticket_readiness(agent_state)
            if not ready:
                # 收集模式中用户补充完整后 LLM 会 submit → 自动生成草稿弹窗，
                # 不需要点按钮。文案按实际行为写。
                raise ValueError(f"工单信息不足，还差：{'、'.join(missing)}。补充后我自动生成工单。")

        ticket = await self._build_ticket(session_id, agent_state, memory,
                                          prefill_project=agent_state.pending_prefill_project)
        if _is_usp_requirement_or_bug_ticket(ticket) and not await _has_usp_ticket_access(created_by):
            logger.warning(
                f"[submit] 拒收非 USP 版本参与人员的 USP 需求/Bug 工单: "
                f"session={session_id}, user={created_by}, type={ticket.get('type')}"
            )
            raise ValueError(_USP_TEAM_REQUIRED)

        # 同一会话多次转单：ticket_seq 自增，确保 external_id 唯一（不同话题各自独立工单）
        agent_state.ticket_seq += 1
        ticket["ticket_seq"] = agent_state.ticket_seq

        # 对话记录截图附加（入库前：失败静默降级，不阻塞提单）
        await self._attach_chat_snapshot(ticket, memory)

        # ---- 存储到 tasks 表（source='ai'，按 (source, external_id) 幂等 upsert）----
        from ai.core.task_adapter import upsert_task
        record = upsert_task(ticket, created_by=created_by)
        db_id = record.id
        ticket["db_id"] = db_id
        logger.info(f"工单已入库: session_id={session_id}, db_id={db_id}, seq={agent_state.ticket_seq}, "
                    f"title={ticket.get('title', '')}, type={ticket.get('type', '')}")

        _reset_state_after_submit(agent_state, memory, ticket, db_id)
        # 对话记录附件回改文件名（生成时拿不到工单 id）；mock 全栈测试无
        # 该函数/DB，import/执行失败都不阻塞提单
        try:
            from ai.core.task_adapter import rename_chat_record_attachments
            rename_chat_record_attachments(db_id)
        except Exception:
            logger.debug(f"[chat_markdown] 对话记录附件改名跳过: db_id={db_id}")
        await self._memory_manager.save_memory(memory)

        # ---- 加入待派单池 + 通知 Worker 立即派单 ----
        try:
            await self._memory_manager.add_pending_ticket(session_id)
            logger.info(f"工单已加入待派单池: session_id={session_id}, db_id={db_id}")
        except Exception as e:
            logger.warning(f"加入待派单池失败: session_id={session_id}, error={e}")
        try:
            await self._memory_manager.publish_new_ticket(db_id)
            logger.info(f"已发布派单事件: db_id={db_id}")
        except Exception as e:
            logger.warning(f"发布派单事件失败: db_id={db_id}, error={e}")

        return {
            "type": "ticket",
            "data": {
                "ticket": ticket,
                "db_id": db_id,
                "notice": "工单已生成并保存，等待自动派单。",
            },
            "agent_state": _agent_state_summary(agent_state),
        }

    async def _generate_missing_ask(self, missing: list[str], state: AgentState,
                                    memory, via_button: bool = False) -> str:
        """提单判缺时的追问话术：LLM 现场生成自然问句（不用固定模板）。

        触发频率低（LLM 违规喊 submit 被拦 / 用户直接点按钮），flash 无思考生成
        一句追问；生成失败才退 _missing_info_message 平铺陈述。
        via_button：按钮路径——把全部缺失项合并一次问，方便用户一次补全。"""
        try:
            from ai.core import get_intent_client
            _llm = await get_intent_client()
            _recent = []
            for t in memory.turns[-6:]:
                c = (t.get("content") or "").strip()
                if c:
                    _recent.append(
                        f"{'用户' if (t.get('role') or '').lower() == 'user' else '助手'}：{c[:150]}")
            _collected = "、".join(f"{k}={v}" for k, v in
                                   (state.collected_info or {}).items() if v) or "（暂无）"
            _hint = ("用户点了「转工单」按钮但信息不全：把全部缺失项合并成一句话追问，"
                     "方便用户一次性补全。" if via_button else
                     "把缺失项合并成一句自然的开放式追问（工程师口吻，可结合已收集内容），"
                     "禁止逐项追问、禁止机械罗列清单。")
            _proj_known = ""
            _pf = state.pending_prefill_project or state.mentioned_project
            if _pf:
                # 项目已定（预填/提及持久化命中）：明说，防 LLM 把项目当缺口追问
                # （0828 冒烟实锤：预填已命中仍问「您所在的项目名称是什么」）
                _proj_known = (f"\n🔴 关联项目已确定为「{_pf['name']}」（系统已记录，"
                               f"弹窗中用户可改）：禁止追问项目名称/站点，"
                               f"只问上面列出的缺失项。\n")
            prompt = (
                f"用户正在提交工单，系统校验后还缺这些信息：{'、'.join(missing)}\n"
                f"已收集到的信息：{_collected}\n"
                f"最近对话：\n" + "\n".join(_recent) + "\n"
                f"{_proj_known}\n"
                f"{_hint}\n只输出这句追问本身，不要前缀、引号或解释。"
            )
            out = await asyncio.wait_for(_llm.complete(
                prompt=prompt, max_tokens=150, temperature=0.5, thinking=False),
                timeout=5.0)
            text = (out or "").strip().strip('"「」').strip()
            # 后验门：删掉 LLM 即兴加的项目问句（缺失清单不含项目，删除无信息
            # 损失）；删光（整段都在问项目）= 生成无效 → 走平铺兜底
            text = _strip_project_ask(text)
            if text:
                return text
        except Exception as e:
            logger.warning(f"[missing_ask] LLM 生成追问失败，退平铺兜底: {e}")
        return _missing_info_message(missing, via_button=via_button)

    async def prepare_ticket(self, session_id: str, created_by: str = "") -> dict:
        """生成工单草稿（路径1：按钮转工单）。保底必填字段未收集齐时直接拦截，
        不生成草稿，返回 not_ready + 缺失项，引导用户回对话补充。

        0903 路径统一：按钮与对话的唯一区别是意图来源（用户点按钮 vs LLM 识别
        转工单意图），后续流程合一——无项目来源时先出项目选择题（与对话闸门
        同源模板），答编号经 stream 的 choice 校验池还原预填，字段齐自动弹窗、
        不齐转收集，全部走 stream 现成链路。项目仍永不拦对话：只有这里和
        对话闸门两处出题，弹窗必选仍是最终兜底。"""
        await self._ensure_clients()
        memory = await self._memory_manager.get_memory(session_id)
        agent_state = _load_agent_state(memory.metadata) or AgentState(session_id=session_id)
        if self._clear_quick_flow_state(agent_state):
            logger.info(f"[prepare] 清理残留快速提单状态，改走常规按钮提单: session={session_id}")
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)

        # 闭环保护：已提交的会话不允许重复提单
        can_submit, reason = _can_submit(agent_state)
        _log_ticket_state(agent_state, "prepare_ticket")
        if not can_submit:
            logger.info(f"[prepare] 重复提单拦截: phase={agent_state.phase}")
            return {"code": 1, "message": reason}

        # 已有待确认草稿（弹窗弹过被取消）→ 直接返回草稿重新弹窗，
        # 不重新 decide 判缺——工具循环弹窗前已收集齐字段，按钮只是让用户
        # 再看一眼草稿。重新 decide 会按新对话定新字段，与草稿内容不一致。
        _existing_draft = memory.metadata.get("ticket_draft")
        if _existing_draft:
            check = _check_required_fields(_existing_draft)
            _existing_draft["missing_fields"] = check["missing"]
            await self._memory_manager.save_memory(memory)
            logger.info(f"[prepare] 复用待确认草稿重新弹窗: session={session_id}")
            return {
                "stage": "draft_ready" if check["ok"] else "need_fields",
                "draft": _existing_draft,
                "missing_fields": check["missing"],
                "prompt": check["prompt"],
                "ticket_ready": True,
            }

        # ---- 项目引导闸门（0903 路径统一）：无草稿、无项目来源、没出过题 →
        # 先出编号选择题（对话闸门同源模板，候选=名下+票史优先），话术写进
        # 对话 turns。答编号走 stream：choice 命中还原预填 → 字段齐自动弹窗
        # （_pf_fresh）、不齐转收集。出过题没答（candidates 挂着）不重复出题，
        # 弹窗必选兜底。
        # 出题同轮预置信息补充环节（对话闸门同款，0827 生产实锤防护）：先 decide
        # 定清单并挂 collecting——否则答编号轮 backfill 会把模糊话术抠成字段值
        # 凑假齐直达弹窗，信息补充整个被跳过。收集模式无 backfill，假齐封死；
        # decide 判真无缺口（空清单）则答完编号直达弹窗。
        _pf_src = agent_state.pending_prefill_project or agent_state.mentioned_project
        # 诊断行：一次点按钮为什么出/不出项目题，日志一眼可辨（排查盲区：
        # 降级路径原本静默，出了问题只能靠猜）
        logger.info(f"[prepare] 项目闸门判定: session={session_id}, "
                    f"created_by={created_by or '(空)'!r}, "
                    f"pf_src={(_pf_src or {}).get('name', '(无)') if _pf_src else '(无)'}, "
                    f"asked={agent_state.project_asked}, "
                    f"via_dialog={agent_state.project_via_dialog}, "
                    f"ask_replied={agent_state.project_ask_user_replied}, "
                    f"amb={len(agent_state.ambiguous_project_candidates or [])}")
        if (not _pf_src and not agent_state.project_asked
                and not agent_state.project_via_dialog
                and not _existing_draft):
            if agent_state.ambiguous_project_candidates:
                # 歧义挂起时点按钮（0903 路径统一，对话闸门同款）：编号题
                # 直接用歧义候选（票史近度已排前 5），挂起清空——否则票史
                # 列表与对话侧歧义反问块自相矛盾
                _gate_cands = agent_state.ambiguous_project_candidates
                agent_state.ambiguous_project_candidates = []
            else:
                try:
                    _gate_cands = await self._get_project_candidates(
                        created_by)
                except Exception as e:
                    logger.warning(f"[prepare] 项目候选查询失败(降级字段拦截): {e}")
                    _gate_cands = []
            if not _gate_cands:
                logger.info(f"[prepare] 项目候选为空，降级走字段校验: "
                            f"created_by={created_by or '(空)'!r}")
            if _gate_cands:
                if agent_state.required_fields is None:
                    await self._decide_ticket_fields(session_id, agent_state, memory)
                _, _ask_missing = _assess_ticket_readiness(agent_state)
                if _ask_missing:
                    agent_state.ticket_collecting = _ask_missing
                agent_state.project_asked = True
                agent_state.project_candidates = _gate_cands
                agent_state.project_ask_user_replied = False  # 新题重置防抖（ORS-985）
                ask_text = _build_project_choice_ask(_gate_cands)
                memory.turns.append({"role": "assistant", "content": ask_text})
                _save_agent_state(memory, agent_state)
                await self._memory_manager.save_memory(memory)
                logger.info(f"[prepare] 项目引导出题({len(_gate_cands)}个): session={session_id}, "
                            f"collecting={agent_state.ticket_collecting}")
                # missing_info 空：旧前端按 length>0 挂「转工单前请补全」常驻
                # 卡片+角标——项目题被当字段拦截误导；空数组卡片不渲染、Toast
                # 变中性。新前端 isProjectAsk 分支不读此字段，零影响。
                return {
                    "code": 1,
                    "stage": "not_ready",
                    "missing_info": [],
                    "message": ask_text,
                    # 项目编号题≠字段拦截：前端据此不挂「信息不足」
                    # 引导卡片、不发「还差N项」Toast（题面气泡即完整引导）
                    "project_ask": True,
                    # 结构化候选：前端渲染可点按钮，点击=以用户身份发送序号，
                    # 走既有编号还原→预填→自动弹窗链路（后端零新逻辑）
                    "project_choices": [
                        {"index": i, "name": str(c.get("name") or "").strip(),
                         "code": str(c.get("code") or "").strip()}
                        for i, c in enumerate(_gate_cands, 1)
                    ],
                }
        elif (not _pf_src and not _existing_draft
              and agent_state.project_asked
              and agent_state.project_candidates
              # ORS-985 防抖：用户出题后已发过非序号消息（解释/"不在里面"/
              # 坚持转工单）→ 不再重发同一道题。重出=骚扰，且长题面气泡挤占
              # 对话窗口把原始问题顶出上下文（1019 实锤：阈值问题被挤掉后
              # AI 反问"具体问题是什么"）。项目留空走弹窗必选兜底。
              and not agent_state.project_ask_user_replied):
            # 项目题挂着未答时点按钮（asked=True∧候选挂着∧无预填无草稿）：
            # 用户点转工单=明确要提单，第一道门是项目——重出编号题（带按钮）
            # 比「字段拦截却漏说项目」清晰（0903 实测：出题未答点按钮出
            # 「还差3项字段」卡片，用户不知道项目还等着答）。候选用挂着的
            # （不重查），state 不动（asked/candidates/collecting 均已挂），
            # 话术不重复落 turns（同题不进两遍上下文）。
            _gate_cands = agent_state.project_candidates
            logger.info(f"[prepare] 项目题挂着未答，重出题({len(_gate_cands)}个): "
                        f"session={session_id}")
            # missing_info 空：同上，防旧前端挂「补全信息」卡片
            return {
                "code": 1,
                "stage": "not_ready",
                "missing_info": [],
                "message": _build_project_choice_ask(_gate_cands),
                "project_ask": True,
                "project_choices": [
                    {"index": i, "name": str(c.get("name") or "").strip(),
                     "code": str(c.get("code") or "").strip()}
                    for i, c in enumerate(_gate_cands, 1)
                ],
            }

        # 必填字段校验（required_fields，不含项目）——不足则不开弹窗，回对话补充。
        # 项目不在对话中收集：弹窗打开后用户搜索选择项目，未选项目前端禁止提交。
        # 首次转单：decide 决定字段清单。
        # ⚠️ 不回填（backfill）：backfill 从对话文本提取字段，会把用户的问题
        # 当答案幻觉填满（日志实锤：问「如何配置输送线」被回填成 specific_goal
        # 等 3 个字段 → 判定齐 → 直接弹窗，用户没答过任何字段却被告知不缺）。
        # 字段齐不齐只认主 LLM 在对话中真实收集的 collected_info。
        if agent_state.required_fields is None:
            await self._decide_ticket_fields(session_id, agent_state, memory)
        ready, missing = _assess_ticket_readiness(agent_state)
        if not ready:
            logger.info(f"[prepare] 信息不足拦截: session={session_id}, "
                        f"type={agent_state.ticket_type or '(未判定)'}, missing={missing}")
            # 写入对话 memory，让聊天区也出现追问（不只是 Toast）
            chat_msg = await self._generate_missing_ask(missing, agent_state, memory,
                                                        via_button=True)
            memory.turns.append({"role": "assistant", "content": chat_msg})
            # 标记 ticket_collecting：告诉下一轮 LLM 切换到工单填写模式，停止诊断
            agent_state.ticket_collecting = missing
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)
            return {
                "code": 1,
                "stage": "not_ready",
                "missing_info": missing,
                # 与 memory.turns 同一条 LLM 话术（chat_msg）——此前这里返回另一条
                # 固定文案，前端落库后 DB/memory 两版并存，附件拼接对不上号成段重复
                "message": chat_msg,
            }

        # 0828 新规则：按钮路径话术仍零项目（不出题不追问），但**预填恢复**——
        # 用户之前在对话里提过项目（mentioned_project 跨轮持久）时，弹窗
        # project 字段直接预填，领导「点按钮没预填」的真实原因即此。弹窗可改。
        _pf = _pf_src
        ticket = await self._build_ticket(session_id, agent_state, memory,
                                          prefill_project=_pf)
        ticket["ticket_seq"] = agent_state.ticket_seq + 1
        check = _check_required_fields(ticket)
        ticket["missing_fields"] = check["missing"]
        memory.metadata["ticket_draft"] = ticket
        # decide 的字段清单+prefilled 回填随草稿一起落盘：confirm 复核要用同一份
        # 清单。0902 生产实锤：这里漏存 → confirm 读到 required_fields=None →
        # 重新 decide 发明一套新字段 key，collected_info 旧 key 的值对不上，
        # 弹窗提交被「信息不足」连拦两次。
        _save_agent_state(memory, agent_state)
        await self._memory_manager.save_memory(memory)

        logger.info(f"[prepare] session={session_id}, stage={'draft_ready' if check['ok'] else 'need_fields'}, "
                    f"ticket_ready=True, missing={check['missing']}"
                    + (f", prefill={_pf['name']}" if _pf else ""))
        return {
            "stage": "draft_ready" if check["ok"] else "need_fields",
            "draft": ticket,
            "missing_fields": check["missing"],
            "prompt": check["prompt"],
            "ticket_ready": True,
            # 预填有感知（前端有 message 通道则展示）：让用户知道项目已带上、可改
            **({"message": f"项目已预填为「{_pf['name']}」（可在弹窗中修改）。"}
               if _pf else {}),
        }

    # ================================================================
    # 快速提单（ORS-1332）：一句话提 bug/需求
    # ================================================================

    async def _reject_usp_ticket_without_access(self, request, state: AgentState, memory,
                                                   project: Optional[Dict[str, str]], ttype: str):
        """USP 需求/Bug 仅限 USP 版本参与人员提交：名单外用户在快速提单分支直接拒绝并清状态。"""
        if not project or not _is_usp_product_project(project):
            return None
        if _normalize_quick_type(ttype) not in ("bug", "feature"):
            return None
        if await _has_usp_ticket_access(getattr(request, "created_by", "") or ""):
            return None
        self._clear_quick_flow_state(state)
        state.project_candidates = []
        state.project_asked = False
        state.project_ask_user_replied = False
        _save_agent_state(memory, state)
        await self._memory_manager.save_memory(memory)
        logger.info(
            f"[quick_ticket] 拒绝非 USP 版本参与人员提交 USP 需求/Bug: "
            f"session={request.session_id}, user={getattr(request, 'created_by', '')!r}, type={ttype}"
        )
        data = await self._finalize_diagnosis(
            request.session_id, state, "", "ask", _USP_TEAM_REQUIRED, streaming=True)
        data["quick_ticket"] = {"ticket_type": ttype, "stage": "denied"}
        return _USP_TEAM_REQUIRED, data

    async def _quick_ticket_branch(self, request, state: AgentState, memory,
                                   quick_call: Optional[dict] = None,
                                   project_hint: Optional[dict] = None):
        """快速提单分支（SSE）：一句话 → 选项目 →（USP产品）选版本 → 弹窗。

        与普通提单的边界：
          - 只在规划器调用 quick_ticket（新触发）或快速状态等待描述/项目/版本回答时进入；
          - 用户只说「我要提bug/提需求」、还没描述内容 → 先追问一句具体现象，
            下一轮回答成为概述，再继续选项目/版本；
          - 不调主 LLM、不 decide 字段、不判缺——类型和概述来自用户首句，
            其他字段由确认弹窗收集；
          - 非 USP产品：草稿直接进「普通单」确认弹窗（弹窗自带协商阶段）；
          - USP产品：先出 `version_ask`，前端版本面板选定后调
            POST /api/ai/qa/ticket/quick 生成带版本的草稿并弹窗。
        """
        # ---- 1. 触发/补描述：新触发初始化；只表达意图没内容时先追问一句 ----
        qt = state.quick_ticket or {}
        prev_type = _normalize_quick_type(qt.get("ticket_type"))
        prev_summary = str(qt.get("summary") or "").strip()
        awaiting_summary = bool(prev_type and not prev_summary)
        ttype = prev_type
        summary = prev_summary
        if quick_call:
            call_type = _normalize_quick_type(quick_call.get("ticket_type"))
            if not call_type:
                # 类型非法：不强行进入快速流程，交回普通对话链路
                logger.info(f"[quick_ticket] 类型非法，回落普通链路: "
                            f"type={quick_call.get('ticket_type')!r}")
                return
            call_summary = str(quick_call.get("summary") or "").strip()
            if awaiting_summary:
                # 补描述轮：规划器把用户这轮描述提炼成 summary 就用它；
                # 若仍为空（用户回答「暂无上述信息」等无信息内容），不再重复同一追问，
                # 用占位概述继续选项目/版本、进弹窗补充。
                ttype = call_type or prev_type
                summary = call_summary or _QUICK_SUMMARY_FALLBACK
            else:
                # 新触发/换单：覆盖旧状态（含旧草稿）
                if state.quick_ticket or memory.metadata.get("ticket_draft"):
                    logger.info(f"[quick_ticket] 新快速单覆盖旧状态: session={request.session_id}")
                memory.metadata.pop("ticket_draft", None)
                ttype = call_type
                summary = call_summary
                state.quick_project = None
                state.quick_version = None
                state.required_fields = None      # 快速模式不在对话里判缺
                state.ticket_collecting = []
                state.ticket_ready = False
                state.collect_rounds = 0
                state.field_ask_rounds = {}
                _keep_ref = bool(
                    getattr(request, "reference_ticket_ids", None)
                    or getattr(request, "reference_ticket_id", None))
                if not _keep_ref:
                    # 用户显式引用历史工单（单张或多张）提扩展单时保留引用上下文
                    # （供规划器/来源关系用）；无引用（或明确清除）仍清空防跨单残留。
                    _clear_ticket_reference_state(state)
                state.ticket_fast_lane = False
                state.tool_loop_active = False
                state.collected_info = {}
                state.project_asked = False
                state.project_candidates = []
                state.project_ask_user_replied = False
                state.project_via_dialog = False
                state.pending_prefill_project = None
                state.mentioned_project = None
                state.ambiguous_project_candidates = []
                logger.info(f"[quick_ticket] 触发: session={request.session_id}, "
                            f"type={ttype}, summary={summary[:50]!r}")
        elif awaiting_summary:
            # 等待补描述轮（规划器没调用 quick_ticket）：本轮用户回答就是概述
            ttype = prev_type
            summary = str(request.query or "").strip()

        if not ttype:
            logger.info(f"[quick_ticket] 无有效快速单状态，跳过: session={request.session_id}")
            return
        summary = summary[:_QUICK_SUMMARY_MAX]
        # 项目/版本回答轮继承本单指名，新单不得继承上一单的人名。
        name = qt.get("requested_assignee", "") if not quick_call or awaiting_summary else ""
        candidate = (quick_call or {}).get("requested_assignee")
        if isinstance(candidate, str) and candidate.strip():
            candidate = candidate.strip()
            if candidate in (request.query or "") and await asyncio.to_thread(_assignee_is_real, candidate):
                name = candidate
        state.quick_ticket = {"ticket_type": ttype, "summary": summary}
        if name:
            state.quick_ticket["requested_assignee"] = name
        state.ticket_type = ttype
        state.problem_summary = summary

        # 规划器同轮捕捉到的项目（简称唯一命中/上单指代）→ 直接用，跳过项目题。
        # 数据来自 planner mention 的服务端校验（_match_project_mention），
        # 与普通提单的提及预填同一套防幻觉闸门。必须在 summary 为空提前返回前
        # 落进 state，否则「提USP的bug → 补描述」会把项目提及丢掉。
        if project_hint and not state.quick_project:
            _h = project_hint if isinstance(project_hint, dict) else {}
            _hn = str(_h.get("name") or "").strip()
            if (_hn == _USP_PRODUCT_NAME
                    and not _has_usp_project_attribution(request.query or "")):
                # 规划器把正文里顺带提到的 usp 误当项目提及时拒收，避免走成 USP 单
                logger.info(
                    f"[quick_ticket] 拒收 USP 项目提示（本轮原话未明确归属 USP）: "
                    f"session={request.session_id}, query={str(request.query or '')[:60]!r}")
            elif _hn:
                state.quick_project = {
                    "name": _hn,
                    "code": str(_h.get("code") or "").strip(),
                }
                state.project_candidates = []
                state.project_asked = False
                state.project_ask_user_replied = False
                state.pending_prefill_project = None
                state.mentioned_project = None
                logger.info(f"[quick_ticket] 规划器项目提及直接采用: "
                            f"{_hn}({state.quick_project['code']}), "
                            f"session={request.session_id}")

        if not summary:
            # 只表达「我要提bug/提需求」、还没描述内容：先追问一句具体现象，
            # 下一轮用户回答自动成为概述（继续选项目/版本/弹窗）。
            # 同轮已明确提到项目（如「提一个USP的bug单」）先记下，下一轮补完
            # 描述后直接跳到版本/草稿，不再让用户重复选项目。
            state.quick_version = None
            if not state.quick_project and _has_usp_project_attribution(request.query or ""):
                _usp = await self._get_usp_product_project()
                if _usp:
                    state.quick_project = {
                        "name": str(_usp.get("name") or "").strip(),
                        "code": str(_usp.get("code") or "").strip(),
                    }
                    state.project_candidates = []
                    state.project_asked = False
                    state.project_ask_user_replied = False
                    state.pending_prefill_project = None
                    state.mentioned_project = None
                    logger.info(f"[quick_ticket] 补描述前记下项目提及: "
                                f"{state.quick_project['name']}({state.quick_project['code']}), "
                                f"session={request.session_id}")
            _denied = await self._reject_usp_ticket_without_access(
                request, state, memory, state.quick_project, ttype)
            if _denied:
                text, data = _denied
                yield {"event": "token", "data": text}
                yield {"event": "result", "data": data}
                return
            _save_agent_state(memory, state)
            await self._memory_manager.save_memory(memory)
            text = _build_quick_summary_ask(ttype)
            logger.info(f"[quick_ticket] 只表达意图，追问描述: "
                        f"session={request.session_id}, type={ttype}")
            data = await self._finalize_diagnosis(
                request.session_id, state, "", "ask", text, streaming=True)
            data["quick_ticket"] = {"ticket_type": ttype, "stage": "summary"}
            yield {"event": "token", "data": text}
            yield {"event": "result", "data": data}
            return

        qt = state.quick_ticket

        # ---- 2. 项目：已定 → 跳过；能从本轮原话还原 → 落定；否则出题 ----
        project = state.quick_project
        if not project:
            pool = state.project_candidates or await self._quick_project_pool(
                request.created_by)
            project = self._match_quick_project(request.query, pool)
            if not project and _is_none_project_text(request.query):
                # 1329：聊天题/按钮发「没有我的项目」→ 不再追问项目，
                # 生成无项目草稿，打开确认弹窗全量搜索（不预勾兜底）。
                state.project_via_dialog = True
                state.project_candidates = []
                state.project_asked = False
                state.project_ask_user_replied = False
                state.pending_prefill_project = None
                project = {"name": "", "code": ""}
                logger.info(f"[quick_ticket] 用户选「没有我的项目」→ "
                            f"转普通弹窗全量搜索: session={request.session_id}")
            if project:
                state.quick_project = project
                state.project_candidates = []
                state.project_asked = False
                state.project_ask_user_replied = False
                state.pending_prefill_project = None
                state.mentioned_project = None
                logger.info(f"[quick_ticket] 项目还原: {project['name']}"
                            f"({project['code']}), session={request.session_id}")
            else:
                if not pool:
                    # 一个项目都查不到：不猜，提示走弹窗/联系管理员；清快速状态
                    state.quick_ticket = None
                    state.quick_project = None
                    state.quick_version = None
                    state.project_candidates = []
                    state.project_asked = False
                    text = ("没有查到可关联的项目，暂时不能直接出单。"
                            "请稍后在「转工单」弹窗里搜索选择项目，或联系管理员配置项目权限。")
                    data = await self._finalize_diagnosis(
                        request.session_id, state, "", "ask", text, streaming=True)
                    yield {"event": "token", "data": text}
                    yield {"event": "result", "data": data}
                    return
                state.project_asked = True
                state.project_candidates = pool
                state.project_ask_user_replied = False
                _save_agent_state(memory, state)
                await self._memory_manager.save_memory(memory)
                text = _build_quick_project_ask(pool)
                logger.info(f"[quick_ticket] 项目出题({len(pool)}个): "
                            f"session={request.session_id}")
                data = await self._finalize_diagnosis(
                    request.session_id, state, "", "ask", text, streaming=True)
                data["project_ask"] = True
                data["project_choices"] = [
                    {"index": i, "name": str(c.get("name") or "").strip(),
                     "code": str(c.get("code") or "").strip()}
                    for i, c in enumerate(pool, 1)
                ]
                data["quick_ticket"] = {
                    "ticket_type": qt.get("ticket_type"),
                    "summary": qt.get("summary"),
                    "stage": "project",
                }
                yield {"event": "token", "data": text}
                yield {"event": "result", "data": data}
                return

        # ---- 2.5 USP 需求/Bug：仅 USP 版本参与人员可提（版本待定同受限） ----
        if _is_usp_product_project(project):
            _denied = await self._reject_usp_ticket_without_access(
                request, state, memory, project, ttype)
            if _denied:
                text, data = _denied
                yield {"event": "token", "data": text}
                yield {"event": "result", "data": data}
                return

        # ---- 3. USP产品：版本必选（前端版本面板；对话里直接报版本号也接受） ----
        version: Optional[Dict[str, str]] = None
        if _is_usp_product_project(project):
            version = _normalize_usp_version(state.quick_version)
            if not version:
                version = _parse_usp_version_text(request.query)
            if version:
                state.quick_version = version
            else:
                state.project_candidates = []
                state.project_asked = False
                _save_agent_state(memory, state)
                await self._memory_manager.save_memory(memory)
                text = _build_quick_version_ask(
                    _normalize_quick_type(qt.get("ticket_type")) or "bug",
                    _USP_PRODUCT_NAME)
                logger.info(f"[quick_ticket] 版本出题: session={request.session_id}, "
                            f"project={project['name']}")
                data = await self._finalize_diagnosis(
                    request.session_id, state, "", "ask", text, streaming=True)
                data["version_ask"] = True
                data["quick_ticket"] = {
                    "ticket_type": qt.get("ticket_type"),
                    "summary": qt.get("summary"),
                    "project": project["name"],
                    "project_id": project["code"],
                    "stage": "version",
                }
                yield {"event": "token", "data": text}
                yield {"event": "result", "data": data}
                return

        # ---- 4. 生成草稿 → review 弹窗（非 USP 在这里直接弹；USP 版本已定也走这里） ----
        draft = self._quick_draft_for_state(request.session_id, state, memory,
                                            project, version)
        check = _check_required_fields(draft)
        draft["missing_fields"] = check["missing"]
        memory.metadata["ticket_draft"] = draft
        state.required_fields = None
        state.ticket_collecting = []
        state.collect_rounds = 0
        # 快速单已落到草稿：清掉流程状态，后续补充/确认走普通草稿链路
        state.quick_ticket = None
        state.quick_project = None
        state.quick_version = None
        state.project_candidates = []
        state.project_asked = False
        state.project_ask_user_replied = False
        _save_agent_state(memory, state)
        await self._memory_manager.save_memory(memory)
        logger.info(f"[quick_ticket] 草稿就绪: session={request.session_id}, "
                    f"type={draft.get('type')}, project={draft.get('project')}, "
                    f"version={(draft.get('usp_version') or {}).get('semver', '-')}")
        yield {"event": "status", "data": {
            "stage": "review",
            "draft": draft,
            "missing_fields": check["missing"],
            "force_submit": False,
        }}
        msg = "工单草稿已生成，请在弹窗中填写信息并提交。"
        yield {"event": "token", "data": msg}
        data = await self._finalize_diagnosis(
            request.session_id, state, "", "answer", msg, streaming=True)
        if data.get("title"):
            yield {"event": "title", "data": {"title": data["title"]}}
        yield {"event": "result", "data": data}

    def _quick_draft_for_state(self, session_id: str, state: AgentState, memory,
                               project: Dict[str, str],
                               version: Optional[Dict[str, str]] = None,
                               version_pending: bool = False) -> dict:
        """构造快速单草稿：项目/版本已定，附件用本会话当前累积列表。"""
        attachments = (memory.metadata.get("agent_state") or {}).get(
            "attachments") or []
        draft = _build_quick_ticket_draft(
            session_id, state, project, version=version,
            attachments=[a for a in attachments if isinstance(a, dict)],
            version_pending=version_pending)
        draft["ticket_seq"] = state.ticket_seq + 1
        return draft

    async def prepare_quick_ticket(self, session_id: str, project_name: str,
                                   project_id: str = "",
                                   usp_version=None,
                                   usp_version_pending: bool = False,
                                   created_by: str = "", *, authenticated: bool = True) -> dict:
        """快速提单「选完版本」后的草稿生成（USP产品 版本面板调用）。

        请求来自前端版本面板：此时 state.quick_ticket/quick_project 已由
        `_quick_ticket_branch` 落盘。服务端复核项目（USP产品 固定放行；其他项目
        必须在该用户名下项目列表里），USP产品 必须带合法版本；生成草稿后返回
        `stage=draft_ready`，前端直接打开确认弹窗。
        """
        await self._ensure_clients()
        memory = await self._memory_manager.get_memory(session_id)
        state = _load_agent_state(memory.metadata) or AgentState(session_id=session_id)
        qt = state.quick_ticket or {}
        ttype = _normalize_quick_type(qt.get("ticket_type"))
        if not ttype or not str(qt.get("summary") or "").strip():
            return {"code": 1, "message": "没有待补全的快速提单，请重新发起提单"}
        name = (project_name or "").strip()
        if not name:
            return {"code": 1, "message": "请选择关联项目"}
        # 项目复核：USP产品 是产品型项目（无角色行），固定放行；其他项目必须是
        # 该用户名下项目，防止接口被用来绑定任意项目。
        if name == _USP_PRODUCT_NAME:
            usp = await self._get_usp_product_project()
            project = usp or {"name": _USP_PRODUCT_NAME, "code": str(project_id or "").strip()}
        else:
            # 与项目选择题同一份候选（票史+名下），避免「题里能选、接口拒收」
            owned = await self._get_project_candidates(created_by)
            project = self._match_project_choice(name, owned)
            if not project:
                return {"code": 1, "message": "项目不在你的项目列表中，请在弹窗中重新选择"}
        version = None
        version_pending = False
        if _is_usp_product_project(project):
            # USP 产品快速单只有需求/Bug 两类：仅 USP 研发名单成员可提交（版本待定同受限）
            if not authenticated or not await _has_usp_ticket_access(created_by):
                return {"code": 1, "message": _USP_TEAM_REQUIRED}
            if usp_version_pending:
                version_pending = True
            else:
                version = _normalize_usp_version(usp_version)
                if not version:
                    return {"code": 1,
                            "message": "USP产品的工单需要选择版本，或选择「版本待定」"}
        state.quick_project = project
        state.quick_version = version
        state.problem_summary = str(qt.get("summary") or state.problem_summary)
        state.ticket_type = ttype
        draft = self._quick_draft_for_state(
            session_id, state, memory, project, version,
            version_pending=version_pending)
        check = _check_required_fields(draft)
        draft["missing_fields"] = check["missing"]
        memory.metadata["ticket_draft"] = draft
        state.required_fields = None
        state.ticket_collecting = []
        state.collect_rounds = 0
        # 草稿已生成：清快速流程状态，后续确认/补充走普通草稿链路
        state.quick_ticket = None
        state.quick_project = None
        state.quick_version = None
        state.project_candidates = []
        state.project_asked = False
        _save_agent_state(memory, state)
        await self._memory_manager.save_memory(memory)
        logger.info(f"[quick_ticket] 版本面板生成草稿: session={session_id}, "
                    f"type={ttype}, project={project['name']}, "
                    f"version={(version or {}).get('semver', '待定' if version_pending else '-')}")
        return {
            "code": 0,
            "stage": "draft_ready" if check["ok"] else "need_fields",
            "draft": draft,
            "missing_fields": check["missing"],
            "prompt": check["prompt"],
            "ticket_ready": True,
        }

    async def confirm_submit(self, session_id: str, overrides: dict = None,
                             created_by: str = "", save_draft: bool = False, *,
                             authenticated: bool = True) -> dict:
        """确认提交工单（路径1：弹窗确认后），再次校验必填字段后入库。

        ``save_draft=True``：不校验必填、不派单/通知，落一条 status=DRAFT 的草稿工单。
        """
        await self._ensure_clients()
        memory = await self._memory_manager.get_memory(session_id)
        draft = memory.metadata.get("ticket_draft")
        if not draft:
            return {"code": 1, "message": "没有待确认的工单草稿"}
        # 弹窗所见即所得：以 draft 为基准（弹窗展示的就是它），叠 overrides 后直接入库。
        # 不再二次调用 _build_ticket——LLM 随机性会让 v2 ≠ 弹窗展示的 v1，
        # 造成弹窗 / 提交后卡片 / 历史工单三处不一致。
        # overrides 应用到副本，不污染 memory 里的 draft（校验失败时还能重试）。
        ticket = dict(draft)
        # 收集超限强弹的草稿带 force_submit：collected_info 兜底校验放行
        # （超限场景字段注定不齐——不齐才超限；弹窗所见即所得，用户核对后提交）
        _fs = bool(ticket.pop("force_submit", False))
        if overrides:
            for k, v in overrides.items():
                if k in ("ticket_id", "missing_fields", "confirm_prompt", "stage"):
                    continue
                # deadline_at 允许空值（用户在弹窗里清除截止时间）；其余字段空值跳过。
                # 协商阶段字段（curr_step_id/curr_step_endtime）必填非空，正常走 v 真值分支；
                # curr_step_id 可能是 0 哨兵/数字，单独放行避免被真值判断漏掉。
                # usp_version/usp_version_pending 允许显式空值/false：弹窗里把
                # 「版本待定」改成具体版本、或改回待定，要能清掉另一个状态。
                if v or k in ("deadline_at", "curr_step_id", "curr_step_endtime",
                              "usp_version", "usp_version_pending"):
                    # attachments 特殊处理：合并而非覆盖。overrides 里的远程截图（dict 数组）
                    # 追加到 draft 里会话累积的诊断图附件（dict 数组），二者都要保留。
                    # 后续 upsert_task 的 _dedup_attachments 会按 (object_path, filename) 统一去重。
                    if k == "attachments" and isinstance(v, list):
                        _existing = ticket.get("attachments") or []
                        _existing_list = _existing if isinstance(_existing, list) else []
                        ticket["attachments"] = _existing_list + [a for a in v if a not in _existing_list]
                    else:
                        ticket[k] = v
        # 以服务端草稿记录的原始指名为准，不从派单结果或客户端自报字段反推。
        if draft.get("requested_assignee"):
            ticket["description"] = _mark_requested_assignee(
                str(ticket.get("description") or ""), draft["requested_assignee"])
        # 弹窗里可以改工单类型（bug/fix ↔ feature/requirement）：按最终类型清掉另一类型的字段，
        # 防草稿里残留的 bug 字段混进需求单（反之亦然）。
        # bug 和 fix 专属字段相同（steps_to_reproduce/expected_result/actual_result/severity/frequency/version），
        # feature 和 requirement 专属字段相同（scenario/expected_effect/source），
        # 同组互转时不触发清理——只在 bug 类 ↔ 需求类 互转时才清。
        _final_type = str(ticket.get("type") or "").strip()
        if _final_type in ("feature", "requirement"):
            for _k in ("steps_to_reproduce", "expected_result", "actual_result",
                       "severity", "frequency", "version", "fault_code",
                       "location", "robot_type"):
                ticket.pop(_k, None)
        elif _final_type in ("bug", "fix"):
            for _k in ("scenario", "expected_effect", "source",
                       "support_type", "preferred_response"):
                ticket.pop(_k, None)
        # 版本状态互斥：待定 → 清具体版本；选了具体版本 → 清 pending。
        if "usp_version_pending" in (overrides or {}) or "usp_version" in (overrides or {}):
            if ticket.get("usp_version_pending"):
                ticket["usp_version"] = None
                if _final_type in ("bug", "fix"):
                    ticket["version"] = "待定"
            elif ticket.get("usp_version"):
                ticket["usp_version_pending"] = False
        # 项目一致性护栏（预填引入）：project 名被 overrides 改成与草稿不同的值、
        # 而 overrides 未携带非空 project_id 时（双工单兜底名 project_id=''、
        # 直调 API 只传名），清掉草稿预填残留的旧 code——否则任务会以
        # 「名字是新项目、code 是预填旧项目」的错位绑定入库。
        # 下方 _resolve_project 命中时会重写两者；不命中则维持空（旧版行为）。
        _ov_project = str((overrides or {}).get("project") or "").strip()
        _ov_pid = str((overrides or {}).get("project_id") or "").strip()
        if _ov_project and not _ov_pid and _ov_project != str(draft.get("project") or "").strip():
            ticket["project_id"] = ""
        agent_state = _load_agent_state(memory.metadata) or AgentState(session_id=session_id)
        if not save_draft:
            check = _check_required_fields(ticket)
            if not check["ok"]:
                return {"code": 1, "message": check["prompt"], "missing_fields": check["missing"]}

            # 服务端兜底：字段清单已锁定（prepare/工具循环判齐后才弹的窗）时，用同一份
            # 清单复核 collected_info。⚠️ 不回填（backfill）：同 prepare_ticket 的理由
            # ——backfill 幻觉填字段会让「用户没答过的字段」被判定为已收集，只认主
            # LLM 真实收集的值。
            # 0902 生产实锤修复：清单为 None（状态丢失/直调 API）时**不再重新 decide**
            # ——重新 decide 会发明一套新字段 key（同输入不同轮也会漂移），collected_info
            # 里旧 key 的值永远对不上 →「弹窗让提交、提交被拦」死循环（同一张草稿三次
            # decide 出三套字段名，用户被拦两次后问「怎么无法提交」）。弹窗所见即所得：
            # 草稿存在即当时判齐过，放行（与 force_submit 豁免同理）。
            if not _fs and agent_state.required_fields is not None:
                ready, missing = _assess_ticket_readiness(agent_state)
                if not ready:
                    logger.info(f"[confirm] 信息不足拦截: session={session_id}, missing={missing}")
                    # 与 prepare_ticket 拦截同构：生成 LLM 追问写进 memory + 返回同一条
                    # message（此前固定文案与 memory 版并存，附件拼接成段重复的源头）
                    chat_msg = await self._generate_missing_ask(missing, agent_state, memory,
                                                                via_button=True)
                    memory.turns.append({"role": "assistant", "content": chat_msg})
                    agent_state.ticket_collecting = missing
                    _save_agent_state(memory, agent_state)
                    await self._memory_manager.save_memory(memory)
                    return {"code": 1, "stage": "not_ready", "missing_info": missing,
                            "message": chat_msg}

        # 弹窗里选的项目 → 归一为项目库全名 + code（弹窗 ProjectSelect 已传全名，
        # 这里是防旧前端/直调 API 传简称的兜底）
        _final_project = ticket.get("project", "")
        if _final_project:
            match = await self._resolve_project(_final_project)
            if match:
                ticket["project"] = match.name
                ticket["project_id"] = match.code

        baseline = _is_usp_baseline_ticket(ticket)
        if _is_usp_requirement_or_bug_ticket(ticket):
            if not authenticated or not await _has_usp_ticket_access(created_by):
                logger.warning(
                    f"[confirm] 拒收非 USP 版本参与人员的 USP 需求/Bug 工单: "
                    f"session={session_id}, user={created_by}, "
                    f"type={ticket.get('type')}"
                )
                return {"code": 1, "message": _USP_TEAM_REQUIRED}
        else:
            _ticket_is_usp = (
                str(ticket.get("project") or "").strip() == _USP_PRODUCT_NAME
                or str(ticket.get("project_id") or "").strip() == "000"
            )
            _usp_ver_obj = ticket.get("usp_version")
            _has_concrete_usp_version = (
                isinstance(_usp_ver_obj, dict)
                and bool(str(_usp_ver_obj.get("semver") or "").strip())
            )
            if ((baseline or (_ticket_is_usp and _has_concrete_usp_version))
                    and (not authenticated or not await _has_usp_product_access(created_by))):
                logger.warning(
                    f"[confirm] 拒收无产品访问权限的 USP 工单: "
                    f"session={session_id}, user={created_by}, "
                    f"type={ticket.get('type')}"
                )
                return {
                    "code": 1,
                    "message": _USP_BASELINE_REQUIRED if baseline else _USP_VERSION_REQUIRED,
                }

        from ai.core.task_adapter import upsert_task
        ticket["ticket_seq"] = agent_state.ticket_seq + 1

        # 对话记录截图附加（入库前：失败静默降级，不阻塞提单）
        await self._attach_chat_snapshot(ticket, memory)

        if save_draft:
            # 保存草稿：落一条真实 tasks 行（status=DRAFT），不派单、不发通知、
            # 不建代提关系；会话草稿消费掉并递增 seq，避免下次提单覆盖这一行。
            record = upsert_task(ticket, created_by=created_by, draft=True)
            agent_state.ticket_seq += 1
            _reset_state_after_submit(agent_state, memory, ticket, record.id, draft=True)
            memory.metadata.pop("ticket_draft", None)
            await self._memory_manager.save_memory(memory)
            logger.info(f"[confirm] 草稿已保存: session={session_id}, db_id={record.id}")
            return {"code": 0, "data": {
                "ticket": ticket, "db_id": record.id, "saved_as_draft": True,
                "notice": "草稿已保存，可在「待我处理」中继续填写并提交。",
            }}

        record = upsert_task(ticket, created_by=created_by)

        # 代他人提单（代理提单）：AI 转工单链路的代提关系落地。
        # 此前 overrides.on_behalf_of 在 upsert_task 里被静默丢弃（该路径不经过
        # tasks 服务 create_ticket），导致「弹窗勾了代提 → 列表/详情无标记、
        # 被代理人收不到提醒」。此处补上，且失败**不静默**：回传前端明确提示。
        proxy_relation = None
        proxy_relation_error = ""
        _on_behalf = str(ticket.get("on_behalf_of") or "").strip()
        if _on_behalf:
            try:
                from ai.core.task_adapter import bind_proxy_relation
                proxy_relation = bind_proxy_relation(record.id, _on_behalf, created_by)
                if proxy_relation:
                    logger.info(
                        f"[confirm] 代提关系已建立: db_id={record.id} "
                        f"agent={proxy_relation.get('agent_id')} "
                        f"principal={proxy_relation.get('principal_id')} "
                        f"created={proxy_relation.get('created')}"
                    )
                    try:
                        from app.utils.notification_utils import NotificationUtils
                        await NotificationUtils.send_proxy_relation_notification(
                            ticket_id=record.id,
                            title=ticket.get("title", "") or "",
                            project_name=ticket.get("project", "") or "",
                            agent_name=proxy_relation.get("agent_name") or created_by,
                            principal_name=proxy_relation.get("principal_name") or "",
                            action="created",
                            user_names=[proxy_relation.get("principal_id")],
                        )
                    except Exception as _ne:
                        # 通知失败不回滚关系（关系已在库，被代理人可从「待我跟进」看到）
                        logger.warning(f"[confirm] 代提通知发送失败 db_id={record.id}: {_ne}")
            except Exception as _pe:
                proxy_relation_error = str(_pe)
                logger.error(
                    f"[confirm] 代提关系建立失败 db_id={record.id} "
                    f"on_behalf_of={_on_behalf}: {_pe}",
                    exc_info=True,
                )

        agent_state.ticket_seq += 1
        _reset_state_after_submit(agent_state, memory, ticket, record.id)
        # 对话记录附件回改文件名（生成时拿不到工单 id）；mock 全栈测试无
        # 该函数/DB，import/执行失败都不阻塞提单
        try:
            from ai.core.task_adapter import rename_chat_record_attachments
            rename_chat_record_attachments(record.id)
        except Exception:
            logger.debug(f"[chat_markdown] 对话记录附件改名跳过: db_id={record.id}")
        memory.metadata.pop("ticket_draft", None)
        await self._memory_manager.save_memory(memory)

        try:
            await self._memory_manager.add_pending_ticket(session_id)
        except Exception:
            pass
        try:
            await self._memory_manager.publish_new_ticket(record.id)
        except Exception:
            pass

        logger.info(f"[confirm] 工单已提交: session={session_id}, db_id={record.id}")
        return {"code": 0, "data": {"ticket": ticket, "db_id": record.id,
                                     "notice": "工单已生成并保存，等待自动派单。",
                                     # 代他人提单：关系结果随响应回传（失败时前端提示用户，
                                     # 避免"勾了代提但没生效"再次静默）
                                     "proxy_relation": proxy_relation,
                                     "proxy_relation_error": proxy_relation_error}}

    async def collect_title(self, session_id: str) -> str:
        """等待该会话的后台标题任务落地并返回标题（SSE 生产者流结束后调用，
        用于向前端补发 event: title）。无任务/失败返回空串。"""
        _task = getattr(self, "_pending_title_tasks", {}).pop(session_id, None)
        if _task is None:
            return ""
        try:
            return await _task
        except Exception:
            return ""

    async def get_draft(self, session_id: str) -> dict:
        """获取待确认草稿（前端轮询兜底）。"""
        await self._ensure_clients()
        memory = await self._memory_manager.get_memory(session_id)
        draft = memory.metadata.get("ticket_draft")
        return {"code": 0, "data": {"draft": draft}} if draft else {"code": 0, "data": {"draft": None}}

    async def clear_draft(self, session_id: str) -> dict:
        """取消确认：关闭弹窗，**不代表放弃工单**。

        弹窗取消只是「这次不确认」——草稿与收集状态全部保留，用户可能还要在
        对话里补充信息（补充后重新出弹窗），或再点按钮重新确认。这里不写任何
        last_submitted_ticket 标记、不清草稿、不清 problem_summary。

        真正放弃 = 用户在对话里显式说「不转工单了/放弃/清除草稿」→ LLM 判取消
        （工具循环取消分支 / 旧状态机 ticket_cancel）→ 才清状态 + 写 cancelled 标记。"""
        await self._ensure_clients()
        # 快速提单（ORS-1332）中途取消（版本面板关闭）：没有草稿时清掉快速流程
        # 状态，防止残留的 quick_project/project_candidates 在后续轮误接项目回答。
        # 有草稿时不动——弹窗取消只是关窗，草稿与后续补充链路保持不变。
        memory = await self._memory_manager.get_memory(session_id)
        if not memory.metadata.get("ticket_draft"):
            state = _load_agent_state(memory.metadata)
            if state and self._clear_quick_flow_state(state):
                _save_agent_state(memory, state)
                await self._memory_manager.save_memory(memory)
                logger.info(f"[quick_ticket] 取消快速提单，状态已清理: session={session_id}")
        return {"code": 0, "message": "已取消待确认工单"}

    async def _push_to_dispatch(self, ticket: dict) -> bool:
        dispatch_url = getattr(self.config, 'dispatch_api_url', '')
        if not dispatch_url:
            return False
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            try:
                resp = await client.post(dispatch_url, json=ticket)
                if resp.status_code == 200:
                    await self._memory_manager.remove_pending_ticket(ticket["session_id"])
                    return True
                return False
            except Exception:
                return False

    # ================================================================
    # 工具方法
    # ================================================================

    def _format_conversation(self, memory, max_turns: int = 8, from_turn: int = 0,
                             sanitize_images: bool = False, boundary_prefix: str = "") -> str:
        """只取最近 N 条，避免长对话撑大 prompt。

        from_turn：从该 turn 索引开始（默认 0=全部）。诊断 prompt 传 context_start，
        让 LLM 只看提单后的新对话，防止它从旧对话重新提炼已提交的问题、绕过闭环保护。

        每条 turn 内容超过 _CONV_TURN_MAX_CHARS 时截断：图片描述等长文本
        （VLM 输出 ~3000 字）原样塞入会把 prompt 撑到 2 万+ 字符，
        思考型 LLM 首 token 延迟从 ~2s 飙到 13s+（图片+文字场景明显卡顿）。

        sanitize_images=True（提单链路：收集模式 / 生成工单 / 回填字段）：
        图片描述是 VLM 读截图的 UI 文本（工单类型/状态/处理人等），不是用户陈述，
        替换为占位符——LLM 字段提取/工单生成物理上看不到 UI 文本，
        杜绝把「缺陷」之类当项目名。工单本身带原图附件，不依赖描述。
        """
        turns = memory.turns[from_turn:]
        turns = turns[-max_turns:] if len(turns) > max_turns else turns
        # 新旧对话分界：锚点轮（上一张工单提交时的最后一轮）之后插分隔线。
        # 锚点不在当前切片（被 from_turn/max_turns 截掉）时不插——此时全是
        # 新对话，无需分界。
        _boundary_idx = -1
        if boundary_prefix:
            for _i in range(len(turns) - 1, -1, -1):
                if str(turns[_i].get("content") or "").strip().startswith(boundary_prefix):
                    _boundary_idx = _i
                    break
        _BOUNDARY_LINE = "───── 以上对话已随上一张工单提交归档；以下是新对话 ─────"
        image_turns = [
            (i, t) for i, t in enumerate(turns)
            if "图片主要内容为" in t.get("content", "")
            or "上传了" in t.get("content", "") and ("文件" in t.get("content", "") or "图片" in t.get("content", ""))
        ]
        if image_turns:
            for idx, t in image_turns:
                logger.info(
                    f"[conv] 对话含图片描述: turn_idx={idx} (共{len(turns)}轮), "
                    f"role={t['role']}, content前150字={t['content'][:150]}"
                )
        if sanitize_images:
            _IMG_MARKER = "图片主要内容为"
            _sanitized = []
            _prev_is_image_user = False
            for t in turns:
                content = t.get("content") or ""
                _role = (t.get("role") or "user").lower()
                if _role == "user" and _IMG_MARKER in content:
                    _prev_is_image_user = True
                    _head = content.split(_IMG_MARKER, 1)[0].rstrip("：: \n")
                    _sanitized.append(f"用户：{_head}。[图片已附截图，仅展示用，不作为字段提取来源]")
                else:
                    # 图片上传后紧跟的 assistant 回执 = VLM 描述原文，同样屏蔽
                    if _role == "assistant" and _prev_is_image_user:
                        _prev_is_image_user = False
                        _sanitized.append("助手：[已确认收到图片]")
                    else:
                        _prev_is_image_user = False
                        _sanitized.append(f"{'用户' if _role == 'user' else '助手'}：{_truncate_turn(content)}")
            if _boundary_idx >= 0:
                _sanitized.insert(_boundary_idx + 1, _BOUNDARY_LINE)
            return "\n".join(_sanitized)
        _lines = [
            f"{'用户' if t['role'] == 'user' else '助手'}：{_truncate_turn(t['content'])}"
            for t in turns
        ]
        if _boundary_idx >= 0:
            _lines.insert(_boundary_idx + 1, _BOUNDARY_LINE)
        return "\n".join(_lines)

    def _parse_agent_output(self, raw: str) -> dict:
        """
        解析 Agent 输出，支持五种格式：
        A) ```json {...} ``` === 回复文本     ← 标准格式
        B) ```json {...} ``` 回复文本         ← 缺 ===
        C) {...} 回复文本                     ← 裸 JSON（无 ``` 包裹）
        D) {...}                              ← 只有 JSON
        E) ```json {...（未闭合围栏，到结尾）  ← 1013 新增：max_tokens 截断/模型
                                                偷懒不写闭合 ```（原 A~D 全不
                                                匹配 → 整轮丢弃 + 原文泄漏，
                                                sess_mv63uw3a 生产实锤）

        解析健壮性（1013）：loads 失败先修复（中文引号/尾逗号），仍失败按宽松
        正则抢救顶层关键字段；message 卫生——协议原文（```json 块）绝不泄漏给
        用户，剥离后无正文给兜底话术。
        """
        text = raw.strip()
        data = {}          # 解析失败的兜底空对象（E 等场景必需）
        thinking = ""
        action = "ask"
        intent = ""
        state_update = {}
        ticket_intent = False
        ticket_cancel = False
        reset_ticket = False
        project_none = False
        project_choice = ""
        referenced_ticket = ""
        vehicle_choices = None
        message = text
        json_end = 0  # JSON 区域结束位置

        # ---- A/B）闭合围栏：```json ... ``` ----
        m_fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
        # ---- C/D）裸 JSON：括号深度计数定位最外层 }，避免非贪婪正则被嵌套 {} 截断 ----
        _bare_end = -1
        if not m_fenced and text and text[0] == "{":
            depth = 0
            in_string = False
            escape = False
            for i, ch in enumerate(text):
                if escape:
                    escape = False
                    continue
                if ch == "\\" and in_string:
                    escape = True
                    continue
                if ch == '"':
                    in_string = not in_string
                    continue
                if in_string:
                    continue
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        _bare_end = i + 1
                        break

        # ---- E）未闭合围栏（1013 实锤 sess_mv63uw3a）----
        _e_match = False
        _e_json_str, _e_json_end = None, 0
        if m_fenced is None:
            _of = re.match(r"```(?:json)?\s*", text)
            if _of:
                _cand = text[_of.end():]
                _cand_st = _cand.lstrip()
                if _cand_st.startswith("{"):
                    _lead = len(_cand) - len(_cand_st)
                    depth = 0
                    in_string = False
                    esc = False
                    _end_e = -1
                    for i, ch in enumerate(_cand_st):
                        if esc:
                            esc = False
                            continue
                        if ch == "\\" and in_string:
                            esc = True
                            continue
                        if ch == '"':
                            in_string = not in_string
                            continue
                        if in_string:
                            continue
                        if ch == "{":
                            depth += 1
                        elif ch == "}":
                            depth -= 1
                            if depth == 0:
                                _end_e = i + 1
                                break
                    if _end_e > 0:
                        _e_match = True
                        _e_json_str = _cand_st[:_end_e].strip()
                        _e_json_end = _of.end() + _lead + _end_e
                        logger.info(f"[parse] 未闭合围栏抢救: 提取 json "
                                    f"{len(_e_json_str)} chars")

        json_str = None
        if m_fenced:
            json_str = m_fenced.group(1).strip()
            json_end = m_fenced.end()
        elif _bare_end > 0:
            json_str = text[:_bare_end].strip()
            json_end = _bare_end
        elif _e_match:
            json_str = _e_json_str
            json_end = _e_json_end

        if json_str:
            try:
                data = _extract_json_object(raw)
                thinking = data.get("thinking", "")
                action = data.get("action", "ask").strip().lower()
                if action not in ("answer", "ask", "submit"):
                    action = "ask"
                intent = data.get("intent", "").strip().lower()
                state_update = data.get("state_update", {})
                # LLM 提单意图信号（服务端不用关键词，只信这两个布尔值）
                ticket_intent = data.get("ticket_intent", False)
                ticket_cancel = data.get("ticket_cancel", False)
                # 项目题「候选里没有我的项目」：LLM 输出 project_none=true，
                # 闸门据此清候选/转弹窗全量搜索（此前解析层漏了这个键，
                # 出口①成了死代码，用户否认候选后仍被反复带着候选上下文）。
                project_none = data.get("project_none", False)
                # 话题切换重置：对话里有旧草稿，但用户本轮要为另一个问题提单
                reset_ticket = data.get("reset_ticket", False)
                # 项目预填照抄值（老快路径 JSON 协议平级字段；工具循环走 tool_calls 参数）
                project_choice = data.get("project_choice", "") or ""
                if not isinstance(project_choice, str):
                    project_choice = ""
                # 用户指代历史工单（「#N 工单里有」→ 收集模式 LLM 输出，服务端查库）
                referenced_ticket = data.get("referenced_ticket", "") or ""
                if not isinstance(referenced_ticket, str):
                    referenced_ticket = ""
                # 车型追问选项（0930）：JSON 顶层 vehicle_choices，校验在调用侧
                vehicle_choices = data.get("vehicle_choices")
                if not isinstance(vehicle_choices, list):
                    vehicle_choices = None
                if not isinstance(ticket_intent, bool):
                    ticket_intent = str(ticket_intent).lower() in ("true", "1")
                if not isinstance(ticket_cancel, bool):
                    ticket_cancel = str(ticket_cancel).lower() in ("true", "1")
                if not isinstance(project_none, bool):
                    project_none = str(project_none).lower() in ("true", "1")
            except (json.JSONDecodeError, Exception):
                # F）常见坏 JSON 修复：中文引号 → 直引号；对象尾逗号
                _fixed = (json_str.replace("\u201c", '"').replace("\u201d", '"')
                          .replace("\u2018", "'").replace("\u2019", "'")
                          .replace(",}", "}").replace(",]", "]"))
                try:
                    data = json.loads(_fixed)
                    logger.info("[parse] 坏 JSON 修复成功（引号/尾逗号）")
                except Exception:
                    data = {}
                # G）仍失败 → 宽松正则抢救顶层关键字段（截断场景：字段靠前的
                # action/problem_summary/collected_info 通常已完整输出）
                if not isinstance(data, dict):
                    data = {}
                    for _k in ("action", "intent", "ticket_type", "problem_summary"):
                        _m = re.search(rf'"{_k}"\s*:\s*"([^"]*)"', json_str)
                        if _m and _m.group(1):
                            data[_k] = _m.group(1)
                    _m = re.search(r'"collected_info"\s*:\s*\{([^{}]*)\}', json_str)
                    if _m:
                        _ci = {}
                        for _km, _kv in re.findall(
                                r'"([^"]+)"\s*:\s*"([^"]*)"', _m.group(1)):
                            _ci[_km] = _kv
                        if _ci:
                            data["collected_info"] = _ci
                    logger.info(f"[parse] 截断/坏 JSON 字段抢救: {sorted(data.keys())}")
                logger.info(f"[parse] json.loads failed on extracted JSON: "
                            f"json_str={json_str[:120]!r}")

        # ---- message 组装（1013 卫生版）----
        # 解析成功：message = JSON 之后的正文（submit 允许空，系统随后弹窗）。
        # 解析失败：剥掉 ```json 块后仍无正文 → 固定兜底话术——协议原文
        # （```json 块）绝不泄漏给用户。
        after_json = text[json_end:] if json_end else text
        if json_str and data:
            message = after_json.strip()
            if not message and action == "ask":
                message = "这条我这边解析遇到了点问题，麻烦您换个说法再说一次～"
                action = "answer"
        else:
            _stripped = re.sub(r"```(?:json)?[\s\S]*?(?:```|$)", "", text).strip()
            message = _stripped if _stripped else (
                "这条我这边解析遇到了点问题，麻烦您换个说法再说一次～")

        message = message.lstrip("\n\r ")

        # 兜底清理：LLM 偶尔在 JSON 后多吐碎片（如 ,"key":"val"}、}} 等）
        message = re.sub(
            r'^[，,}\]\s]+(?:"[^"]*"\s*:\s*[^,\s]+\s*\}*)?[,，\s]*', '', message).strip()

        # 例外：action=submit 时允许空 message——prompt 要求 submit 不写正文，
        # 系统随后展示「正在生成工单」动画 + 弹窗话术，这里不能再塞兜底文案。
        if (not message or not message.strip()) and action != "submit":
            logger.warning(f"[parse] 解析后 message 为空! raw前100字={text[:100]}")
            message = "已收到，已为你记录。"

        return {
            "thinking": thinking,
            "action": action,
            "intent": intent,
            "message": message,
            "state_update": state_update,
            "ticket_intent": ticket_intent,
            "ticket_cancel": ticket_cancel,
            "reset_ticket": reset_ticket,
            "project_none": project_none,
            "project_choice": project_choice,
            "referenced_ticket": referenced_ticket,
            "vehicle_choices": vehicle_choices,
        }
    def _validate_vehicle_choices(self, parsed: dict) -> Optional[List[str]]:
        """车型追问选项机械校验（0930）：超标截断，救不到下限才整批丢弃。

        清洗链：丢非字符串/空串/超 30 字/重复 → 不足 2 条整批丢弃 → 超 3 条截前 3。
        截断而不整批丢弃：车辆块明令"不要在正文里罗列选项或编号"，丢弃时用户
        既没按钮也没清单，等于彻底卡死；截断至少给出 3 条 + 输入框「其他」兜底，
        正好落回分叉树「1/2/3/其他」的设计。截断取模型给的顺序（prompt 已要求
        取最常见的 3 个），服务端不做语义判断，全是机械操作。
        submit（话术已被服务端接管）由调用侧先行丢弃。
        """
        vc = parsed.get("vehicle_choices")
        if not isinstance(vc, list) or not vc:
            return None
        clean = []
        for x in vc:
            if not isinstance(x, str):
                continue
            s = x.strip()
            if not s or len(s) > 30 or s in clean:
                continue
            clean.append(s)
        if len(clean) < 2:
            # 一条选项不成题，无可展示——此时只能整批丢弃（正文里本就没有列表）
            logger.info(f"[vehicle_mode] 车辆选项清洗后不足 2 条，整批丢弃: {vc}")
            return None
        if len(clean) > 3:
            # 截断只少分支，丢弃是零可选——取模型排过序的前 3，其余走输入框
            logger.info(f"[vehicle_mode] 车辆选项超上限({len(clean)}条)，截前 3: {clean}")
            clean = clean[:3]
        return clean

    # ================================================================
    # run_stream（纯 Agent）
    # ================================================================
    async def run_stream(self, request: DiagnosisRequest):
        t_req = time.perf_counter()
        await self._ensure_clients()
        try:
            memory = await asyncio.wait_for(
                self._memory_manager.get_memory(request.session_id), timeout=3.0,
            )
        except (asyncio.TimeoutError, Exception) as e:
            logger.warning(f"[stream] get_memory 超时/失败，使用空记忆: {e}")
            from ai.core.memory import SessionMemory
            memory = SessionMemory(session_id=request.session_id)
        agent_state = _load_agent_state(memory.metadata)
        logger.debug(f"[overhead] init+redis={(time.perf_counter() - t_req)*1000:.0f}ms")

        # 闸门解除武装（0901 判据重构）：上一单提交/取消后用户又发消息了——
        # 无论内容是什么（诊断/闲聊/新问题），都视为开启新对话，_can_submit
        # 放行后续提单。本轮若真又提交了单，收尾会重新置回 False（防同轮重复）。
        if agent_state is not None and agent_state.last_submitted_ticket \
                and not agent_state.user_spoke_after_submit:
            agent_state.user_spoke_after_submit = True
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)

        if agent_state is None:
            agent_state = AgentState(
                session_id=request.session_id,
                phase="idle",
                original_query=request.query,
                problem_summary=request.query,
            )
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)
        elif agent_state.phase in ("idle", "escalated") and not agent_state.problem_summary:
            # 全新话题——只记 original_query 供检索，problem_summary 留给 LLM 提炼
            agent_state.phase = "idle"
            agent_state.original_query = request.query
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)
        elif agent_state.phase == "resolved" and not agent_state.problem_summary:
            # 提单后/答完后新一轮：phase 转 diagnosing，summary 保持空。
            # 不把 query 当 problem（防裸「转工单」伪造新问题）；闸门放行
            # 已由 user_spoke_after_submit 负责，summary 仅供提单草稿，
            # 为空时由诊断 oneshot 分支回填。
            agent_state.phase = "diagnosing"
            agent_state.original_query = request.query
            _save_agent_state(memory, agent_state)
            await self._memory_manager.save_memory(memory)

        # 用户画像解析（0904）：同 run()——created_by 有值且 state 无画像时查
        # users 表，成功后持久化，本会话后续轮直接复用。
        if request.created_by and not (getattr(agent_state, "user_profile", None) or {}):
            _prof = await _resolve_user_profile(request.created_by)
            if _prof:
                agent_state.user_profile = _prof
                _save_agent_state(memory, agent_state)
                await self._memory_manager.save_memory(memory)

        _noun_guard_task = self._start_noun_guard_task(request.session_id, request.query)
        async for event in self._guard_stream_events(
                self._agent_think_stream(request, agent_state, memory),
                _noun_guard_task, request.session_id, query=request.query):
            yield event

    async def _agent_think_stream(self, request: DiagnosisRequest, state: AgentState, memory):
        """Agent 推理流式版 —— 只流 === 之后的回复文本"""
        t_stream: dict = {}  # 流式路径 timing (ms)
        t0 = time.perf_counter()
        turn_count = len(memory.turns)
        has_image = any("图片主要内容为" in t.get("content", "") for t in memory.turns[-6:])
        logger.info(f"[stream] 开始流式推理: session={request.session_id}, query={request.query[:50]}, "
                    f"round={state.diagnosis_rounds}, turns={turn_count}, "
                    f"has_recent_image={has_image}, phase={state.phase}")
        # 回合起点快照：_finalize_diagnosis 用它区分「本回合自己改的字段」和
        # 「回合期间外部（prepare/confirm/quick）写入的字段」，避免拿回合前
        # 快照反向覆盖本回合的更新（reset_ticket 跨单残留/收集轮重复追问根因）。
        state._finalize_base = {
            "required_fields": dict(state.required_fields) if state.required_fields is not None else None,
            "ticket_collecting": list(state.ticket_collecting or []),
            "collect_rounds": int(state.collect_rounds or 0),
        }
        memory = await self._memory_manager.add_turn(request.session_id, "user", request.query)
        # 工具面板显式引用历史工单（先于任何分支注入，@#N 预查会复用同号上下文）
        try:
            await self._apply_reference_ticket(request, state, memory)
        except Exception as e:
            logger.warning(f"[ticket_ref] 显式引用处理失败(忽略): {e}")

        # 查询型技能（augment_only）的执行结果先暂存，随后交给主回复 LLM；
        # 转换型技能仍直接短路返回产物。
        _pre_skill_reference = ""

        # ---- 前端 Skill 选择器：显式 skill_id 优先 ----
        # 查询型技能：执行后直接进主回复器（不走规划器）；转换型技能：短路返回产物。
        # 自然语言场景继续走规划器。
        if (getattr(request, "skill_id", "") or "").strip():
            from ai.agents.AiDiagnosisPlatform.skills import (
                SkillContext as _SelectorSkillContext,
                SkillError as _SelectorSkillError,
                SkillResult as _SelectorSkillResult,
                skill_registry as _selector_skill_registry,
            )
            _selector_skill_id = (request.skill_id or "").strip()
            _selector_skill = _selector_skill_registry.get(_selector_skill_id)
            _selector_ctx = _SelectorSkillContext(
                session_id=request.session_id,
                username=request.created_by or "",
                query=request.query,
                attachments=(memory.metadata.get("agent_state") or {}).get("attachments") or [],
                skill_id=_selector_skill_id,
                attachment_object_path=(getattr(request, "attachment_object_path", "") or "").strip(),
                invocation_source="selector",
            )
            if _selector_skill is None:
                _selector_result = _SelectorSkillResult(message="Skill 不存在或已下线")
            else:
                yield {"event": "status", "data": {
                    "stage": "tool_running", "tool": _selector_skill_id,
                    "label": getattr(_selector_skill, "status_label", "") or "调用工具中…"}}
                try:
                    _selector_result = await _selector_skill_registry.dispatch_explicit(_selector_ctx)
                except _SelectorSkillError as exc:
                    _selector_result = _SelectorSkillResult(message=str(exc))
                except Exception:
                    logger.exception("[skill] 显式执行失败: session=%s, skill=%s",
                                     request.session_id, _selector_skill_id)
                    _selector_result = _SelectorSkillResult(message="文件转换失败，请稍后重试。")

            logger.info(
                "[skill] dispatch: source=selector, skill=%s, artifacts=%d, session=%s",
                _selector_skill_id,
                len(_selector_result.artifacts),
                request.session_id,
            )
            if _selector_result.data.get("fallback"):
                # 显式选中 Skill 但本轮没匹配到内容（如用户只回「好的」）：
                # 不短路，继续走正常规划/回答链路，避免把模板句当 AI 回答。
                logger.info(
                    "[skill] selector 无匹配，回落正常对话: skill=%s, session=%s",
                    _selector_skill_id, request.session_id)
            elif _selector_skill is not None and getattr(
                    _selector_skill, "augment_only", False):
                # 查询型工具：结果直接交给主回复器组织，不走规划器。
                _skill_ref = (
                    "【工具查询结果】（精确查询结果，回答以此为准）\n"
                    + _selector_result.message)
                logger.info(
                    "[skill] selector augment -> main responder: skill=%s, session=%s",
                    _selector_skill_id, request.session_id)
                async for _ev in self._diagnosis_oneshot_branch(
                        request, state, memory, _skill_ref):
                    yield _ev
                return
            else:
                state.diagnosis_rounds += 1
                state.phase = "diagnosing"
                yield {"event": "token", "data": _selector_result.message}
                _selector_final = await self._finalize_diagnosis(
                    request.session_id, state,
                    thinking="", action="answer", message=_selector_result.message,
                    streaming=True,
                )
                if _selector_result.artifacts:
                    _selector_final["artifacts"] = [item.to_public() for item in _selector_result.artifacts]
                _selector_final.update(_selector_result.data)
                if _selector_final.get("title"):
                    yield {"event": "title", "data": {"title": _selector_final["title"]}}
                yield {"event": "result", "data": _selector_final}
                return

        # ---- 草稿存在 → 直接进工具循环，由 LLM 判断补充/取消/新问题 ----
        # 不写关键词表：用户这句话是「补充说明」还是「不想提单了」还是「新问题」，
        # 全部由 LLM 看完整上下文判断（工具循环的 system prompt 有对应规则）。
        # 服务端只做状态信号分流：有草稿且开关开启 → 工具循环分支。
        if (memory.metadata.get("ticket_draft")
                and os.getenv("AI_TICKET_TOOL_LOOP", "") == "1"):
            logger.info(f"[stream] 存在待确认草稿，直接走工具循环由 LLM 判断: session={request.session_id}")
            async for ev in self._ticket_tool_loop_branch(request, state, memory):
                yield ev
            return

        # 开关关闭时的兜底：草稿存在也回到统一的“本轮提取 + 固定清单校验”流程。
        if memory.metadata.get("ticket_draft") and state.required_fields is not None:
            logger.info(f"[stream] 待确认草稿存在，沿用固定清单收集流程: session={request.session_id}")
            if not state.ticket_collecting:
                # 只重新挂起「实际仍缺」的字段——不能无条件把 required_fields 的
                # 全部标签搬回来，否则已经在 collected_info 里满足的字段（草稿生成
                # 时就已确认过）会被当成"还没答"，导致 LLM 拿着错误的缺失清单
                # 反过来问用户已经回答过的问题（实测：发生时间已收集，草稿已生成，
                # 补充处理人时却被追问"还缺发生时间"）。
                _, _still_missing = _assess_ticket_readiness(state)
                state.ticket_collecting = _still_missing

        # 转工单意图由 LLM 判断（action=submit），不再用关键词预判。
        # 闭环保护（_can_submit 基于 last_submitted_ticket + 新问题）在 Step 2 执行——
        # 必须在 LLM 提炼 problem_summary 之后，这样同一轮里描述的新问题能被识别。
        state.diagnosis_rounds += 1
        state.phase = "diagnosing"

        # ---- 车型开场类目短接（0930）：用户点开场题气泡发出的消息就是类目原文。
        # 故障码类目不需要诊断推理（产品定稿：引导输码查表），直接回固定话术——
        # 零检索零 LLM。否则走完整诊断被检索内容带偏（0930 实锤：串成通用故障码
        # 知识长篇作答）。非故障码类目不短接，走正常链路（知识库入库后自然对味）。
        _vm_open = ((getattr(memory, "metadata", None) or {}).get("vehicle_mode") or {}).get("opening_choices") or []
        if _vm_open and request.query.strip() in _vm_open and "故障码" in request.query:
            logger.info(f"[vehicle_mode] 开场类目短接(故障码引导输码): session={request.session_id}")
            _cat_msg = ("故障码比较多，就不列选项啦。\n\n"
                        "请直接把界面显示的故障码输入给我（一个或多个都行），"
                        "我帮您查处理方法。")
            yield {"event": "token", "data": _cat_msg}
            _cat_result = await self._finalize_diagnosis(
                request.session_id, state,
                thinking="", action="answer", message=_cat_msg,
                streaming=True)
            if _cat_result.get("title"):
                yield {"event": "title", "data": {"title": _cat_result["title"]}}
            yield {"event": "result", "data": _cat_result}
            return

        # ---- 闲聊收尾短接：纯问候/致谢/结束语 → 跳过 LLM，直接回复 ----
        _bye_str = re.sub(r"[，。.!！\s]", "", request.query.strip())
        if _bye_str and re.fullmatch(
            r"(好的|ok|okay|感谢|谢谢|多谢|嗯|知道了|明白了|收到|哦|行|好|拜拜|再见|byebye|bye|thanks?|thank\s*you|没事了|没问题了|没有了)+",
            _bye_str, re.IGNORECASE
        ):
            logger.info(f"[stream] 闲聊收尾短接: query={request.query[:30]}")
            short_msg = "不客气，有问题随时找我。" if "谢" in request.query else "好的，有问题随时找我。"
            yield {"event": "token", "data": short_msg}
            result = await self._finalize_diagnosis(
                request.session_id, state,
                thinking="", action="answer", message=short_msg,
                streaming=True)
            if result.get("title"):
                yield {"event": "title", "data": {"title": result["title"]}}
            yield {"event": "result", "data": result}
            return

        # ---- 车型分叉树直出（1014 ORS-980）：点引导按钮 = 树节点文案确定性回放 ----
        # 类目/场景/现象选项在树里都有结构化下一层（选项表是人工写的），机械
        # 匹配命中即秒回下一层按钮或该行方案，零检索零 LLM（点选项不产生新
        # 信息，让 LLM 转几秒只是把表重新排版）。树直出的 choices 不过
        # _validate_vehicle_choices——那是 LLM 幻觉选项的清洗闸门（≤3 条/30字），
        # 树选项是结构化内容源，全量直出。自由输入不命中树路径自然落到下方
        # 正常链路上 AI；树导览每步都在 turns 里（add_turn + _finalize），
        # AI 接手时上下文完整。
        _vm_meta_td = (getattr(memory, "metadata", None) or {}).get("vehicle_mode") or {}
        if _vm_meta_td.get("model"):
            from ai.api.vehicle_mode import tree_direct_reply
            _td = tree_direct_reply(
                request.query, _vm_meta_td, model=_vm_meta_td.get("model"),
                # ORS-1082：分叉树按解析出的主目录找（model 是录入车型
                # XQE122，车系目录是 XQE）——不传则按 XQE122 找树 → 直出失效
                subpath=_vm_meta_td.get("model_primary") or "")
            if _td:
                logger.info(f"[vehicle_mode] 分叉树直出({_td['kind']}): "
                            f"session={request.session_id}, q={request.query[:30]}")
                # 直出轮不带手册（ORS-1082）：内容源就是分叉树本身，引导设施不外显
                self._vehicle_manuals.pop(request.session_id, None)
                yield {"event": "token", "data": _td["message"]}
                _td_result = await self._finalize_diagnosis(
                    request.session_id, state,
                    thinking="", action=_td["action"], message=_td["message"],
                    streaming=True, vehicle_choices=_td.get("choices"))
                _td_result["vehicle_choices"] = _td.get("choices")
                if _td_result.get("title"):
                    yield {"event": "title", "data": {"title": _td_result["title"]}}
                yield {"event": "result", "data": _td_result}
                return

        # 收集模式取消短接改用 LLM 判断：ticket_cancel 由 LLM 每轮输出（见 DIAGNOSIS_PROMPT
        # 输出规范），服务端只信任这个布尔值，不再用关键词正则（关键词既僵化又漏判）。
        # 取消处理放在 LLM 解析之后（parse 之后单独处理）。

        # ---- 闲聊/问候短接：纯问候/打招呼 → 跳过检索，避免 4s+ 的 reranker 检索 ----
        _greet_str = re.sub(r"[，。.!！\s]", "", request.query.strip())
        _is_greeting = bool(_greet_str) and re.fullmatch(
            r"(你好|您好|哈喽|嗨|hello|hi|hey|在吗|早上好|上午好|中午好|下午好|晚上好|hello|hi|嗨)+",
            _greet_str, re.IGNORECASE
        )

        # 指代消解已移除：正则+原文拼接产生的检索词是语义稀汤（实测 rxx 追问全部失灵）。
        # 省略式追问改由 _retrieve_inner 里的 _rewrite_query 带 context_turns 用 LLM 补全。

        # ---- 工具循环收集中：后续轮直接进工具循环，跳过意图分类/检索 ----
        # 用户在提单收集中的回答（如「XSP122」「上午九点四十」）是短句，
        # 意图分类会误判 diagnosis → 掉回旧状态机（日志实锤：15.5s 思考 + 旧收集模式）。
        if state.tool_loop_active and os.getenv("AI_TICKET_TOOL_LOOP", "") == "1":
            logger.info(f"[stream] 工具循环收集中，直接续接: session={request.session_id}")
            async for ev in self._ticket_tool_loop_branch(request, state, memory):
                yield ev
            return

        # ---- 诊断路径 ----
        # 不再一上来就发「检索资料中」：快速提单/普通提单并不检索知识库，
        # 先让气泡保持默认「思考中…」；等规划器判出意图后再发对应状态
        # （快速单=正在准备工单，诊断=检索资料中，提单=正在整理工单信息）。

        # decide 字段复核预跑（意图判定后启动，见下方 intent==ticket 分支）：
        # 在此预先声明变量，保证后续所有分支引用安全
        _prefetch_decide: Optional[asyncio.Task] = None
        _prefetch_snap = None

        # ---- @#N 工单引用预查（与讨论区 @#编号 同语法）：显式机器语法不走
        #      LLM 判断，直接查库挂 state，本轮 prompt 即注入 → 主 LLM 当轮
        #      就能基于工单内容回答（自然语言指代由主 LLM 协议兜底，下轮注入）----
        _at_hash = re.search(r"@#(\d{1,10})", request.query or "")
        if _at_hash:
            _ref_no = _at_hash.group(1)
            _already = _ticket_ref_context_has_ticket(state, _ref_no)
            if not _already:
                state.ticket_ref_context = await _lookup_ticket_ref(
                    _ref_no, request.created_by)
                logger.info(f"[stream] @#{_ref_no} 工单引用预查: "
                            f"{'已注入' if state.ticket_ref_context else '空(未找到/查询失败)'}")
            if str(state.reference_ticket_id or "") != _ref_no:
                # 本轮 @#N 指向了别的工单：不再把旧引用工单记为来源
                # （多引用中命中其中一张时保留其余引用与来源列表）
                if not any(str(e.get("id")) == _ref_no
                           for e in (state.reference_tickets or [])):
                    state.reference_tickets = []
                    state.reference_ticket_id = None
                    state.reference_ticket_title = ""

        # 待补充字段只在本轮确认提单意图后生成；普通诊断阶段不提前调用
        # _compute_ticket_fields，避免一次咨询产生隐藏的字段预测请求。
        t_ret = time.perf_counter()
        logger.info(f"[stream] 开始检索: session={request.session_id}")
        # 工单填写模式不需要知识库——用户只是在填表字段，不走诊断检索；
        # 跳过检索可大幅缩小 prompt，降低 thinking 长度，提升收集轮响应速度。
        _skip_retrieval = request.skip_retrieval or state.ticket_collecting
        if _skip_retrieval:
            reference_docs = "（跳过检索）"
            t_stream["intent"] = 0
            # 收集轮规划器被跳过 → 项目提及/歧义反问在此补（0829 印尼实锤）
            if state.ticket_collecting:
                try:
                    await self._collect_round_project_capture(request, state)
                except Exception as e:
                    logger.warning(f"[mention] 收集轮项目捕捉失败(忽略): {e}")
        elif _is_greeting:
            # 正则 0ms 快路径：白名单纯问候不触发意图调用（省 1 次 LLM 调用），直接跳过检索
            reference_docs = ""
            t_stream["intent"] = 0
        else:
            # 白名单之外的输入（辛苦/哈哈/客套等）→ 意图识别与检索并发：
            # 意图用独立的轻量无思考模型（默认 deepseek-v4-flash ~0.5s），
            # 不跟随主 LLM_BACKEND——主后端切重模型后意图不能一起变慢。
            # plan-execute 开关（AI_PLAN_EXECUTE=1）：合并规划器一次输出
            # 意图路由 + 工具组合，替代旧路径的两次 flash（意图分类 ∥ 乐观检索，
            # 检索词等规划出来再查，组合工具并行执行）。关闭 → else 分支即
            # 原路径（乐观检索并发意图分类），行为逐字不变。
            _plan_task = None
            if os.getenv("AI_PLAN_EXECUTE", "") == "1":
                if (state.project_candidates
                        and _parse_seq_reply(request.query) is not None):
                    # ORS-985：项目题序号答案窗口——纯序号语义唯一（按钮列表
                    # 位置），跳过规划直接预置 intent=ticket/无工具（985 实锤：
                    # 规划把「2」联想成查上一单的 AI 号 86636，查单上下文带偏
                    # 主 LLM 输出空 problem_summary 把真实需求清掉）。序号定序
                    # 与预填走既有管道（答编号轮服务端定序），省一次规划调用。
                    async def _seq_plan():
                        return ("ticket", [])
                    _plan_task = asyncio.create_task(_seq_plan())
                    _retrieval_task = None
                    _intent_task = None
                else:
                    _plan_task = asyncio.create_task(
                        self._plan_tools(request, state, memory))
                    _retrieval_task = None
                    _intent_task = None
            else:
                _intent_llm = await get_intent_client()
                _retrieval_task = asyncio.create_task(
                    self._retrieve_with_context(request.session_id, state,
                                                context_turns=memory.turns[-4:],
                                                query_override=request.query,
                                                current_query=request.query))
                _intent_task = asyncio.create_task(
                    self._classify_intent(
                        _intent_llm, request.query, "",
                        context_turns=memory.turns[-4:]))

            async def _get_reference_docs() -> str:
                """diagnosis 轮资料来源：plan-execute 开 = 执行规划工具（并行）；
                关 = 等乐观检索任务（原路径，超时降级空）。
                用户开了「联网搜索」→ 与知识库检索并行补一次外部搜索（1204），
                结果追加在知识库内容后面；联网失败/无结果不影响知识库回答。
                """
                async def _kb_docs() -> str:
                    if _plan_task is not None:
                        _pi, _ptools = await _plan_task
                        # 代码工具由上层 _run_code_plan_stream 带实时 status 事件执行，
                        # 这里只执行非代码资料工具，避免重复执行/双计预算。
                        _ptools = [
                            (n, a) for n, a in (_ptools or [])
                            if n not in _CODE_INTEL_PLANNER_NAMES
                        ]
                        return await self._execute_plan_tools(
                            request.session_id, state, _ptools, request.created_by,
                            query=request.query, context_turns=memory.turns[-4:])
                    try:
                        return await asyncio.wait_for(_retrieval_task, timeout=20.0)
                    except asyncio.TimeoutError:
                        logger.warning(f"[stream] 检索超时(20s)，降级无上下文: "
                                       f"session={request.session_id}")
                        return ""

                if not getattr(request, "web_search", False):
                    docs = await _kb_docs()
                else:
                    kb_docs, web_docs = await asyncio.gather(
                        _kb_docs(),
                        self._web_search_reference(
                            _pick_web_search_query(request.query, _plan),
                            request.session_id),
                    )
                    docs = f"{kb_docs}\n\n{web_docs}" if web_docs else kb_docs
                # 查询型工具结果优先；有它就不再重复注入 always-on 版本块
                if _pre_skill_reference:
                    if "【工具查询结果】" not in docs:
                        docs = (f"{docs}\n\n{_pre_skill_reference}"
                                if docs else _pre_skill_reference)
                else:
                    _vblock = await self._version_reference_block(
                        request.query, request.session_id, memory.turns[-4:])
                    if _vblock and "【版本参考】" not in docs:
                        docs = f"{docs}\n\n{_vblock}" if docs else _vblock
                return docs

            def _cancel_prefetch() -> None:
                """ticket/courtesy/工具循环等直达分支：停掉不再需要的预取任务。"""
                self._cancel_retrieval(_retrieval_task)
                if _plan_task is not None:
                    _plan_task.cancel()
            _intent_t0 = time.perf_counter()
            _plan = None
            if _intent_task is not None:
                # 超时上限 6s：意图走独立 deepseek 客户端，本地/弱网路径建连+请求可达
                # 3-4s（实测 intent_ms=4002 撞 4s 上限被强制判 diagnosis → 提单轮
                # 整个会话走偏）。6s 给足余量；意图与检索并发，超时兜底仍是 diagnosis。
                try:
                    _intent = await asyncio.wait_for(_intent_task, timeout=6.0)
                except (asyncio.TimeoutError, Exception):
                    _intent = "diagnosis"
            else:
                # 合并模式：_plan_tools 内部已有 6s 超时兜底（diagnosis+原话检索）
                _plan = await _plan_task
                _intent = _plan[0]
            t_stream["intent"] = round((time.perf_counter() - _intent_t0) * 1000)
            logger.info(f"[stream] 意图={_intent} intent_ms={t_stream['intent']}"
                        + ("（合并规划）" if _plan is not None else ""))

            # ---- 规划器选中本地 Skill → 确定性执行，短路检索/回答链路（1204） ----
            # 是否调用由 LLM 规划器决定（工具说明书见 skills/*.py）；这里只负责执行。
            try:
                from ai.agents.AiDiagnosisPlatform.skills import (
                    SkillContext as _SkillContext, SkillError as _SkillError,
                    SkillResult as _SkillResult, skill_registry as _skill_registry,
                )
                _skill_calls = [
                    (n, a) for n, a in ((_plan[1] if _plan else []) or [])
                    if _skill_registry.get(n) is not None
                ]
            except Exception as e:  # noqa: BLE001 技能模块异常不阻断原链路
                logger.warning(f"[skill] 模块加载失败（忽略）: {type(e).__name__}: {e}")
                _skill_calls = []
            if _skill_calls:
                _skill_name = _skill_calls[0][0]
                _skill = _skill_registry.get(_skill_name)
                _skill_ctx = _SkillContext(
                    session_id=request.session_id,
                    username=request.created_by or "",
                    query=request.query,
                    attachments=(memory.metadata.get("agent_state") or {}).get("attachments") or [],
                    tool_args=_skill_calls[0][1] if isinstance(_skill_calls[0][1], dict) else {},
                )
                _cancel_prefetch()
                yield {"event": "status", "data": {
                    "stage": "tool_running", "tool": _skill_name,
                    "label": getattr(_skill, "status_label", "") or "调用工具中…"}}
                try:
                    _skill_result = await _skill.run(_skill_ctx)
                except _SkillError as exc:
                    _skill_result = _SkillResult(message=str(exc))
                except Exception:
                    logger.exception("[skill] 执行失败: session=%s", request.session_id)
                    _skill_result = _SkillResult(message="文件转换失败，请稍后重试。")
                if _skill_result.data.get("fallback"):
                    # 检索型 Skill 没匹配到明确条目：不短路，继续走常规
                    # 检索/回答链路（规划器同时选的 search_kb 仍然有效）。
                    logger.info(
                        "[skill] %s 无匹配，回落常规链路: session=%s",
                        _skill_name, request.session_id)
                elif _skill is not None and getattr(_skill, "augment_only", False):
                    # 查询型工具：结果作为资料交给主回复器，不直接模板短路。
                    _pre_skill_reference = (
                        "【工具查询结果】（精确查询结果，回答以此为准）\n"
                        + _skill_result.message)
                    logger.info(
                        "[skill] %s augment -> main responder: session=%s",
                        _skill_name, request.session_id)
                else:
                    state.diagnosis_rounds += 1
                    state.phase = "diagnosing"
                    yield {"event": "token", "data": _skill_result.message}
                    _skill_final = await self._finalize_diagnosis(
                        request.session_id, state,
                        thinking="", action="answer", message=_skill_result.message,
                        streaming=True,
                    )
                    if _skill_result.artifacts:
                        _skill_final["artifacts"] = [
                            item.to_public() for item in _skill_result.artifacts]
                    _skill_final.update(_skill_result.data)
                    if _skill_final.get("title"):
                        yield {"event": "title", "data": {"title": _skill_final["title"]}}
                    yield {"event": "result", "data": _skill_final}
                    return

            # ---- 工具执行过程提示（1204）：联网搜索优先展示，其次规划器选中的资料工具 ----
            if _intent == "diagnosis" and getattr(request, "web_search", False):
                yield {"event": "status", "data": {
                    "stage": "web_searching", "tool": "web_search",
                    "label": _TOOL_STATUS_LABELS["web_search"]}}
            else:
                _first_tool, _first_label = _plan_tool_status(_plan[1] if _plan else None)
                if _first_tool and _intent in ("diagnosis", "ticket"):
                    yield {"event": "status", "data": {
                        "stage": "tool_running", "tool": _first_tool,
                        "label": _first_label}}

            # diagnosis_nokb = 诊断意图但本轮无需知识库（续接轮/通用对话）。
            # 归一成 diagnosis + 独立 _needs_kb 旗标：下面的工具循环判断、
            # courtesy 回落等分支结构都不用重复写。合并模式下无 nokb 类别，
            # 由规划器「无 search_kb 工具」自然表达同一语义。
            _needs_kb = True
            if _intent == "diagnosis_nokb":
                _intent = "diagnosis"
                _needs_kb = False
            elif _plan is not None:
                _needs_kb = any(n == "search_kb" for n, _a in _plan[1])

            # ---- 快速提单（ORS-1332）：新触发 或 等待项目/版本回答 ----
            # 规划器本轮的 quick_ticket 参数优先；等待回答的轮次即使规划器判成
            # diagnosis/courtesy 也要接住（项目名/序号/版本号是快速流程的答案，
            # 不能让主对话分支把状态吞掉）。只认「能还原出项目/版本」的回答，
            # 用户问别的问题时不劫持，走正常链路（快速状态保留）。
            _quick_args = next(
                (a for n, a in ((_plan[1] if _plan else []) or [])
                 if n == "quick_ticket"), None)
            _quick_hint = next(
                (a for n, a in ((_plan[1] if _plan else []) or [])
                 if n == "quick_project_hint"), None)
            if _quick_args and not _normalize_quick_type(
                    _quick_args.get("ticket_type")):
                # 类型非法：不进入快速分支（否则无事件返回=用户空等），
                # 回落普通 ticket 流程
                logger.info(f"[stream] quick_ticket 类型非法，回落普通流程: {_quick_args}")
                _quick_args = None
            _quick_active = bool(state.quick_ticket)
            _quick_awaiting_summary = bool(
                state.quick_ticket
                and _normalize_quick_type(
                    (state.quick_ticket or {}).get("ticket_type"))
                and not str((state.quick_ticket or {}).get("summary") or "").strip())
            _quick_answer = False
            if _quick_active and not state.quick_project:
                _qpool = state.project_candidates or []
                _quick_answer = bool(
                    _qpool and self._match_quick_project(request.query, _qpool)
                ) or _is_none_project_text(request.query)
            elif (_quick_active
                  and _is_usp_product_project(state.quick_project)
                  and not _normalize_usp_version(state.quick_version)):
                _quick_answer = _parse_usp_version_text(request.query) is not None
            # 快速流程等待中，寒暄/取消意图下即使规划器误带 quick_ticket 也不进快速
            # 分支（且不接项目/版本答案），交给 courtesy 分支清掉快速状态；否则「算了」
            # 会被写成问题描述。无快速状态时的「你好+提bug」不拦，仍按快速提单处理。
            if _intent == "courtesy" and not _quick_answer and state.quick_ticket:
                _quick_args = None
            # 补描述轮：上一轮只说了「我要提bug/提需求」，本轮回答作为概述。
            # courtesy/ticket（算了/谢谢/取消/改走常规转工单）不劫持——它们要交给
            # 寒暄或常规提单分支处理，否则取消话术会被当成问题描述存进工单。
            _quick_capture = _quick_awaiting_summary and _intent == "diagnosis"
            if _quick_args or _quick_answer or _quick_capture:
                _cancel_prefetch()
                # 快速提单不检索知识库：明确提示「准备工单」，避免继续显示检索/思考。
                yield {"event": "status", "data": {
                    "stage": "quick_ticket", "label": "正在准备工单…",
                    "round": state.diagnosis_rounds}}
                logger.info(f"[stream] 快速提单分支: session={request.session_id}, "
                            f"trigger={'planner' if _quick_args else ('answer' if _quick_answer else 'summary')}")
                async for ev in self._quick_ticket_branch(
                        request, state, memory, _quick_args, _quick_hint):
                    yield ev
                return

            # 项目题挂着未答（编号候选在 state，题面文字不带列表）：答「1」这类
            # 序号轮必须走主协议（_proj_pick_block/会话状态块注入候选才有还原
            # 通道）。oneshot 纯文本分支既无协议也无候选，flash 拿着不带列表的
            # 题面上文只能瞎猜（0903 生产实锤：把意图判断过程当答案输出）。
            # 与草稿守卫同理：挂着就回落主循环。
            _pending_proj_ask = bool(getattr(state, "project_candidates", None))

            # 车型会话（XQE 试点）必须走主循环。车辆选项引导规则
            # （_vehicle_mode_block）和出选项的唯一出口（主循环 JSON 顶层
            # vehicle_choices → _validate_vehicle_choices → _finalize_diagnosis
            # → result.vehicle_choices）都只挂在主循环上；单轮分支和工具循环
            # 分支是纯文本流式，既拿不到那条规则也没有能携带选项的字段。一旦
            # 落进去，模型只能把分叉树整个摊平在正文里（0930 实锤：卸货/放货
            # 异常整张 A~G 表直出，前端一个气泡都拿不到）。与 _has_draft /
            # _pending_proj_ask 守卫同理：缺协议的分支不进。
            _in_vehicle_mode = bool(
                (memory.metadata.get("vehicle_mode") or {}).get("model"))

            # ---- 代码事实工具（模型规划器自主选择，诊断场景才执行）----
            # 只执行规划器选中的代码工具（lookup_fact/search_code/search_version_diff），
            # 按 SSE status(tool, phase=start/end) 实时推送阶段；预算/超时/去重/审计
            # 在 CodeToolRuntime 内统一控制。提单/快速提单/寒暄/草稿/车型分支不执行。
            _code_plan_calls = []
            if _intent == "diagnosis" and _plan is not None:
                _code_plan_calls = [
                    (n, dict(a or {})) for n, a in (_plan[1] or [])
                    if n in _CODE_INTEL_PLANNER_NAMES
                ]
            _code_plan_state: dict = {"evidence": [], "docs": ""}

            async def _run_code_plan_stream():
                """执行代码工具并按真实开始/结束事件流式 yield（通用异步生成器）。"""
                if not _code_plan_calls:
                    return
                if (memory.metadata.get("ticket_draft")
                        or getattr(state, "project_candidates", None)
                        or _in_vehicle_mode):
                    logger.info(f"[code_intel] 场景隔离：跳过代码工具 session={request.session_id}")
                    return
                try:
                    from ai.core.code_intel.tools import (
                        CodeToolRuntime, format_result_for_model,
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[code_intel] 模块加载失败（跳过）: {e}")
                    return
                runtime = CodeToolRuntime(
                    session_id=request.session_id, query=request.query)
                for _nm, _ag in _code_plan_calls:
                    _q: asyncio.Queue = asyncio.Queue()

                    async def _emit(data, _q=_q):
                        await _q.put({"event": "status", "data": data})

                    async def _runner(nm=_nm, ag=_ag):
                        try:
                            await runtime.execute(nm, ag)
                        finally:
                            await _q.put(None)

                    runtime.emit_status = _emit
                    _task = asyncio.create_task(_runner())
                    try:
                        while True:
                            _item = await _q.get()
                            if _item is None:
                                break
                            yield _item
                        await _task
                    finally:
                        if not _task.done():
                            _task.cancel()
                _code_plan_state["evidence"] = list(runtime.evidence)
                _code_plan_state["docs"] = "\n\n".join(
                    format_result_for_model(e.get("tool", ""), e)
                    for e in runtime.evidence)
                if _code_plan_calls:
                    logger.info(
                        f"[code_intel] 本轮代码工具完成: session={request.session_id}, "
                        f"calls={len(_code_plan_calls)}, evidence={len(runtime.evidence)}, "
                        f"budget_ms={runtime.budget.elapsed_ms:.0f}")

            if _intent == "ticket":
                # 提单意图 → 不需要知识库检索。
                if self._clear_quick_flow_state(state):
                    logger.info(f"[stream] 转常规提单分支，清理残留快速提单状态: "
                                f"session={request.session_id}")
                    _save_agent_state(memory, state)
                    await self._memory_manager.save_memory(memory)
                    _pending_proj_ask = bool(state.project_candidates)
                yield {"event": "status", "data": {
                    "stage": "generating_ticket", "label": "正在整理工单信息…",
                    "round": state.diagnosis_rounds}}
                reference_docs = "（提单轮跳过检索）"
                if _plan is not None:
                    # 合并模式：规划若带 lookup_ticket（如「针对595的问题再提一单」），
                    # 执行它挂 state——快路径 prompt 当轮带「用户引用的历史工单」区块，
                    # 草稿字段预填有据；search_kb 丢弃。plan_task 已 await 完毕，无需 cancel。
                    _lookup_calls = [(n, a) for n, a in _plan[1] if n == "lookup_ticket"]
                    if _lookup_calls:
                        await self._execute_plan_tools(
                            request.session_id, state, _lookup_calls,
                            request.created_by, query=request.query)
                        logger.info(f"[stream] 意图判提单，查单预取已挂 state: "
                                    f"session={request.session_id}")
                    else:
                        logger.info(f"[stream] 意图判提单（规划无查单）: "
                                    f"session={request.session_id}")
                else:
                    logger.info(f"[stream] 意图判提单，取消检索: session={request.session_id}")
                    _cancel_prefetch()
                if os.getenv("AI_TICKET_TOOL_LOOP", "") == "1":
                    logger.info(f"[stream] 工具循环开关开启，走 submit_ticket 工具: session={request.session_id}")
                    async for ev in self._ticket_tool_loop_branch(request, state, memory):
                        yield ev
                    return
                state.ticket_fast_lane = True
                # 字段复核预跑：decide 与主 LLM 并行——意图判定认出提单后即可
                # 启动（decide 的输入是完整对话快照，不依赖主 LLM 本轮输出），
                # 把 decide 的 ~5s 思考藏进主 LLM 的等待里。主 LLM 最终 submit
                # 且清单未定时零等待复用；走 ask/answer 则后台跑完即弃
                # （纯读不写状态，无副作用）。草稿挂起/清单已锁/收集中不预跑：
                # 各有自己的字段来源，预跑反而引入过期输入。
                if (state.required_fields is None
                        and not state.ticket_collecting
                        and not memory.metadata.get("ticket_draft")):
                    _prefetch_snap = (state.context_start,
                                      getattr(state, "ticket_boundary_prefix", ""))
                    _prefetch_decide = asyncio.create_task(
                        self._compute_ticket_fields(
                            request.session_id, memory, _prefetch_snap[0],
                            boundary_prefix=_prefetch_snap[1]))

                    def _swallow_prefetch(t: asyncio.Task) -> None:
                        # task 无人 await 便完成时的异常消化（防 never-retrieved 告警）
                        if not t.cancelled() and t.exception() is not None:
                            logger.info(f"[decide_fields] 预跑失败(已忽略): {t.exception()}")
                    _prefetch_decide.add_done_callback(_swallow_prefetch)
                    logger.info(f"[stream] decide 预跑已启动(与主LLM并行): "
                                f"session={request.session_id}")
            elif (_intent == "diagnosis"
                  and os.getenv("AI_DIAGNOSIS_TOOL_LOOP", "") == "1"
                  and not _in_vehicle_mode):
                # 诊断意图 → 走诊断工具循环（search_kb + submit_ticket）。
                # LLM 自主决定：查不查知识库、查什么、查几次，再生成回答；
                # 也可顺势提单（submit_ticket 也在工具列表里）。
                # 保留 thinking（诊断需要深度推理）；取消后台检索（工具循环里 LLM 自己查）。
                if _needs_kb:
                    yield {"event": "status", "data": {
                        "stage": "retrieving", "round": state.diagnosis_rounds}}
                _cancel_prefetch()
                logger.info(f"[stream] 诊断工具循环开关开启，走 search_kb + submit_ticket: session={request.session_id}")
                async for ev in self._diagnosis_tool_loop_branch(
                        request, state, memory, expose_code=True):
                    yield ev
                return
            elif _intent == "diagnosis":
                if _needs_kb:
                    yield {"event": "status", "data": {
                        "stage": "retrieving", "round": state.diagnosis_rounds}}
                # 草稿挂起时的守卫：补充说明（如「项目是XX」）常被 flash 误判成
                # diagnosis——诊断单轮分支没有草稿处理能力，LLM 会在正文里谎称
                # 「已记到工单上」而草稿根本没动。与 courtesy 的取消话术守卫同理：
                # 有待确认草稿时不进单轮分支，回落主循环（草稿轮铁律在那）。
                # 项目题挂着未答同理（见 _pending_proj_ask 注释）：序号/名称回答
                # 需要主协议还原，单轮分支没有候选也没有协议。
                _has_draft = bool(memory.metadata.get("ticket_draft"))
                if (not _needs_kb and not _has_draft and not _pending_proj_ask
                        and not _in_vehicle_mode):
                    # 诊断但无需知识库（续接轮/通用对话）：单轮分支自带最近 8 轮对话
                    # + 省略式追问承接规则，靠上文即可作答，省下 rerank 等检索尾延。
                    # plan-execute 开时以规划器为准：它判了工具就执行（判无工具 → 空，
                    # 等价 nokb 直答）。
                    if _plan_task is not None:
                        reference_docs = await _get_reference_docs()
                    else:
                        reference_docs = ""
                        logger.info(f"[stream] 意图判 diagnosis_nokb，取消检索直接单轮: session={request.session_id}")
                        _cancel_prefetch()
                        # 本轮不查知识库，但用户开了联网搜索 → 只补外部资料
                        if getattr(request, "web_search", False):
                            reference_docs = await self._web_search_reference(
                                _pick_web_search_query(request.query, _plan),
                                request.session_id)
                    if _code_plan_calls:
                        async for _code_ev in _run_code_plan_stream():
                            yield _code_ev
                        if _code_plan_state["docs"]:
                            reference_docs = (
                                f"{reference_docs}\n\n{_code_plan_state['docs']}"
                                if reference_docs else _code_plan_state["docs"])
                    _cev = _code_plan_state["evidence"]
                    if _cev:
                        async for ev in self._diagnosis_oneshot_branch(
                                request, state, memory, reference_docs, fill_problem_summary=True,
                                buffer_output=True, guard_evidence=_cev):
                            yield ev
                    else:
                        async for ev in self._diagnosis_oneshot_branch(
                                request, state, memory, reference_docs, fill_problem_summary=True):
                            yield ev
                    return
                # 诊断单轮：等资料（plan-execute=执行规划工具；否则并发检索）
                # → 小 prompt 1 次 LLM 直接回答（无工具往返）
                # 车型会话的 nokb 轮仍要回落主循环（出选项的协议只在那儿），但
                # 沿用 nokb 的省检索纪律：续接语的检索词本身就是噪声，召回的无关
                # 内容反而会污染选项；plan-execute 开时照旧执行规划工具
                # （lookup_ticket 等要挂 state）。
                if _in_vehicle_mode and not _needs_kb and _plan_task is None:
                    reference_docs = ""
                    _cancel_prefetch()
                    logger.info(f"[stream] 车型会话 nokb 轮回落主循环（跳过检索）: "
                                f"session={request.session_id}")
                else:
                    reference_docs = await _get_reference_docs()
                if _has_draft or _pending_proj_ask or _in_vehicle_mode:
                    logger.info(f"[stream] 草稿/项目题/车型会话挂着，诊断意图回落主循环"
                                f"（防序号回答或车辆选项掉进无候选无协议的单轮分支）: "
                                f"session={request.session_id}")
                else:
                    logger.info(f"[stream] 诊断走单轮分支（服务端检索+1次LLM）: session={request.session_id}")
                    if _code_plan_calls:
                        async for _code_ev in _run_code_plan_stream():
                            yield _code_ev
                        if _code_plan_state["docs"]:
                            reference_docs = (
                                f"{reference_docs}\n\n{_code_plan_state['docs']}"
                                if reference_docs else _code_plan_state["docs"])
                    _cev = _code_plan_state["evidence"]
                    if _cev:
                        async for ev in self._diagnosis_oneshot_branch(
                                request, state, memory, reference_docs, fill_problem_summary=True,
                                buffer_output=True, guard_evidence=_cev):
                            yield ev
                    else:
                        async for ev in self._diagnosis_oneshot_branch(
                                request, state, memory, reference_docs, fill_problem_summary=True):
                            yield ev
                    return
            elif _intent == "courtesy":
                # 快速提单等待中用户说「算了/谢谢」等寒暄或取消 → 清掉残留快速状态
                if self._clear_quick_flow_state(state):
                    logger.info(f"[stream] 快速提单被寒暄/取消打断，清理状态: "
                                f"session={request.session_id}")
                    _save_agent_state(memory, state)
                    await self._memory_manager.save_memory(memory)
                    _pending_proj_ask = bool(state.project_candidates)
                # 草稿存在时的取消话术（「算了 不提了」）常被判成 courtesy——
                # 单轮闲聊分支没有 ticket_cancel 处理，LLM 会在正文里谎称
                # 「已取消草稿」而草稿根本没删。守卫：有待确认草稿时不走闲聊
                # 分支，回落主循环（草稿轮铁律在那，取消/补充由 LLM 结构化判定）。
                # 项目题挂着未答同理：答序号/「好的」要主协议还原或重新引导。
                # 车型会话同理：短回复（选完选项后的「好的」「知道了」）常被判成
                # 闲聊，落单轮分支就没有车辆块了，上一轮 last_choices 的承接规则
                # 一并丢失，用户再追问一嘴分叉又得整张表直出。
                if (memory.metadata.get("ticket_draft") or _pending_proj_ask
                        or _in_vehicle_mode):
                    logger.info(f"[stream] 草稿/项目题/车型会话挂着，闲聊意图回落主循环"
                                f"（防取消话术/序号回答/车辆选项掉进无处理能力的单轮分支）: "
                                f"session={request.session_id}")
                    reference_docs = await _get_reference_docs()
                else:
                    # 意图判闲聊 → 停掉还在跑的检索（rerank 等 await 点立刻取消，thread pool 尾随可接受）
                    reference_docs = ""
                    logger.info(f"[stream] 意图判闲聊，取消检索: session={request.session_id}")
                    _cancel_prefetch()
                    if os.getenv("AI_DIAGNOSIS_TOOL_LOOP", "") == "1":
                        # 闲聊也走小 prompt 工具循环：7200 字大 prompt 对一句
                        # 「谢谢/哈哈」纯属浪费，循环无工具调用时直接输出回答。
                        logger.info(f"[stream] 闲聊走工具循环（小 prompt）: session={request.session_id}")
                        async for ev in self._diagnosis_tool_loop_branch(
                                request, state, memory, expose_code=False):
                            yield ev
                        return
                    logger.info(f"[stream] 闲聊走单轮小 prompt: session={request.session_id}")
                    async for ev in self._diagnosis_oneshot_branch(request, state, memory, ""):
                        yield ev
                    return
            else:
                # 兜底（意图识别失败按 diagnosis 处理）：等资料 → 单轮分支。
                # 车型会话回落主循环（车辆选项协议只在那儿）。
                reference_docs = await _get_reference_docs()
                if _in_vehicle_mode:
                    logger.info(f"[stream] 车型会话兜底回落主循环: session={request.session_id}")
                else:
                    logger.info(f"[stream] 意图兜底走单轮分支: session={request.session_id}")
                    if _code_plan_calls:
                        async for _code_ev in _run_code_plan_stream():
                            yield _code_ev
                        if _code_plan_state["docs"]:
                            reference_docs = (
                                f"{reference_docs}\n\n{_code_plan_state['docs']}"
                                if reference_docs else _code_plan_state["docs"])
                    _cev = _code_plan_state["evidence"]
                    if _cev:
                        async for ev in self._diagnosis_oneshot_branch(
                                request, state, memory, reference_docs, fill_problem_summary=True,
                                buffer_output=True, guard_evidence=_cev):
                            yield ev
                    else:
                        async for ev in self._diagnosis_oneshot_branch(
                                request, state, memory, reference_docs, fill_problem_summary=True):
                            yield ev
                    return

        t_stream["retrieve"] = round((time.perf_counter() - t_ret) * 1000)
        logger.info(f"[stream] 检索完成: {t_stream['retrieve']}ms, docs_len={len(reference_docs)}"
                    + ("（闲聊跳过检索）" if _is_greeting else ""))

        # 纯问候 → 单轮小 prompt 分支（无检索文档、无工具往返，1 次 LLM）。
        # 问候轮跳过意图分类后不能落 7200 字大 prompt——一句「你好」不值得。
        if _is_greeting:
            logger.info(f"[stream] 纯问候走单轮小 prompt: session={request.session_id}")
            async for ev in self._diagnosis_oneshot_branch(request, state, memory, ""):
                yield ev
            return

        # 项目预填取数：仅提单上下文轮拉用户名下项目（普通问答轮零开销）。
        # 快路径 + 收集轮 + 草稿轮都要注入列表，LLM 照抄 project_choice 由
        # 服务端严格校验后走 pending_prefill_project 单向管道（防鬼打墙铁律）。
        _user_projects = None
        if (state.ticket_fast_lane or state.ticket_collecting
                or memory.metadata.get("ticket_draft")
                # 出题未答（对话闸门/prepare 项目引导）：答编号轮虽无收集/草稿，
                # 也要拉名下项目注入诊断 prompt——LLM 照抄 project_choice 更稳
                or state.project_candidates):
            try:
                _user_projects = await self._get_user_projects(request.created_by)
            except Exception as e:
                logger.warning(f"[stream] 拉取用户项目失败，跳过预填: {e}")

        prompt = self._build_diagnosis_prompt(state, memory, reference_docs, user_projects=_user_projects, query=request.query)
        # 草稿存在的补充/取消轮：强制注入字段写入与取消规则。实测 gpt 系模型会
        # 在正文里说「已记录处理人」却不写 state_update.collected_info → 服务端判
        # 「无新增」→ 补充完成后不自动重新弹窗;说「已清空草稿」却不置 ticket_cancel
        # → 草稿根本没删,按钮仍弹旧草稿。注入后让模型把意图结构化落字段。
        if memory.metadata.get("ticket_draft"):
            prompt += (
                "\n\n【草稿轮铁律】当前存在待确认的工单草稿，先判断本轮用户消息属于哪类，按类型结构化输出：\n"
                "0. 与草稿无关的新问题（如换了话题问「车不动了怎么办」「平台登不上」）→ "
                "正常答疑：action=answer 回答该问题，不写任何 state_update 字段、不碰草稿——"
                "草稿保留等用户回头处理，🔴 绝不把新问题硬套成「草稿补充」；"
                "若用户紧接着要求为这个**新问题**提单（「帮我转工单」）→ "
                "输出 reset_ticket=true，服务端清掉旧草稿重新收集。\n"
                "1. 补充/修改（如「提单给XX」「补充一下XX」）→ 把补充内容写入"
                " state_update.collected_info（指名处理人写入 requested_assignee），"
                "再输出 action=answer 简短确认。只写正文不写字段会被系统判定为没有补充。\n"
                "2. 取消/删除（如「不提单了」「把草稿删了」「算了不转了」）→ 必须输出"
                " ticket_cancel=true，只回复「好的，不转工单。有什么其他问题随时问我。」"
                "——绝不能在正文里假装「已清空草稿」，服务端只有看到 ticket_cancel=true"
                "才会真正删除草稿。"
            )
            if _user_projects:
                _proj_lines = "\n".join(f"- {p['name']}（编号: {p['code']}）" for p in _user_projects)
                prompt += (
                    "\n3. 🔴 用户名下项目列表（仅这些可选）：\n" + _proj_lines + "\n"
                    "用户本轮明确说要给其中某个项目提单/换项目时，把该项目名称从上面列表"
                    "**原样照抄**进输出 JSON 的 project_choice 字段（与 action 平级）；"
                    "没提到或对不上就留空字符串。绝不追问项目名称、不要在正文里播报项目情况。\n"
                )
        t_stream["prompt_chars"] = len(prompt)
        logger.info(f"[stream] prompt构建完成: {t_stream['prompt_chars']} chars, retrieve={t_stream['retrieve']}ms")

        yield {"event": "status", "data": {"stage": "analyzing", "round": state.diagnosis_rounds}}

        t_llm = time.perf_counter()
        t_stream["overhead_before_llm"] = round((t_llm - t0) * 1000)
        raw_tokens: list[str] = []
        t_first_llm = None
        _buf = ""          # 累积缓冲区，用于检测 JSON→消息边界
        _json_done = False # True 表示已越过 JSON 区域
        _msg_yielded = False   # 是否已向用户流出消息正文（末尾兜底输出用）
        # 收集模式/已有草稿/提单快路径的回复延迟到结构化结果处理后再输出：
        # 用户说“取消提单”时，LLM 正文和服务端取消话术可能相同，若先流出 LLM 正文，
        # 后端随后又输出系统话术，前端就会看到两遍“好的，不转工单”。
        # 快路径必须同样抑制（0827 生产实锤）：对话提单轮前置项目闸门要在响应
        # 结束后接管话术，若 ask 形态的正文边流边发（"什么时候开始卡？ vehicle 编号？
        # "），等闸门执行时字已经收不回来——项目题会拼接在字段追问后面。
        # 抑制期间正文由 parsed 处理区各分支统一裁决：gate/拦截段换成系统话术，
        # 其余情形由末尾兜底一次性补发完整正文。
        _suppress_msg = bool(state.ticket_collecting or memory.metadata.get("ticket_draft")
                             or state.ticket_fast_lane)
        _msg_buf: list[str] = []  # 缓冲短消息（如 submit 的"好的"），超阈值再流式输出
        _MSG_BUF_FLUSH = 20       # 超过此字符数才流式，避免短消息先出去再卡等后续处理
        _generating_sent = False  # generating_ticket 状态是否已发（流式阶段 JSON 就位时发；submit 块兜底补发，防重复）
        def _flush_msg_buf():
            """将缓冲的消息 token 一次性流式输出"""
            nonlocal _msg_yielded
            for t in _msg_buf:
                _msg_yielded = True
                yield {"event": "token", "data": t}
            _msg_buf.clear()
        # 流式调用，如果没有 stream 方法则回退到 complete()
        # 提单快路径（ticket_fast_lane）：prompt 已在 _build_diagnosis_prompt 换成精简版
        # （不带知识库/人设/诊断规则，~2 千字）。thinking 保留，输入短了首 token 也快。
        _stream = getattr(self._llm_client, "stream", None)
        try:
            if _stream is None:
                # 非流式 LLM，用 complete() + 逐字输出模拟
                # 提单快路径：thinking 保持开启（中间档）——prompt 已精简到 ~600 字符，
                # 开 thinking 也只有 3-5s，换来入口轮字段判断质量不下降。
                raw = await self._llm_client.complete(
                    prompt=prompt, max_tokens=8000, temperature=0.5,
                    # 提单/字段收集只做结构化字段提取，不需要深度思考；
                    # 关闭 thinking 可明显降低首 token 等待时间。
                    thinking=False if (state.ticket_fast_lane or state.ticket_collecting
                                       or os.getenv("AI_DIAGNOSIS_THINKING", "1") == "0") else None)
                if t_first_llm is None:
                    t_first_llm = time.perf_counter()
                    t_stream["llm_first_token"] = round((t_first_llm - t_llm) * 1000)
                # 拆出 JSON 区域和消息区域，只把消息正文送入 _msg_buf（节流输出）
                _msg_start = _find_json_end(raw)
                if _msg_start >= 0:
                    # 抑制与否尊重初值（收集模式/草稿/fast lane 的正文统一由
                    # parsed 处理区裁决，此处不得擅自放行）
                    msg_body = raw[_msg_start:]
                else:
                    # JSON 未闭合（max_tokens 截断/格式异常）：不输出残破 JSON，
                    # 交由 _parse_agent_output 兜底提取正文或给默认回复
                    msg_body = ''
                raw_tokens.append(raw)  # 完整 raw 供 _parse_agent_output 解析
                if not _suppress_msg and msg_body:
                    for ch in msg_body:
                        _msg_yielded = True
                        yield {"event": "token", "data": ch}
            else:
                # 提单快路径：thinking 保持开启（中间档）——prompt 已精简到 ~600 字符，
                # 开 thinking 也只有 3-5s（实测 591 字符 llm_first 5s），
                # 换来入口轮字段判断质量不下降。
                async for token in _stream(
                        prompt=prompt, max_tokens=8000, temperature=0.5,
                        # 提单/字段收集仅需结构化提取，关闭 thinking，避免用户长时间等待。
                        thinking=False if (state.ticket_fast_lane or state.ticket_collecting
                                       or os.getenv("AI_DIAGNOSIS_THINKING", "1") == "0") else None):
                    raw_tokens.append(token)
                    if not _json_done:
                        _buf += token
                        msg_start = _find_json_end(_buf)
                        if msg_start >= 0:
                            _json_done = True
                            # JSON 完整 → 就地解析 action。submit 时立刻发「正在生成工单」
                            # 状态并抑制正文 token——否则 LLM 的「好的」会先流到前端、
                            # generating_ticket 状态后到，用户看到「好的」闪现再切动画。
                            _is_submit_action = False
                            try:
                                # _buf[:msg_start] 是完整 JSON（裸或 fenced），剥掉围栏后解析
                                _json_part = re.sub(r"^```(?:json)?\s*", "", _buf[:msg_start])
                                _json_part = re.sub(r"```\s*$", "", _json_part).strip()
                                _pd = json.loads(_json_part)
                                _is_submit_action = (_pd.get("action") or "").strip().lower() == "submit"
                            except Exception:
                                _is_submit_action = False
                            if _is_submit_action:
                                # submit：只吞正文，不发「生成工单中」动画。
                                # 服务端就绪门槛可能把 submit 打回 ask（required_fields 未齐），
                                # 若这里乐观发动画，用户会看到「生成工单中」→ 两秒后又开始问信息。
                                # 动画统一推迟到 submit 块（就绪判定通过后、真正 build_ticket 前）发。
                                _suppress_msg = True
                                # 不 yield tail，后续 token 也全部吞掉（raw_tokens 照常累积供最终解析）
                                continue
                            tail = _buf[msg_start:]
                            # 严格流式：token 直接 yield，不进 _msg_buf 缓冲（避免短消息积攒到流结束才一次性吐→"突然一大片"）
                            if tail and not _suppress_msg:
                                if t_first_llm is None:
                                    t_first_llm = time.perf_counter()
                                    t_stream["llm_first_token"] = round((t_first_llm - t_llm) * 1000)
                                _msg_yielded = True
                                yield {"event": "token", "data": tail}
                    else:
                        if not _suppress_msg:
                            if t_first_llm is None:
                                t_first_llm = time.perf_counter()
                                t_stream["llm_first_token"] = round((t_first_llm - t_llm) * 1000)
                            _msg_yielded = True
                            yield {"event": "token", "data": token}
        except (AITimeoutError, ServiceUnavailableError, Exception) as e:
            logger.error(
                f"[stream] LLM流式调用失败: type={type(e).__name__}, "
                f"session={request.session_id}, round={state.diagnosis_rounds}, "
                f"turns={len(memory.turns)}, has_image={has_image}, error={e}",
                exc_info=True,
            )
            msg = "AI 诊断服务暂时不可用，请稍后再试。"
            for ch in msg:
                yield {"event": "token", "data": ch}
            yield {"event": "result", "data": {
                "type": "diagnosis", "thinking": "", "action": "ask",
                "message": msg, "agent_state": _agent_state_summary(state),
                "_tokens_streamed": True,
            }}
            return

        raw = "".join(raw_tokens)
        t_stream["llm_agent"] = round((time.perf_counter() - t_llm) * 1000)
        logger.info(f"[timing] overhead={t_stream.get('overhead_before_llm','?')}ms  "
                     f"retrieve={t_stream.get('retrieve','?')}ms  "
                     f"prompt={t_stream.get('prompt_chars','?')}chars  "
                     f"llm_first={t_stream.get('llm_first_token','?')}ms  "
                     f"total={t_stream.get('llm_agent','?')}ms")

        parsed = self._parse_agent_output(raw)
        # 用于区分“仅重复确认已有草稿”和“用户补充了新信息”。
        # LLM 可能在补充轮复述旧字段，只有值实际变化时才允许重建草稿并再次 review。
        _collected_before_turn = dict(state.collected_info or {})
        _su = parsed.get('state_update')
        _su_keys = list(_su.keys()) if isinstance(_su, dict) else []
        logger.info(f"[stream] LLM parsed: action={parsed['action']} intent={parsed.get('intent','?')} "
                    f"state_update_keys={_su_keys} "
                    f"msg_preview={parsed.get('message','')[:150]!r}")

        # 项目预填（单向管道）：LLM 从注入列表照抄的 project_choice 只接受精确匹配。
        # 校验池 = 名下项目 + 本单发出的选择题候选（票史项目可能不在名下 role
        # 列表里，但发题时已验证过来源合法，编号还原出的名称必须能命中）。
        # 抄不齐 = 幻觉信号 → 置空走弹窗。宁空勿错，不做模糊容错。
        # _pf_hit_this_turn：本轮预填「新鲜命中」（choice/last/mention 提升任一），
        # 供 _pf_fresh 区分「刚答编号该弹窗」与「陈旧预填误触发」。
        _pf_hit_this_turn = False
        # 🔴 答编号轮服务端定序（0916 task835 三连实锤）：候选挂起 + 用户纯序号
        # 回应时序号语义唯一（按钮列表位置），机械映射服务端直接定——LLM 照抄
        # 有两类实锤幻觉：越界「7」被抄成上下文项目（预填对话内项目）、序号撞
        # 项目 code 走精确匹配预填列表外项目。有效序号强制覆盖 LLM 输出；越界
        # 置空不预填（弹窗必选兜底），防「预填了不在按钮列表里的项目」。
        if (state.project_candidates
                and _parse_seq_reply(request.query) is not None):
            _handled, _seq_choice = _resolve_seq_choice(
                request.query, state.project_candidates)
            if _handled:
                if _seq_choice is not None:
                    parsed["project_choice"] = _seq_choice.get("name") or ""
                    logger.info(f"[stream] 答编号轮服务端定序: 序号命中 "
                                f"{_seq_choice.get('name')!r}（覆盖 LLM 输出）")
                else:
                    parsed["project_choice"] = ""
                    logger.warning(
                        f"[stream] 答编号越界: 序号超出候选范围 "
                        f"(1-{len(state.project_candidates)})，project_choice 置空")
        if str(parsed.get("project_choice") or "").strip():
            _choice_raw = str(parsed.get("project_choice")).strip()
            if _is_none_project_text(_choice_raw):
                # 1329：LLM 把「没有我的项目」照抄成 project_choice，
                # 与序号入口同义：转弹窗全量搜索，不预勾兜底。
                parsed["project_choice"] = ""
                state.project_via_dialog = True
                state.project_asked = False
                state.project_candidates = []
                state.project_ask_user_replied = False
                state.ambiguous_project_candidates = []
                state.pending_prefill_project = None
                logger.info(f"[stream] project_choice=「{_choice_raw}」→ 转弹窗全量搜索")
            # 🔴 原话溯源门（0916 conv1325/task835 实锤）：预填已落地（答编号
            # 「2」正确命中摇人吧服务号、还原块已清空）后，后续收集轮 LLM 从
            # 快路径注入的名下项目列表里幻觉照抄 project_choice="MMQ自测"，
            # 把正确预填覆盖掉——话术报 MMQ自测、用户弹窗手动改回，预填与
            # 所选项目不一致。choice 必须在本轮原话里有支撑（直呼项目名/
            # 还原块挂起时的序号回应/last 指代），无支撑=幻觉，拒收并保留
            # 现有预填（用户改项目走弹窗或原话明说，两者都不受限）。
            elif not self._project_choice_supported(
                    _choice_raw, request.query,
                    bool(state.project_candidates)):
                logger.warning(
                    f"[stream] project_choice 原话溯源不支撑，拒收幻觉保留现有预填: "
                    f"{_choice_raw[:50]!r} query={(request.query or '')[:50]!r} "
                    f"pending={getattr(state, 'pending_prefill_project', None) and state.pending_prefill_project.get('name')!r}")
                parsed["project_choice"] = ""
            elif _choice_raw.lower() == "last":
                # 指代上一单项目（0828 智能感）：数据来自真实提交记录，无需校验池；
                # 上单无项目（存量会话/未绑定）→ 按未命中处理，闸门出题兜底
                _lt = state.last_submitted_ticket or {}
                _lt_name = str(_lt.get("project") or "").strip()
                if _lt_name:
                    state.pending_prefill_project = {
                        "name": _lt_name,
                        "code": str(_lt.get("project_id") or "")}
                    _pf_hit_this_turn = True
                    # 同轮 planner 捕捉的 mentioned_project 双通道只留预填：
                    # 残留到草稿后的轮次会被提单意图重新提升为陈旧预填，
                    # 误触发自动 review（0903 实锤：草稿后问「没有弹窗」answer 被吞）
                    state.mentioned_project = None
                    state.project_candidates = []
                    # 项目已定，歧义反问同步终结：防挂起候选持续注入反问块，
                    # 回答与已预填项目自相矛盾（0829）
                    state.ambiguous_project_candidates = []
                    logger.info(f"[stream] 项目指代上次工单命中: {_lt_name}")
                else:
                    logger.warning('[stream] project_choice="last" 但上单无项目记录，'
                                   '按未命中走闸门出题')
            else:
                _pf_pool = list(_user_projects or [])
                for _pc in (state.project_candidates or []):
                    if _pc not in _pf_pool:
                        _pf_pool.insert(0, _pc)
                _pf = self._match_project_choice(_choice_raw, _pf_pool)
                # 歧义挂起期间的臆断防线（0829 S1b 实锤）：原话匹配多个候选时
                # LLM 挑一个照抄 = 臆断，必须有本轮原话唯一命中支撑才收，
                # 否则拒收走闸门歧义出题反问。
                if _pf and not self._choice_supported_by_amb(
                        request.query, _pf, state.ambiguous_project_candidates):
                    logger.warning(
                        f"[stream] 歧义挂起期间 project_choice 无原话支撑，"
                        f"拒收臆断: {_choice_raw[:50]!r}")
                    _pf = None
                    parsed["project_choice"] = ""
                if _pf:
                    state.pending_prefill_project = _pf
                    _pf_hit_this_turn = True
                    # 同轮 planner 捕捉的 mentioned_project 双通道只留预填：
                    # 残留到草稿后的轮次会被提单意图重新提升为陈旧预填，
                    # 误触发自动 review（0903 实锤：草稿后问「没有弹窗」answer 被吞）
                    state.mentioned_project = None
                    # 编号/名称→项目映射使命完成即清空：预填已落地，后续收集轮不再
                    # 注入还原块（防 LLM 反复照抄同一 choice），也不泄漏到草稿补充轮
                    state.project_candidates = []
                    # 项目已定，歧义反问同步终结：防挂起候选持续注入反问块，
                    # 回答与已预填项目自相矛盾（0829）
                    state.ambiguous_project_candidates = []
                    logger.info(f"[stream] 项目预填命中: {_pf['name']}({_pf['code']})")
                else:
                    logger.warning(f"[stream] project_choice 未命中用户项目列表，忽略: "
                                   f"{_choice_raw[:50]!r}")

        # 非 submit：立即 flush 缓冲的消息 token（诊断长消息已超阈值流式输出过了，
        # 这里只 flush 短消息或 complete() 模式下的残余缓冲）
        if parsed["action"] != "submit":
            for ev in _flush_msg_buf():
                yield ev

        # ---- Step 0: 话题切换重置（LLM 判断）----
        # 场景：上一话题的草稿还挂着（弹窗取消未清），用户已切换到新问题并再次
        # 要求提单。旧机制把这种轮次当「旧草稿补充」，复用旧字段清单出缝合怪
        # 工单（0826 生产实锤：任务模拟器培训的草稿残留，车不动的新提单弹旧内容）。
        # 新旧话题的判断全交 LLM：输出 reset_ticket=true → 服务端清空提单状态重走。
        if parsed.get("reset_ticket", False):
            logger.info(f"[stream] LLM 判定新话题提单，重置提单状态: session={request.session_id}, "
                        f"旧主题={state.problem_summary[:40]!r}")
            memory.metadata.pop("ticket_draft", None)
            state.required_fields = None
            state.collected_info = {}
            state.ticket_collecting = []
            state.collect_rounds = 0
            state.field_ask_rounds = {}
            state.ticket_ready = False
            state.ticket_fast_lane = False
            # 只清编号候选映射、保留 project_asked：候选是「人」的属性不是话题
            # 属性，换话题重提不该把同一个项目问题再问一遍；若用户在新话题里
            # 点名项目，prefill 管道会照常接管。
            state.project_candidates = []
            self._clear_quick_flow_state(state)
            # 歧义反问是话题级临时澄清状态：换话题重提 → 清空，不再追问旧项目的歧义
            state.ambiguous_project_candidates = []

        # ---- Step 1: 先应用 LLM 提炼的 state_update（含 problem_summary），
        #     让 _can_submit 基于 LLM 判断后的有效问题描述做决策 ----
        self._apply_state_update(state, parsed["state_update"])
        _has_new_supplement = (
            bool(state.collected_info)
            and state.collected_info != _collected_before_turn
        )

        # ---- 引用上一单的重复提单机械闸门（1224 生产实锤）----
        # 用户消息明确引用「上一张已提交工单的号」、且本轮 problem_summary 仍是
        # 该单主题（没有描述新问题）时，即使 LLM 误判 ticket_intent/action=submit，
        # 也不再生成新草稿——只回答该单事项。否则会拿旧问题上下文重建一版
        # 「看起来像第一张草稿」的新草稿，用户点悬浮球又复用同一版。
        if (_is_last_ticket_reference_submission(
                state, request.query, bool(parsed.get("reset_ticket", False)))
                and (parsed.get("ticket_intent")
                     or parsed.get("action") == "submit")):
            _last_no = str((state.last_submitted_ticket or {}).get("ticket_id") or "")
            logger.info(f"[stream] 引用上一单 #{_last_no} 且未描述新问题，"
                        f"拦截重复提单: session={request.session_id}")
            parsed["action"] = "answer"
            parsed["ticket_intent"] = False
            parsed["message"] = (
                f"这是上一张单 #{_last_no} 的事项，我先不重复提单。"
                "如果要针对新问题再提一单，请直接描述新的问题。")
            state.ticket_collecting = []
            state.ticket_ready = False
            memory.metadata.pop("ticket_draft", None)

        # ---- 跨单引用兜底（自然语言指代「上次提的单里有」；@#N 显式语法已在本轮
        #      预查注入）：主 LLM 输出 referenced_ticket → 查单挂 state，下轮注入 ----
        _ref_raw = str(parsed.get("referenced_ticket") or "").strip()
        if _ref_raw and not state.ticket_ref_context:
            state.ticket_ref_context = await _lookup_ticket_ref(
                _ref_raw, request.created_by)
            logger.info(f"[stream] 主LLM识别工单指代: ref={_ref_raw!r}, "
                        f"查询{'已挂state(下轮注入)' if state.ticket_ref_context else '空(未找到/失败)'}")

        # ---- 字段清单来源：主 LLM state_update.required_fields（方向三合并）----
        # 不再在 ticket 意图轮预跑 _decide_ticket_fields——字段和问句由同一个
        # 带完整对话上下文的主 LLM 顺手出（1-2 个非空清单；空/省略视为未决定，
        # 0827 起不再采纳空清单），避免独立 flash 调用与对话「两张皮」。
        # decide 在「提单就绪门槛」独立复核：主 LLM 说清直接 submit 时兜底定清单。

        # ---- 项目提及提升（0828 治本）：咨询轮持久化的 mentioned_project 在
        #      提单意图出现时提升为预填——闸门不出题，直接进字段补充/弹窗。
        #      提及发生在用户说项目名的那一轮（不受提单轮历史窗口截断影响），
        #      唯一子串匹配已保证不收错项目；预填随弹窗可改 + 播报提示。
        if (parsed.get("ticket_intent") and not state.pending_prefill_project
                and state.mentioned_project):
            state.pending_prefill_project = state.mentioned_project
            state.mentioned_project = None  # 单向管道：消费即清，取消重提走闸门
            state.ambiguous_project_candidates = []  # 歧义反问随预填消费清空（0829）
            _pf_hit_this_turn = True
            logger.info(f"[mention] 提单消费持久化项目提及: "
                        f"{state.pending_prefill_project['name']}")

        # ---- 项目引导环节前置（0827 用户钉死规则）：对话里只要出现提单意图，
        # 本单第一轮一律先出纯项目选择题，答完才进入信息补充——不分「问了半天
        # 再说提单」还是「直接说给我提单」。主 LLM 这轮想问字段也好、喊 submit
        # 也好、全齐直达也好，都先撞这道闸，话术由服务端模板接管（与拦截段同源）。
        # 答编号经 prefill 校验池还原预填；候选空/已出过题/已点名项目/已在收集中
        # → 原流程照旧。按钮路径不经此处（prepare_ticket 与项目零关联）。
        # 出题候选记入 _gate_proj_choices，收尾塞 result 事件给前端渲染可点按钮
        # （与 prepare 路径统一：点击=以用户身份发送序号走编号还原链路）。
        # 0916 补 action=submit 触发（task835 用户实测）：信息完备的直接提单，
        # flash 输出 submit 却漏填 ticket_intent → 闸门被绕过先问字段，违反
        # 「提单先引导项目后补字段」规定。submit=LLM 已认定提单，更该先撞项目题
        # （出题轮同轮预置 decide 挂收集，答完编号必进字段收集，闭环已有）。
        # ORS-985：项目题出口①——LLM 判定用户表示候选里没有他的项目
        # （project_none）。解除项目题状态、本单改走弹窗自选，闸门/预填不再
        # 拦项目。此判定只在候选挂着时有效（没出过题不存在"不在里面"）。
        if (state.project_candidates
                and parsed.get("project_none")
                and not parsed.get("ticket_cancel", False)):
            state.project_asked = False
            state.project_candidates = []
            state.ambiguous_project_candidates = []
            state.project_via_dialog = True
            state.project_ask_user_replied = False
            _save_agent_state(memory, state)
            logger.info("[stream] project_none：候选不含用户项目，项目改走弹窗，"
                        "闸门放行")

        # ORS-985：项目题出口②（防抖）——出题后用户发过非序号消息（解释、
        # 追问、"不在里面"等）就不再机械重问；序号消息走答题链路不在此列。
        if (state.project_asked and state.project_candidates
                and _parse_seq_reply(request.query) is None):
            if not state.project_ask_user_replied:
                state.project_ask_user_replied = True

        # 排除 ticket_cancel：取消提单轮的 action 也是 submit，不能被截胡出题。
        _gate_proj_choices = []
        logger.info(
            "[stream] 项目闸门判定: "
            f"ticket_intent={parsed.get('ticket_intent')!r} "
            f"action={parsed['action']!r} "
            f"cancel={parsed.get('ticket_cancel')!r} "
            f"asked={state.project_asked!r} "
            f"pending={bool(state.pending_prefill_project)!r} "
            f"collecting={state.ticket_collecting!r} "
            f"draft={bool(memory.metadata.get('ticket_draft'))!r}")
        if ((parsed.get("ticket_intent")
                or parsed.get("action") == "submit")
                and not parsed.get("ticket_cancel", False)
                and not state.project_asked
                and not state.project_via_dialog
                and not state.pending_prefill_project and not state.ticket_collecting
                # 草稿已存在＝项目已进草稿（预填/弹窗已定），再出选题只会
                # 打断草稿后的补充与追问（0903 实锤：问「没有弹窗」被出题顶掉）
                and not memory.metadata.get("ticket_draft")):
            if state.ambiguous_project_candidates:
                # 歧义挂起时提单（0829）：用户已说了项目只是没匹配上——
                # 编号题直接用歧义候选（票史近度已排前 5），别再拿票史
                # 候选绕一圈逼用户答「不是这些」。候选转编号还原链路
                # （挂起清空→_proj_pick_block 正常注入，答序号走服务端
                # code 匹配双保险，比反问块的 LLM 照抄更稳）。
                _gate_cands = state.ambiguous_project_candidates
                state.ambiguous_project_candidates = []
            else:
                try:
                    _gate_cands = await self._get_project_candidates(
                        request.created_by)
                except Exception:
                    _gate_cands = []
            if _gate_cands:
                _gate_orig_action = parsed["action"]
                state.project_asked = True
                state.project_candidates = _gate_cands
                state.project_ask_user_replied = False  # 新题重置防抖（ORS-985）
                parsed["action"] = "ask"
                parsed["message"] = _build_project_choice_ask(_gate_cands)
                _gate_proj_choices = [
                    {"index": i, "name": str(c.get("name") or "").strip(),
                     "code": str(c.get("code") or "").strip()}
                    for i, c in enumerate(_gate_cands, 1)
                ]
                logger.info(f"[stream] 提单意图→先出项目选择题({len(_gate_cands)}个): "
                            f"接管action={_gate_orig_action}")
                _msg_buf.clear()
                _msg_yielded = True
                yield {"event": "token", "data": parsed["message"]}
                # ---- 同轮预置信息补充环节（0827 生产实锤补丁）----
                # 直说提单形态下主 LLM 按 fast lane 引导省略 required_fields 直接
                # submit → 闸门截胡出题后没人初始化收集模式；用户答完编号那轮
                # submit 走到就绪门槛时 decide 定清单 + backfill 把模糊话术抠成
                # 字段值凑齐（如「配一下库位」变成库位编号），假齐直达弹窗——
                # 信息补充环节整个被跳过。此处趁 decide 并行预跑多半已完成，
                # 当轮锁定清单并挂上 collecting：答完编号必然进入收集模式，
                # 该模式每轮结构化提取且不做 backfill，假齐通道封死。
                # decide 判「真无缺口」（诉求一句话说清）则不设 → 保持直达弹窗。
                if (state.required_fields is None and not state.ticket_collecting):
                    _pf_ok_g = (_prefetch_decide is not None and _prefetch_snap
                                == (state.context_start,
                                    getattr(state, "ticket_boundary_prefix", "")))
                    try:
                        await asyncio.wait_for(
                            self._decide_ticket_fields(
                                request.session_id, state, memory,
                                prefetch=_prefetch_decide if _pf_ok_g else None),
                            timeout=25.0)
                    except Exception:
                        # decide 失败/超时：清单保持未定，后续轮照旧兜底
                        logger.info("[proj_ring] 项目题轮决定字段超时/失败，"
                                    "信息补充由后续轮兜底")
                    if (state.required_fields and not state.ticket_collecting):
                        # 与 prepare 闸门同口径：_assess 剔除 project 字段
                        # （project 不进字段清单铁律）+ _canonical_key 归一化
                        _, _g_missing = _assess_ticket_readiness(state)
                        if _g_missing:
                            state.ticket_collecting = _g_missing
                            logger.info(f"[proj_ring] 项目题轮预置信息补充: "
                                        f"collecting={_g_missing}")

        # ---- Step 2: 闭环保护（基于 last_submitted_ticket + 新 problem）----
        # 在 LLM 提炼 problem_summary 之后判断：刚提完单且无新问题 → 拦截重复提单。
        _can, _reason = _can_submit(state)

        # ---- LLM 输出 action=submit → 受闭环保护 ----
        if parsed["action"] == "submit" and not _can:
            parsed["action"] = "answer"
            parsed["message"] = _reason
            logger.info(f"[stream] LLM submit 被闭环拦截")

        # 注：不再有服务端字段兜底触发提单。完全信任 LLM 的 ticket_ready / action=submit
        # 判断（实测多轮流程下 LLM 自己会 submit）。服务端只守闭环 + 收集轮次上限。

        # ---- 工单填写模式：取消 / 计数 + 字段齐/超限 → 提单 ----
        _force_submit = False  # 收集超限强制提单：跳过剩余字段校验，弹窗里用户仍可补齐
        _has_pending_ticket = bool(
            state.ticket_collecting or memory.metadata.get("ticket_draft")
            # 答编号轮（choice 命中新鲜预填）无 collecting 无草稿也算 pending：
            # 字段齐时 _pf_fresh 要在此分支强制 submit 自动弹窗（0903 路径统一）
            or _pf_hit_this_turn
        )
        if _has_pending_ticket and parsed.get("ticket_cancel", False):
            # 用户明确不提单（LLM 判 ticket_cancel=true）→ 退出收集模式，回到正常诊断。
            # 弹窗关闭不会走这里；只有 LLM 结构化判断为取消才清理。
            logger.info(f"[stream] LLM 判用户取消提单，退出收集模式: query={request.query[:40]}")
            _cancelled_topic = state.problem_summary or ""
            state.ticket_collecting = []
            state.collect_rounds = 0
            state.ticket_ready = False
            state.required_fields = None
            state.collected_info = {}
            state.pending_prefill_project = None
            state.field_ask_rounds = {}
            _clear_ticket_reference_state(state)
            state.project_asked = False       # 项目选择题随本单取消重置
            state.project_ask_user_replied = False  # ORS-985：防抖标记随取消重置
            state.project_via_dialog = False   # ORS-985：弹窗标记随取消重置
            state.project_candidates = []
            state.mentioned_project = None    # 项目提及随取消清空（重提走闸门）
            state.ambiguous_project_candidates = []  # 歧义反问随取消清空（0829）
            # 快速提单（ORS-1332）随取消清空：防残留 quick 状态劫持后续项目回答
            state.quick_ticket = None
            state.quick_project = None
            state.quick_version = None
            state.problem_summary = ""
            state.ticket_type = ""
            memory.metadata.pop("ticket_draft", None)
            # 取消标记写入 last_submitted_ticket：拦截「取消后立刻再点转工单按钮」。
            if not state.last_submitted_ticket:
                state.last_submitted_ticket = {
                    "ticket_id": "cancelled",
                    "title": "取消的草稿",
                    "topic": _cancelled_topic,
                    "submitted_at": int(time.time()),
                }
                state.user_spoke_after_submit = False  # 取消即重新武装闸门
            _save_agent_state(memory, state)
            await self._memory_manager.save_memory(memory)
            parsed["action"] = "answer"
            parsed["message"] = "好的，不转工单。有什么其他问题随时问我。"
            _msg_buf.clear()
            _msg_yielded = True
            yield {"event": "status", "data": {"stage": "collect_cancel"}}
            yield {"event": "token", "data": parsed["message"]}
        elif _has_pending_ticket:
            # 计数与超限强制提单只对「正在收集」的轮生效。草稿已生成的补充轮
            # （弹窗关闭后补充信息/说项目名）收集早已完成，不存在「收集超限」。
            # 0824 生产事故：草稿生成时 collect_rounds 已计到上限且未复位，下一轮
            # 「项目是摇人吧项目」+1 被判超限强制提单，用户看到莫名其妙的
            # 「信息收集超限」话术，LLM 的自然回复也被吞掉。
            if state.ticket_collecting:
                state.collect_rounds += 1
            # 弹窗关闭后的补充轮：如果本轮确实新增字段且固定清单已齐，
            # 即使 LLM 只输出了 ask，也自动进入 review，避免补充完成后只回话不弹窗。
            # ⚠️ 条件用 _has_pending_ticket 而非 state.ticket_collecting：草稿存在时
            # 字段往往已齐，ticket_collecting 被清空为 []（falsy），若只看它，
            # 弹窗取消后再补充指定接单人/备注这类非必填信息就永远触发不了自动 review。
            _supplement_ready, _supplement_missing = _assess_ticket_readiness(state)
            # 本轮新拿到项目预填（如「项目是摇人吧」/ 答编号 choice 命中）→
            # 重建草稿重发弹窗，让预填结果对用户可见。预填管道是单向的，只在提单
            # submit 时消费（_build_ticket），answer 轮不消费就会一直挂着。
            # 0903 路径统一：无草稿场景（按钮/对话出题→答编号，首单未到过 review）
            # 只要本轮「新鲜命中」且字段齐也强制 submit——机械保证答完编号自动
            # 弹窗，不依赖 LLM 自己输出 submit。陈旧预填（跨轮挂着未消费）无此
            # 待遇：_pf_hit_this_turn=False，answer 轮不被顶掉（0903 被吞事故镜像）。
            _pf_fresh = (state.pending_prefill_project is not None
                         and (bool(memory.metadata.get("ticket_draft"))
                              or (_pf_hit_this_turn and _supplement_ready)))
            if (((_has_new_supplement and _supplement_ready) or _pf_fresh)
                    and not parsed.get("ticket_cancel", False)):
                parsed["action"] = "submit"
                logger.info(f"[stream] 补充字段已齐/项目预填，自动进入 review: session={request.session_id}")
            if parsed["action"] == "submit":
                # LLM 自己判断字段齐了：回填与就绪判定统一交给下方「提单就绪门槛」。
                # 这里不再单独回填/自动提单——此前 backfill 会把助手刚问的话当答案
                # 幻觉填字段 → 判定假齐 → 用户还没回答就提前弹窗。
                pass
            elif state.ticket_collecting:
                # LLM 还在 ask：不回填（backfill 会把提问里的词当答案），
                # 只刷新缺失清单；轮数超限仍强制弹窗（防鬼打墙）。
                _, _tc_missing = _assess_ticket_readiness(state)
                if state.collect_rounds >= _MAX_COLLECT_ROUNDS:
                    _log_ticket_state(state, "collect_rounds_exceeded_force_submit", missing=_tc_missing)
                    logger.info(f"[stream] 收集轮数超限({state.collect_rounds})，强制提单: missing={_tc_missing}")
                    state.ticket_collecting = []
                    _force_submit = True
                    parsed["action"] = "submit"
                elif _tc_missing:
                    # ---- 字段卡死保险丝：本轮结束仍缺的字段计数 +1（收到值/被
                    #      跳过的自动清出），连续 _MAX_FIELD_ASK_ROUNDS 轮收不到
                    #      值 → 强制记「无」移出清单。LLM 违反自身「每字段只问
                    #      一次」铁律时的服务端兜底（0825 生产：账户名连问 4 次）。
                    #      _tc_missing 是中文标签，回填/计数用 required_fields 的
                    #      英文 key（_assess_ticket_readiness 按该 key 判非空）----
                    _lbl2key = {_lbl: _canonical_field_key(_k)
                                for _k, _lbl in (state.required_fields or {}).items()}
                    _pairs = [(f, _lbl2key.get(f, _canonical_field_key(f))) for f in _tc_missing]
                    _far = state.field_ask_rounds
                    for _, k in _pairs:
                        _far[k] = _far.get(k, 0) + 1
                    _pair_keys = {k for _, k in _pairs}
                    for k in list(_far):
                        if k not in _pair_keys:
                            _far.pop(k, None)
                    _stuck_pairs = [(f, k) for f, k in _pairs
                                    if _far.get(k, 0) >= _MAX_FIELD_ASK_ROUNDS]
                    if _stuck_pairs:
                        for f, k in _stuck_pairs:
                            state.collected_info[k] = "无（用户指代历史工单/未直接提供）"
                            _far.pop(k, None)
                        _stuck_lbls = {f for f, _ in _stuck_pairs}
                        state.ticket_collecting = [f for f in _tc_missing
                                                   if f not in _stuck_lbls]
                        logger.info(f"[stream] 字段卡死保险丝触发，强制记无跳过: "
                                    f"{sorted(_stuck_lbls)}, 剩余缺失={state.ticket_collecting}")
                        if not state.ticket_collecting:
                            # 全部字段要么已收集要么强制跳过 → 等价字段齐，直接进 review
                            parsed["action"] = "submit"
                    else:
                        state.ticket_collecting = _tc_missing

        # ---- 提单就绪门槛：LLM 决定的 required_fields 全非空 ----
        #  放在 phase 转换之前：action 改 ask 后 phase 不会被置为 escalated
        if parsed["action"] == "submit" and not _force_submit:
            # 首次转单：专门调一次 LLM 决定要补哪 2-3 个字段（锁进 required_fields）。
            # 优先复用意图判定后启动的预跑任务（与主 LLM 并行，隐藏 decide 思考时间）；
            # 快照校验：本轮内切片参数被改（reset_ticket 等）则预跑输入过期，丢弃同步重算。
            _decided = None
            if state.required_fields is None:
                _pf_ok = (_prefetch_decide is not None
                          and _prefetch_snap == (state.context_start,
                                                 getattr(state, "ticket_boundary_prefix", "")))
                _decided = await self._decide_ticket_fields(
                    request.session_id, state, memory,
                    prefetch=_prefetch_decide if _pf_ok else None)
            # 转单首轮回填：decide 的清单可能包含对话里已明确说过的信息
            # （0825 生产实锤：用户刚说「新车，XSC111，没路径」「无法移动」，
            # 清单仍列「车辆编号」「故障现象」，被逼把自己刚说过的话重答一遍，
            # 答烦后开始敷衍，最后收集轮超限强弹）。判据=未进收集模式（此刻
            # 对话里没有服务端追问，不存在「提问当答案」的误提取源；收集轮
            # 每轮已结构化提取，不重复回填）。假缺口消掉后只问真正没说过的。
            # ⚠️ decide 路径也保留 backfill：prefilled 是 decide 自报的，纠不了
            # 它自己列的假缺口（认为没说过才列入清单，自相矛盾处无值可报），
            # 必须靠 backfill 的二次独立提取兜底。prefilled 已填的字段会自动
            # 缩小 backfill 的提取目标（全齐则直接短路不发请求）。
            if (state.required_fields and not state.ticket_collecting
                    and state.collect_rounds == 0):
                await self._backfill_collected_info(request.session_id, state, memory)
            # 收集模式已经在每轮结构化提取并合并 collected_info；
            # 这里不要再调用 _backfill_collected_info（会额外发起一次 LLM 请求，
            # 也可能把助手上一轮的追问内容误当成用户答案），直接按固定清单校验。
            _as_ready, _as_missing = _assess_ticket_readiness(state)
            if not _as_ready:
                # 项目出题只有两处（对话闸门 / prepare 闸门），此处不再出题
                # （0903 清理旧拦截段）：prompt 协议 submit ⇒ ticket_intent=true，
                # 前置闸门与 submit 同轮已跑，到这里 asked=False 只剩「闸门轮候选
                # 查询失败/为空而本轮成功」的同轮抖动窗口——此时 submit 已喊出，
                # 出题时机也不对。字段追问照常，项目由收集轮 _proj_pick_block /
                # 弹窗必选兜底。
                _log_ticket_state(state, "submit_blocked_not_ready", missing=_as_missing)
                logger.info(f"[stream] 提单拦截(字段未齐): missing={_as_missing}")
                parsed["action"] = "ask"
                # 追问话术优先用 decide 三合一的 ask_message（省一次 flash）；
                # 仅当 decide 预判的缺口与实际缺口完全一致时才直接用——
                # 主 LLM 可能又往 collected_info 填了字段，不一致时沿用旧话术
                # 会把已答项再问一遍（用户最烦重复问）。否则现场生成。
                _ask_msg = ""
                if _decided and state.required_fields:
                    _pred_missing = [
                        lbl for _k, lbl in state.required_fields.items()
                        if not (state.collected_info.get(_canonical_field_key(_k)) or "").strip()]
                    if sorted(_pred_missing) == sorted(_as_missing):
                        _ask_msg = str(_decided.get("ask_message") or "").strip()
                # 后验门同盖此出口：decide 预拟话术与现场生成同一违令面
                _ask_msg = _strip_project_ask(_ask_msg)
                parsed["message"] = _ask_msg or await self._generate_missing_ask(
                    _as_missing, state, memory)
                state.ticket_collecting = _as_missing  # 进入工单填写模式，聚焦收集缺失字段
                yield {"event": "status", "data": {"stage": "need_info", "missing_info": _as_missing}}
                # LLM 喊 submit 但被拦截 → 丢弃缓冲（可能含 JSON 残片如 ,"message":"好的"}），
                # 直接用系统追问话术，避免 JSON 碎片漏到前端。
                _msg_buf.clear()
                _msg_yielded = True  # 抑制末尾兜底输出
                yield {"event": "token", "data": parsed["message"]}

        # ---- 提前进入收集模式：LLM 判提单意图 + 说 ask + 存在必填缺项 ----
        #  提单意图由 LLM 输出 ticket_intent 判定（服务端不猜关键词）。
        #  普通咨询里 LLM 也会 ask（正常追问）——不加意图门槛会把所有多轮咨询
        #  都拖进收集模式。
        #  ⚠️ 这里不做 backfill：LLM 刚问完字段，此时回填会把提问里的词当答案
        #  （如问「潜伏车还是叉车」时把「潜伏车」提取成 robot_type），missing 判空、
        #  进不了收集模式，下一轮走完整诊断拖 10s+。收集模式下（用户已答完）才回填。
        #  ⚠️ 也不做 ask→submit 转换：LLM 的追问判断优先，服务端不抢话。
        if (parsed["action"] == "ask" and not state.ticket_collecting
                and parsed.get("ticket_intent", False)):
            _, _tc_missing = _assess_ticket_readiness(state)
            if _tc_missing:
                state.ticket_collecting = _tc_missing
                logger.info(f"[stream] 提前进入收集模式(ask→collect): missing={_tc_missing}")

        # ---- Step 3: 应用 action → phase 转换 ----
        self._apply_action_phase(state, parsed["action"])

        # ---- 提单执行：LLM 输出 action=submit 时直接提单 ----
        # 服务端做最终校验（project 必填、closed-loop 拦截），不做额外兜底覆盖 LLM 判断
        ticket_data = None
        if parsed["action"] == "submit":
            _log_ticket_state(state, "llm_action_submit")
            # 「生成工单中」动画在这里发（就绪门槛已通过、即将 build_ticket 前）。
            # 流式阶段只吞正文不发动画——否则 LLM 的 submit 若被就绪门槛打回 ask，
            # 用户会看到「生成工单中」闪现后又被问信息。
            if not _generating_sent:
                _generating_sent = True
                yield {"event": "status", "data": {"stage": "generating_ticket"}}
            # 先把本轮 state（含 LLM 提炼的 problem_summary/collected_info）落盘，
            # 否则 submit() 从 memory 重新加载会拿到旧 state，闭环判定与 stream 不一致。
            # 项目提及提升兜底（0828 实测）：按钮 not_ready 转收集模式后闸门不进
            # （collecting 非空），用户在对话补字段触发的 submit 走到这里——
            # mentioned 未提升则提升，弹窗预填与播报链路（_pf_note）由此接通。
            # 闸门先提升过的场景 pending 已有值，此处幂等跳过。
            if not state.pending_prefill_project and state.mentioned_project:
                state.pending_prefill_project = state.mentioned_project
                state.mentioned_project = None
                logger.info(f"[mention] submit 段提升项目提及: "
                            f"{state.pending_prefill_project['name']}")
            _save_agent_state(memory, state)
            await self._memory_manager.save_memory(memory)
            try:
                draft = await self._build_ticket(request.session_id, state, memory,
                                                 prefill_project=state.pending_prefill_project)
                # check 只用于给前端弹窗展示 missing_fields（project 未选时弹窗内提示必选），
                # 对话路径不做拦截：required_fields 已在上方「提单就绪门槛」校验过（不齐已改 ask），
                # project 由用户在弹窗里选择——不能在对话里提示「请先在弹窗选项目」。
                check = _check_required_fields(draft)
                # 字段齐全 → 不自动提单，弹窗让用户核对/修改后确认
                # 幂等：上一轮已发 review 未确认（ticket_draft 已存在）→ 不重复发 review，只提示
                existing_draft = memory.metadata.get("ticket_draft")
                _has_new_supplement = (
                    bool(state.collected_info)
                    and state.collected_info != _collected_before_turn
                )
                # 只要本轮明确进入 submit，就统一用最新累计状态重建草稿并发送 review。
                # 旧逻辑在 existing_draft 且未识别出新增字段时只发 token、不发 review；
                # 但前面已经发出 generating_ticket，前端会永久停留在「正在生成工单」。
                # 同时，补充字段可能因 LLM key 归一化/旧草稿状态被误判为未新增，
                # 因此不能用 _has_new_supplement 决定是否弹窗。
                # 弹窗已打开时前端自身幂等保护，不会覆盖用户正在编辑的 overrides。
                if existing_draft and not _has_new_supplement:
                    logger.info(f"[stream] 已有待确认草稿，本轮 submit 重新发送 review: session={request.session_id}")
                else:
                    logger.info(f"[stream] 字段齐全，弹窗确认: session={request.session_id}, force={_force_submit}, supplement={_has_new_supplement}")
                if _force_submit:
                    # 收集超限强弹的草稿打标记：confirm_submit 的 collected_info
                    # 兜底校验放行——超限=字段问不齐才强弹，再拦就死锁
                    # （弹窗让提交、提交让回对话补充）
                    draft["force_submit"] = True
                memory.metadata["ticket_draft"] = draft
                state.phase = "diagnosing"
                state.ticket_collecting = []
                # 收集周期结束：计数器归零（否则草稿后的补充轮沿用旧计数，
                # 立刻触发超限强制提单）；预填已在上面 build_ticket 消费，
                # 清空单向管道，防止陈旧预填在后续轮重复触发自动 review。
                state.collect_rounds = 0
                state.pending_prefill_project = None
                # 草稿已带项目，mention 使命完成同步清空（兜底，防未预见的
                # 双通道路径残留）：陈旧提及会在草稿后的轮次被提单意图重新
                # 提升为预填，误触发自动 review 顶掉 answer（0903 实锤）
                state.mentioned_project = None
                # 项目选择题的编号候选映射随弹窗作废：无论预填是否命中，还原块
                # 都不该再注入后续轮（草稿补充轮注入只会诱导 LLM 反复照抄旧 choice）
                state.project_candidates = []
                _save_agent_state(memory, state)
                await self._memory_manager.save_memory(memory)
                yield {"event": "status", "data": {
                    "stage": "review",
                    "draft": draft,
                    "missing_fields": check["missing"],
                    "force_submit": _force_submit,
                }}
                # 由于不在这里提单，parsed action 改回 answer（避免 _finalize_diagnosis
                # 以 escalated 追加 system turn 污染对话），同时不调 submit() 清空状态。
                parsed["action"] = "answer"
                # 生成完成：弹窗 + 对话气泡回填固定话术（前端已切「正在生成工单」动画，
                # LLM 的「好的」不发，所以这里一定显示完整话术）。
                # 话术按「弹窗关闭后」的语境写：用户此时看到的只有对话气泡，
                # 要告诉他下一步做什么（补充信息 / 重新打开弹窗提交）。
                # 预填播报单一信息源：说的是草稿里校验后的真实 project 值。
                _pf_name = (draft.get("project") or "").strip()
                _pf_note = (f"项目已预填为「{_pf_name}」（可在弹窗中修改）。"
                            if _pf_name else "")
                if _force_submit:
                    parsed["message"] = ("工单草稿已生成（信息收集超限）。"
                                         f"{_pf_note}"
                                         "如需补充，直接在对话里告诉我；"
                                         "确认无误后点击转工单按钮，在弹窗中核对信息后提交。")
                else:
                    parsed["message"] = ("工单草稿已生成。"
                                         f"{_pf_note}"
                                         "可以在对话里继续补充"
                                         "（如指定处理人、发生时间），也可以直接点转工单按钮，"
                                         "在弹窗里核对后提交。")
                _msg_buf.clear()
                _msg_yielded = True  # 抑制末尾兜底输出
                yield {"event": "token", "data": parsed["message"]}
            except Exception as e:
                logger.error(f"[stream] 提单失败: session={request.session_id}, error={e}", exc_info=True)
                yield {"event": "status", "data": {"stage": "submit_failed", "error": str(e)}}
                # 丢弃 LLM 缓冲（可能含 JSON 碎片），直接用错误消息
                _msg_buf.clear()
                _msg_yielded = True
                # 兜底：防止 LLM role-play "已生成工单" 但实际提单失败
                if parsed["action"] == "submit":
                    parsed["action"] = "answer"
                    parsed["message"] = "提单过程中出现异常，请稍后重试或联系管理员。"

        # 车型追问选项（0930）：机械校验 + 会话态门控。合法才随 result 下发并
        # 记 last_choices；submit（话术服务端接管）与收集轮一律丢弃。常规会话
        # 即使 LLM 幻觉输出该字段也零附着（vehicle_mode 前置是唯一开关）。
        _vm_meta = (getattr(memory, "metadata", None) or {}).get("vehicle_mode") or {}
        _vc = None
        if _vm_meta.get("model"):
            _vc = self._validate_vehicle_choices(parsed)
            if _vc and (parsed["action"] == "submit" or state.ticket_collecting):
                _vc = None

        result_data = await self._finalize_diagnosis(
            request.session_id, state,
            parsed["thinking"], parsed["action"], parsed["message"],
            streaming=True, vehicle_choices=_vc)
        if ticket_data:
            result_data["ticket"] = ticket_data
        # 项目题轮：候选随 result 事件带给前端渲染可点按钮（与 prepare
        # not_ready 通道的 project_choices 同构，前端同一渲染逻辑）
        if _gate_proj_choices:
            result_data["project_ask"] = True
            result_data["project_choices"] = _gate_proj_choices
        # 车型追问气泡（0930）：随 result 下发，前端同位渲染可点按钮
        if _vc:
            result_data["vehicle_choices"] = _vc
        # 车型会话「相关操作手册」（ORS-1082）：本轮检索实际命中的手册文件随
        # result 下发，前端在回答气泡下渲染手册 chips（点击看全文）。没有命中
        # 就不带这个字段（前端不渲染空行）。分叉树直出轮不带（直出内容源就
        # 是分叉树本身，引导设施不外显）。
        if _vm_meta.get("model"):
            _manuals = self._vehicle_manuals.get(request.session_id) or []
            if _manuals:
                result_data["vehicle_sop_docs"] = _manuals

        # 标题生成：第2轮对话结束后通过独立 SSE event 发送
        if result_data.get("title"):
            yield {"event": "title", "data": {"title": result_data["title"]}}

        # 兜底：如果 LLM 只输出了 JSON 没有消息正文，或消息流被提前抑制（submit 被拦截），
        # 前面的流式 yield 不会触发任何 token。此时把最终 message（拦截/追问话术）
        # 作为一次性 token 发出去，确保前端有内容展示。
        if not _msg_yielded and parsed["message"]:
            for ch in parsed["message"]:
                yield {"event": "token", "data": ch}

        # 嵌入流式路径 timing
        t_stream["total"] = round((time.perf_counter() - t0) * 1000)
        result_data["timing"] = t_stream

        yield {"event": "result", "data": result_data}

    async def run_with_timeout(self, request: DiagnosisRequest, timeout: float = 30.0) -> dict:
        """超时保护在 LLM 调用层（asyncio.wait_for），这里只透传"""
        try:
            return await self.run(request)
        except Exception:
            return {
                "type": "diagnosis",
                "thinking": "",
                "action": "ask",
                "message": "AI 诊断服务暂时不可用，请稍后再试。",
                "agent_state": {},
            }


# ============================================================
# 全局单例
# ============================================================

_pipeline: Optional[AiDiagnosisPlatform] = None
_pipeline_lock = asyncio.Lock()


async def get_diagnosis_platform() -> AiDiagnosisPlatform:
    global _pipeline
    if _pipeline is None:
        async with _pipeline_lock:
            if _pipeline is None:
                _pipeline = AiDiagnosisPlatform()
    return _pipeline
