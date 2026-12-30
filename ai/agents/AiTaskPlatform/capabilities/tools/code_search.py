"""优先复用诊断平台的版本化只读工具。没有共享模块的旧分支仍可用本地索引。"""
from __future__ import annotations

import re

from ai.core.logging import get_logger
from ..core.base import BaseCapability, CapabilityResult
from ...server_pull.redact import redact_text

logger = get_logger("TASK_AGENT")


def shared_tools():
    try:
        from ai.core.code_intel import tools
        return tools
    except ModuleNotFoundError as exc:
        if exc.name == "ai.core.code_intel":
            return None
        raise


def _summary(tool, result):
    """普通工具结果会进入待办与历史，不能携带源码、内部注释或路径。"""
    version = result.get("version") or result.get("to_version") or ""
    count = len(result.get("facts") or result.get("results") or result.get("changes") or [])
    label = version if re.fullmatch(r"v?\d+(?:\.\d+){1,4}", str(version)) else "未核实"
    detail = f"参考版本 {label}，命中 {count} 项。"
    if result.get("assumed_latest") or result.get("to_assumed_latest"):
        detail += "使用最新正式版，现场版本未知。"
    if tool == "search_version_diff":
        start = str(result.get("from_version") or "")
        if re.fullmatch(r"v?\d+(?:\.\d+){1,4}", start):
            detail += f"从 {start} 对比。"
        detail += "检索条件命中变更。" if result.get("matched") else "未确认相关变更。"
    if tool == "lookup_fact":
        # 规划器只接收非敏感的标量事实。内部原文仅供受保护的最终回答。
        for fact in (result.get("facts") or [])[:3]:
            value = fact.get("value")
            if (type(value) in (bool, int, float) and fact.get("key") == result.get("key")
                    and not redact_text(f"{fact.get('key')}={value}")[1]):
                detail += f" 精确匹配值={value}"
    return CapabilityResult(text=detail + " 仅作实现参考，不能证明现场执行或排除故障。",
                            meta={"count": count, "found": bool(count)})


async def _query_shared(tools, kwargs):
    params = kwargs.get("params") or {}
    tool = params.get("tool", "search_code")
    if tool not in tools.CODE_TOOL_NAMES or not tools.code_tools_ready():
        return CapabilityResult.failure("版本化检索不可用或查询方式不支持")
    context = kwargs.get("code_context")
    if context is None:
        context = {}
    runtime = context.get("runtime")
    if runtime is None:
        runtime = tools.CodeToolRuntime(session_id=str((kwargs.get("current_task") or {}).get("task_id", "")))
        context["runtime"] = runtime
    args = {k: params[k].strip() for k in ("version", "from_version", "to_version", "domain", "repo")
            if isinstance(params.get(k), str) and params[k].strip()}
    if kwargs.get("ticket_version"):
        args.setdefault("version", kwargs["ticket_version"])
    if tool == "search_version_diff" and not args.get("to_version"):
        return CapabilityResult.failure("版本对比需要明确目标版本")
    if any(not re.fullmatch(r"[\w.-]{1,80}", v) or redact_text(v)[1] for v in args.values()):
        return CapabilityResult.failure("版本或仓库参数不明确，未执行代码查询")
    key = "key" if tool == "lookup_fact" else "query"
    value = params.get(key) or (kwargs.get("query") if key == "query" else "")
    if not isinstance(value, str) or not value.strip():
        return CapabilityResult.failure("请提供要核实的字段或实现问题")
    args[key] = redact_text(value.strip().splitlines()[0])[0][:200]
    result = await runtime.execute(tool, args)
    if result.get("error"):
        return CapabilityResult.failure("未能核实该版本的实现，请保留待核条件")
    return _summary(tool, result)


def private_context(context):
    runtime = context.get("runtime")
    if not runtime or not runtime.evidence:
        return ""
    from ai.core.code_intel.tools import format_result_for_model
    return "\n".join(format_result_for_model(r["tool"], r) for r in runtime.evidence
                     if not r.get("error") and any(r.get(k) for k in ("results", "facts", "changes")))[:4800]


class CodeSearchCapability(BaseCapability):
    name = "code_search"
    description = (
        "核实代码实现。产品资料不足时用 params.tool=lookup_fact（key 字段或错误码）、"
        "search_code（query 实现问题）或 search_version_diff（from_version、to_version、query）。"
        "version 仅依据本单填写，不指定则参考最新正式版。实现和变更不证明现场根因。"
    )
    tags = ["code", "代码", "源码", "实现"]

    def is_available(self) -> bool:
        try:
            tools = shared_tools()
            if tools is not None:
                return tools.code_tools_ready()
            from ai.config import get_ai_config
            return bool((get_ai_config().code_skill_paths or "").strip())
        except Exception:
            return False

    async def run(self, **kwargs) -> CapabilityResult:
        try:
            tools = shared_tools()
            if tools is not None:
                return await _query_shared(tools, kwargs)
        except Exception as exc:
            logger.warning("版本化代码检索异常: %s", type(exc).__name__)
            return CapabilityResult.failure("版本化代码检索暂不可用")
        if (kwargs.get("params") or {}).get("tool") in ("search_version_diff", "lookup_fact"):
            return CapabilityResult.failure("当前环境没有版本化代码事实索引")
        query = (kwargs.get("params") or {}).get("query") or kwargs.get("query") or ""
        if not query:
            return CapabilityResult.failure("代码检索需要 query 参数")

        try:
            from ai.agents.AiTaskPlatform.code_skill.skill import get_code_skill
            skill = get_code_skill()
            skill.ensure_index()
            code_result = await skill.search(query)
            text = code_result.to_prompt_text()
            if not text or "未找到" in text:
                return CapabilityResult(text="（代码检索未找到相关实现）", meta={"found": False}, ok=True)
            return CapabilityResult(
                text=f"[本地索引，版本未经核实，不代表现场执行]\n{text}",
                meta={"found": True},
                ok=True,
            )
        except Exception as e:
            logger.warning("CodeSearchCapability 执行失败: %s", type(e).__name__)
            return CapabilityResult.failure("本地索引检索失败")
