"""代码类工具：Schema、状态事件、预算/去重/超时、模型证据格式化。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from ai.core.logging import get_logger

from .audit import query_digest, write_audit
from .constants import canonical_repo
from .service import CodeIntelService, get_code_intel_service
from .settings import (
    budget_seconds,
    max_code_calls,
    max_diff_calls,
    max_fact_calls,
    tool_timeout_s,
)

logger = get_logger("CODE_INTEL")

CODE_TOOL_NAMES = ("lookup_fact", "search_code", "search_version_diff")
ALL_CODE_TOOLS = ("lookup_fact", "search_code", "search_version_diff", "read_code")


def code_tools_ready(state: Any = None, memory: Any = None) -> bool:
    """判断本轮是否允许暴露代码工具（开关 + 服务就绪 + 场景路由隔离）。"""
    try:
        from .settings import code_intel_enabled
        if not code_intel_enabled():
            return False
        if state is not None:
            if (getattr(state, "tool_loop_active", False)
                    or getattr(state, "ticket_collecting", None)
                    or getattr(state, "ticket_fast_lane", False)
                    or getattr(state, "quick_ticket", None)
                    or getattr(state, "quick_project", None)
                    or getattr(state, "quick_version", None)
                    or getattr(state, "project_candidates", None)):
                return False
        if memory is not None:
            md = getattr(memory, "metadata", None) or {}
            if md.get("ticket_draft"):
                return False
            if (md.get("vehicle_mode") or {}).get("model"):
                return False
        return get_code_intel_service().available()
    except Exception:  # noqa: BLE001
        return False


# ── 状态文案（label_key → 中文；前端可做 i18n 映射） ───────────────
TOOL_LABEL_KEY: Dict[str, str] = {
    "search_kb": "status_searching_kb",
    "search_history_tickets": "status_searching_history_tickets",
    "lookup_ticket": "status_querying_ticket",
    "list_user_projects": "status_querying_projects",
    "project_disambiguate": "status_confirming_project",
    "lookup_fact": "status_checking_facts",
    "search_code": "status_searching_code",
    "read_code": "status_reading_code",
    "search_version_diff": "status_comparing_versions",
    "web_search": "status_web_searching",
    "usp_to_keti_landmark": "status_converting_map",
    "analyzing": "status_thinking",
    "organizing": "status_organizing",
    "generating_ticket": "status_generating_ticket",
    "retrieving": "status_searching_kb",
}

LABEL_ZH: Dict[str, str] = {
    "status_searching_kb": "检索知识库中…",
    "status_searching_history_tickets": "查询历史工单中…",
    "status_querying_ticket": "查询工单信息中…",
    "status_querying_projects": "查询项目信息中…",
    "status_confirming_project": "确认项目中…",
    "status_checking_facts": "核对字段与配置中…",
    "status_searching_code": "查找代码中…",
    "status_reading_code": "查看实现细节中…",
    "status_comparing_versions": "对比版本差异中…",
    "status_web_searching": "联网搜索中…",
    "status_converting_map": "地图转换中…",
    "status_thinking": "思考中…",
    "status_organizing": "正在整理结论…",
    "status_generating_ticket": "正在生成工单…",
    "status_preparing_ticket": "正在准备工单…",
    "status_retrieving": "检索知识库中…",
}

LABEL_EN: Dict[str, str] = {
    "status_searching_kb": "Searching knowledge base…",
    "status_searching_history_tickets": "Searching historical tickets…",
    "status_querying_ticket": "Looking up ticket…",
    "status_querying_projects": "Looking up projects…",
    "status_confirming_project": "Confirming project…",
    "status_checking_facts": "Checking fields and config…",
    "status_searching_code": "Searching code…",
    "status_reading_code": "Reading implementation details…",
    "status_comparing_versions": "Comparing version changes…",
    "status_web_searching": "Searching the web…",
    "status_converting_map": "Converting map…",
    "status_thinking": "Thinking…",
    "status_organizing": "Organizing conclusion…",
    "status_generating_ticket": "Generating ticket…",
    "status_preparing_ticket": "Preparing ticket…",
    "status_retrieving": "Searching knowledge base…",
}


def tool_label(tool: str, detail: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """返回 (label_key, 中文文案)。版本对比带版本前提；不暴露内部路径/函数名。"""
    key = TOOL_LABEL_KEY.get(tool, "status_thinking")
    label = LABEL_ZH.get(key, "思考中…")
    d = detail or {}
    if tool == "search_version_diff":
        fv = str(d.get("from_version") or "").strip().lstrip("vV")
        tv = str(d.get("to_version") or "").strip().lstrip("vV")
        if fv and tv:
            label = f"对比版本差异中（v{fv} → v{tv}）…"
        elif tv:
            label = f"对比版本差异中（v{tv}）…"
    return key, label


def status_event(
    tool: str,
    phase: str,
    *,
    detail: Optional[Dict[str, Any]] = None,
    status: Optional[str] = None,
    elapsed_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """构造 SSE status 事件 data（stage=tool，兼容旧前端保留 stage 字段）。"""
    key = TOOL_LABEL_KEY.get(tool, "status_thinking")
    label = LABEL_ZH.get(key, "")
    if tool == "search_version_diff":
        _k, label = tool_label(tool, detail)
    data: Dict[str, Any] = {
        "stage": "tool",
        "phase": phase,
        "tool": tool,
        "label_key": key,
        "label": label,
    }
    if phase == "start":
        # 旧前端（只认 tool_running/web_searching）兼容：附带旧 stage 字段？不能两个 stage。
        # 旧前端忽略未知 stage 会保留现有占位；新前端识别 stage=tool。
        if detail:
            safe_detail = {}
            for k in ("version", "from_version", "to_version"):
                if detail.get(k):
                    safe_detail[k] = str(detail[k]).lstrip("vV")
            if safe_detail:
                data["detail"] = safe_detail
    if phase == "end":
        data["status"] = status or "ok"
        if elapsed_ms is not None:
            data["elapsed_ms"] = int(elapsed_ms)
    return data


# ── 工具 Schema（OpenAI function-calling） ───────────────────────
_SAFETY_DESC = (
    "返回内容为内部证据（internal_only），只可用于你内部推理；"
    "最终回复用户时严禁出现源码原文、代码块、文件路径/文件名/行号、内部注释、commit、内部函数名。"
)

LOOKUP_FACT_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "lookup_fact",
        "description": (
            "精确查询代码事实（字段名、枚举值、错误码、默认值、配置项、接口/DTO 字段、映射关系）。"
            "知识库/手册能直接确认时优先答，不要调用；只有知识库缺失/矛盾、需要精确字段/错误码/默认值/映射"
            "或实现细节时使用。结果只进内部推理。" + _SAFETY_DESC
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "description": "事实类型（可空）：enum/error_code/error_message/default/config/field/dto/mapping/api/constant",
                },
                "key": {
                    "type": "string",
                    "description": "要查的字段名/错误码/枚举名/配置项/符号（如 errorCode、20050、avoidMap、task_priority）",
                },
                "version": {
                    "type": "string",
                    "description": "USP 版本号（如 2.7.3 / 2.10.1.1）；不传默认最新正式版",
                },
                "repo": {
                    "type": "string",
                    "description": "可选限定仓库（如 Base、DevicePlatform、RobotAdapter、Core）",
                },
            },
            "required": ["key"],
        },
    },
}

SEARCH_CODE_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_code",
        "description": (
            "只读检索源码实现（条件分支、实现链路、某字段在代码中的使用位置）。"
            "先查知识库/历史工单；仅当知识库无法确认、需要实现细节或验证代码事实时调用。"
            "可指定版本与仓库缩小范围；不传版本默认最新正式版。结果只进内部推理。" + _SAFETY_DESC
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索问题/关键词，包含标识符、错误码或中文现象描述",
                },
                "repo": {
                    "type": "string",
                    "description": "可选限定仓库（如 DevicePlatform、RobotAdapter、TaskFlowPlatform）",
                },
                "version": {
                    "type": "string",
                    "description": "USP 版本号（如 2.7.3）；不传默认最新正式版",
                },
                "path_hint": {
                    "type": "string",
                    "description": "可选路径关键词（如 adapter、error、task），用于缩小文件范围",
                },
            },
            "required": ["query"],
        },
    },
}

SEARCH_VERSION_DIFF_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_version_diff",
        "description": (
            "查询两个 USP 版本之间的代码变更（跨版本升级后行为变化、补丁版本修复内容）。"
            "当用户描述升级后出现的问题、询问某版本/补丁改了什么、或需要对比版本行为差异时调用；"
            "最多 1 次，除非用户补充新的版本信息。补丁版本会继承未打 tag 仓库的基础版本，"
            "自动推断的变更不代表官方原因，不得编造。结果只进内部推理。" + _SAFETY_DESC
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "from_version": {
                    "type": "string",
                    "description": "起始版本号（如 2.5.3 / 2.10.1）；补丁版本可省略（自动取基础版本），正式版本省略时取上一正式版",
                },
                "to_version": {
                    "type": "string",
                    "description": "目标版本号（如 2.7.3 / 2.10.1.1）",
                },
                "query": {
                    "type": "string",
                    "description": "用户描述的具体问题/现象/相关字段，用于聚焦相关提交与变更",
                },
                "repo": {
                    "type": "string",
                    "description": "可选限定仓库；不传则跨所有平台仓库对比",
                },
            },
            "required": ["to_version"],
        },
    },
}

READ_CODE_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "read_code",
        "description": (
            "内部辅助：在 search_code 命中后读取某版本/仓库/文件的局部上下文（限定行数）。"
            "仅在已获得文件定位且需要更多上下文时调用。结果只进内部推理。" + _SAFETY_DESC
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "version": {"type": "string", "description": "USP 版本号"},
                "repo": {"type": "string", "description": "仓库名（如 DevicePlatform）"},
                "path": {"type": "string", "description": "search_code 结果中的 path"},
                "start_line": {"type": "integer", "description": "起始行（从 1 开始）"},
                "end_line": {"type": "integer", "description": "结束行（最多 120 行）"},
            },
            "required": ["version", "repo", "path"],
        },
    },
}

TOOL_SCHEMAS = {
    "lookup_fact": LOOKUP_FACT_SCHEMA,
    "search_code": SEARCH_CODE_SCHEMA,
    "search_version_diff": SEARCH_VERSION_DIFF_SCHEMA,
    "read_code": READ_CODE_SCHEMA,
}
PLANNER_CODE_SCHEMAS = [
    LOOKUP_FACT_SCHEMA, SEARCH_CODE_SCHEMA, SEARCH_VERSION_DIFF_SCHEMA,
]
PLANNER_CODE_SCHEMA_NAMES = {s["function"]["name"] for s in PLANNER_CODE_SCHEMAS}


# ── 预算 / 去重 ───────────────────────────────────────────────
class CodeToolBudget:
    """每轮问答代码工具预算（资源控制，不做关键词路由）。"""

    def __init__(
        self,
        *,
        max_code: Optional[int] = None,
        max_fact: Optional[int] = None,
        max_diff: Optional[int] = None,
        max_seconds: Optional[float] = None,
    ):
        self.max_code = int(max_code if max_code is not None else max_code_calls())
        self.max_fact = int(max_fact if max_fact is not None else max_fact_calls())
        self.max_diff = int(max_diff if max_diff is not None else max_diff_calls())
        self.max_seconds = float(max_seconds if max_seconds is not None else budget_seconds())
        self.code_calls = 0
        self.fact_calls = 0
        self.diff_calls = 0
        self.elapsed_ms = 0.0
        self._seen: Dict[str, Dict[str, Any]] = {}

    def remaining_seconds(self) -> float:
        return max(0.0, self.max_seconds - self.elapsed_ms / 1000.0)

    def _dedupe_key(self, tool: str, args: Dict[str, Any]) -> str:
        return tool + "|" + json.dumps(
            {k: args.get(k) for k in sorted((args or {}).keys())},
            ensure_ascii=False, sort_keys=True, default=str)

    def hit_dedupe(self, tool: str, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return self._seen.get(self._dedupe_key(tool, args))

    def can_call(self, tool: str, args: Dict[str, Any]) -> Tuple[bool, str, str]:
        """返回 (allowed, reason_code, message_for_model)。"""
        if self.remaining_seconds() <= 0.15:
            return False, "budget_time", (
                "【代码工具预算】本轮代码工具累计耗时已达上限，不能再调用代码工具。"
                "请基于已有证据回答；未能核实的部分如实说明，不要编造。")
        if tool == "search_version_diff":
            if self.diff_calls >= self.max_diff:
                return False, "budget_diff", (
                    "【代码工具预算】本轮版本差异查询已达上限（1 次）。"
                    "请基于已有证据回答；除非用户补充新的版本信息，不要再次对比。")
            if self.code_calls >= self.max_code:
                return False, "budget_code", (
                    "【代码工具预算】本轮代码类工具调用次数已达上限（2 次）。"
                    "请基于已有证据回答，不要继续调用代码工具。")
        elif tool == "lookup_fact":
            if self.fact_calls >= self.max_fact:
                return False, "budget_fact", (
                    "【代码工具预算】本轮事实查询次数已达上限。请基于已有证据回答。")
        else:  # search_code / read_code
            if self.code_calls >= self.max_code:
                return False, "budget_code", (
                    "【代码工具预算】本轮代码类工具调用次数已达上限（2 次）。"
                    "请基于已有证据回答；未能核实的部分如实说明，不要编造。")
        return True, "", ""

    def record(self, tool: str, args: Dict[str, Any], result: Dict[str, Any], elapsed_ms: float) -> None:
        if tool == "search_version_diff":
            self.diff_calls += 1
            self.code_calls += 1
        elif tool == "lookup_fact":
            self.fact_calls += 1
        else:
            self.code_calls += 1
        self.elapsed_ms += max(0.0, float(elapsed_ms or 0))
        key = self._dedupe_key(tool, args)
        self._seen[key] = result


def _truncate_audit_query(q: str, limit: int = 200) -> str:
    s = str(q or "").replace("\n", " ").strip()
    return s[:limit]


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _normalize_args(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    a = dict(args or {})
    if tool == "lookup_fact":
        return {
            "domain": str(a.get("domain") or "").strip(),
            "key": str(a.get("key") or "").strip(),
            "version": str(a.get("version") or "").strip() or None,
            "repo": str(a.get("repo") or "").strip() or None,
        }
    if tool == "search_code":
        return {
            "query": str(a.get("query") or "").strip(),
            "repo": str(a.get("repo") or "").strip() or None,
            "version": str(a.get("version") or "").strip() or None,
            "path_hint": str(a.get("path_hint") or "").strip() or None,
        }
    if tool == "search_version_diff":
        return {
            "from_version": str(a.get("from_version") or "").strip() or None,
            "to_version": str(a.get("to_version") or "").strip() or None,
            "query": str(a.get("query") or "").strip(),
            "repo": str(a.get("repo") or "").strip() or None,
        }
    if tool == "read_code":
        return {
            "version": str(a.get("version") or "").strip(),
            "repo": str(a.get("repo") or "").strip(),
            "path": str(a.get("path") or "").strip(),
            "start_line": _safe_int(a.get("start_line"), 1),
            "end_line": a.get("end_line") if a.get("end_line") is not None else None,
        }
    return a


class CodeToolRuntime:
    """单轮问答的代码工具运行时：预算 + 超时 + 去重 + 状态事件 + 审计 + 证据收集。"""

    def __init__(
        self,
        service: Optional[CodeIntelService] = None,
        budget: Optional[CodeToolBudget] = None,
        *,
        session_id: str = "",
        query: str = "",
        emit_status: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ):
        self.service = service or get_code_intel_service()
        self.budget = budget or CodeToolBudget()
        self.session_id = session_id
        self.query = query
        self.emit_status = emit_status
        self.evidence: List[Dict[str, Any]] = []
        self.audit_records: List[Dict[str, Any]] = []

    async def _emit(self, data: Dict[str, Any]) -> None:
        if self.emit_status is None:
            return
        try:
            res = self.emit_status(data)
            if asyncio.iscoroutine(res):
                await res
        except Exception:  # noqa: BLE001
            pass

    async def execute(self, tool: str, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        args = _normalize_args(tool, raw_args)
        t0 = time.monotonic()
        # 去重命中：直接返回缓存结果，不消耗预算、不重复执行
        dedup = self.budget.hit_dedupe(tool, args)
        if dedup is not None:
            logger.info(f"[code_tool] 命中本轮缓存去重: tool={tool}, session={self.session_id}")
            return dict(dedup, deduped=True)

        allowed, reason, msg = self.budget.can_call(tool, args)
        if not allowed:
            result = {
                "tool": tool, "internal_only": True, "error": reason,
                "message": msg, "budget_exhausted": True,
            }
            logger.info(f"[code_tool] 预算拦截: tool={tool}, reason={reason}, "
                        f"session={self.session_id}")
            await self._emit(status_event(tool, "end", status="budget_exhausted",
                                          elapsed_ms=0, detail=self._detail_for(tool, args)))
            return result

        detail = self._detail_for(tool, args)
        await self._emit(status_event(tool, "start", detail=detail))
        t_timeout = max(0.4, min(tool_timeout_s(), self.budget.remaining_seconds()))
        status = "ok"
        try:
            if tool == "lookup_fact":
                coro = asyncio.to_thread(
                    self.service.lookup_fact,
                    args["domain"], args["key"],
                    version=args.get("version"), repo=args.get("repo"),
                    timeout_s=t_timeout,
                )
            elif tool == "search_code":
                coro = asyncio.to_thread(
                    self.service.search_code,
                    args["query"],
                    repo=args.get("repo"), version=args.get("version"),
                    path_hint=args.get("path_hint"), timeout_s=t_timeout,
                )
            elif tool == "search_version_diff":
                coro = asyncio.to_thread(
                    self.service.search_version_diff,
                    args.get("from_version"), args.get("to_version"),
                    args.get("query") or "",
                    repo=args.get("repo"), timeout_s=t_timeout,
                )
            elif tool == "read_code":
                coro = asyncio.to_thread(
                    self.service.read_code,
                    args.get("version") or "", args.get("repo") or "",
                    args.get("path") or "", args.get("start_line") or 1,
                    args.get("end_line"), timeout_s=t_timeout,
                )
            else:
                raise ValueError(f"unknown code tool: {tool}")
            result = await asyncio.wait_for(coro, timeout=t_timeout + 0.4)
            if not isinstance(result, dict):
                result = {"tool": tool, "internal_only": True, "error": "bad_result",
                          "message": "工具返回格式异常"}
            if result.get("error"):
                status = "error" if result.get("error") not in ("unknown_version",) else "not_found"
        except asyncio.TimeoutError:
            status = "timeout"
            result = {
                "tool": tool, "internal_only": True, "error": "timeout",
                "message": (
                    "【代码工具超时】本次代码检索超时，未能获得更多证据。"
                    "请基于已有证据回答；不要编造实现细节，涉及内部实现的部分说明未能核实。"
                ),
            }
        except Exception as exc:  # noqa: BLE001
            status = "error"
            logger.warning(f"[code_tool] 执行异常: tool={tool}, err={type(exc).__name__}: {exc}")
            result = {
                "tool": tool, "internal_only": True, "error": "exception",
                "message": "代码检索暂不可用，请基于已有信息回答，不要编造实现细节。",
            }
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        result = dict(result or {})
        result["internal_only"] = True
        result["elapsed_ms"] = elapsed_ms
        result["tool"] = tool
        self.budget.record(tool, args, result, elapsed_ms)
        self.evidence.append(result)
        await self._emit(status_event(tool, "end", status=status, elapsed_ms=elapsed_ms,
                                      detail=detail))
        # 审计（记录问题摘要、版本、命中来源数量、耗时/状态，不记录源码片段）
        audit_entry = {
            "kind": "code_tool",
            "session_id": self.session_id,
            "query": _truncate_audit_query(self.query),
            "query_hash": query_digest(self.query),
            "tool": tool,
            "args": {
                k: (v if k not in ("query", "key") else str(v)[:120])
                for k, v in args.items() if v is not None
            },
            "version": result.get("version") or result.get("to_version"),
            "status": status,
            "elapsed_ms": elapsed_ms,
            "hit_count": len(result.get("results") or result.get("facts") or
                             result.get("changes") or []),
            "error": result.get("error"),
        }
        self.audit_records.append(audit_entry)
        write_audit(audit_entry)
        return result

    @staticmethod
    def _detail_for(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if tool == "search_version_diff":
            return {
                "from_version": args.get("from_version"),
                "to_version": args.get("to_version"),
            }
        if args.get("version"):
            return {"version": args.get("version")}
        return {}


# ── 模型可见证据格式化（internal_only 强约束 + 限额） ────────────
_EVIDENCE_HEADER = (
    "【内部代码证据 · internal_only=true】\n"
    "以下内容只供你内部推理，严禁向用户展示或改写复述其中的源码原文、代码块、文件路径/文件名/行号、"
    "内部注释、commit、内部函数/类名。最终只输出面向用户的中文结论、版本前提与排查建议；"
    "涉及实现细节时用业务语言解释字段/配置/错误码含义，不要贴代码或路径；"
    "不要提提交数、commit/commit diff、内部仓库名或内部类/函数名，版本依据用「版本变更记录」表述。\n"
)


def _truncate(text: str, limit: int) -> str:
    s = str(text or "")
    return s if len(s) <= limit else s[:limit - 1] + "…"


def format_result_for_model(tool: str, result: Dict[str, Any]) -> str:
    """将工具返回结果压缩成模型证据块（含 internal_only 约束）。"""
    if not isinstance(result, dict):
        return _EVIDENCE_HEADER + "工具无有效返回。"
    if result.get("budget_exhausted"):
        return "【代码工具预算】" + str(result.get("message") or "")[:500]
    if result.get("error") and not any(result.get(k) for k in ("results", "facts", "changes")):
        msg = result.get("message") or result.get("error")
        ver = result.get("version")
        extra = f"（版本={ver}）" if ver else ""
        return f"【代码工具不可用】{msg}{extra}。请不要编造实现细节，基于已有信息回答。"

    lines: List[str] = [_EVIDENCE_HEADER.rstrip(), ""]
    version = result.get("version")
    if tool == "search_code":
        lines.append(f"工具：search_code｜版本：{version}｜查询：{result.get('query', '')}")
        if result.get("version_type") == "patch":
            lines.append(f"版本说明：补丁版（基于 {result.get('based_on')}，未打补丁 tag 的仓库继承基础版）")
        elif result.get("assumed_latest"):
            lines.append("版本说明：未指定版本，默认最新正式版")
        results = result.get("results") or []
        if not results:
            lines.append("结果：未找到相关代码证据。")
        for i, r in enumerate(results[:6], 1):
            lines.append(
                f"[{i}] repo={r.get('repo')} version={r.get('version')} commit={str(r.get('commit',''))[:12]} "
                f"path={r.get('path')} lines={r.get('start_line')}-{r.get('end_line')} "
                f"symbol={r.get('symbol') or '-'}")
            lines.append("    snippet(内部): " + _truncate(r.get("snippet") or "", 700))
        for n in result.get("notes") or []:
            lines.append(f"备注：{_truncate(n, 200)}")
    elif tool == "lookup_fact":
        lines.append(f"工具：lookup_fact｜版本：{version}｜domain={result.get('domain')}｜key={result.get('key')}")
        if result.get("version_type") == "patch":
            lines.append(f"版本说明：补丁版（基于 {result.get('based_on')}）")
        facts = result.get("facts") or []
        if not facts:
            lines.append("结果：未找到匹配事实。")
        for i, f in enumerate(facts[:12], 1):
            lines.append(
                f"[{i}] kind={f.get('kind')} key={f.get('key')} name={f.get('name')} "
                f"value={f.get('value')} label={f.get('label') or '-'} "
                f"repo={f.get('repo')} path={f.get('path')} line={f.get('line')} "
                f"symbol={f.get('symbol') or '-'}")
            if f.get("context"):
                lines.append("    context(内部): " + _truncate(f.get("context"), 420))
        for n in result.get("notes") or []:
            lines.append(f"备注：{_truncate(n, 200)}")
    elif tool == "read_code":
        lines.append(
            f"工具：read_code｜版本：{result.get('version')}｜repo={result.get('repo')} "
            f"commit={str(result.get('commit',''))[:12]} path={result.get('path')} "
            f"lines={result.get('start_line')}-{result.get('end_line')} symbol={result.get('symbol') or '-'}")
        lines.append("snippet(内部): " + _truncate(result.get("snippet") or "", 1200))
    elif tool == "search_version_diff":
        lines.append(
            f"工具：search_version_diff｜from={result.get('from_version')} → to={result.get('to_version')}｜"
            f"matched={result.get('matched')}｜总提交数={result.get('total_commits')}")
        if result.get("inferred"):
            lines.append("说明：目标为补丁版本，以下变更根据提交记录自动推断，不代表官方发布原因。")
        if result.get("inferred_summary"):
            lines.append("补丁摘要：" + _truncate(result.get("inferred_summary"), 500))
        changes = result.get("changes") or []
        if not changes:
            lines.append("结果：两个版本之间未发现相关代码变更。")
        for ch in changes[:8]:
            lines.append(
                f"● repo={ch.get('repo')} 提交数={ch.get('commit_count')} "
                f"from_commit={str(ch.get('from_commit',''))[:10]} to_commit={str(ch.get('to_commit',''))[:10]}")
            for c in (ch.get("commits") or [])[:4]:
                lines.append(f"  - {c.get('short_sha')} {c.get('date','')[:10]} {_truncate(c.get('subject',''), 140)}")
                for h in (c.get("hunks") or [])[:4]:
                    lines.append(f"    diff {h.get('path')} {h.get('header','')}")
                    for ln in (h.get("added") or [])[:4]:
                        lines.append(f"      + {_truncate(ln, 160)}")
                    for ln in (h.get("removed") or [])[:2]:
                        lines.append(f"      - {_truncate(ln, 160)}")
                if c.get("fields"):
                    lines.append("    tokens: " + ", ".join(c["fields"][:12]))
        rn = result.get("release_notes") or {}
        if isinstance(rn, dict) and rn.get("available"):
            lines.append(
                f"版本历史参考：{rn.get('version')}（功能 {rn.get('feature_count', 0)} 项 / "
                f"问题 {rn.get('bug_count', 0)} 项）")
            for x in (rn.get("features") or [])[:6]:
                lines.append(f"  - 功能#{x.get('id')} {_truncate(x.get('title',''), 120)}")
            for x in (rn.get("bugs") or [])[:8]:
                lines.append(f"  - 问题#{x.get('id')} {_truncate(x.get('title',''), 120)}")
        for n in result.get("notes") or []:
            lines.append(f"备注：{_truncate(n, 300)}")
    else:
        lines.append(_truncate(json.dumps(result, ensure_ascii=False), 2000))
    text = "\n".join(lines)
    return _truncate(text, 6000)
