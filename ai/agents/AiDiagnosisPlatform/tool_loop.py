"""诊断工具循环运行器。

普通诊断路径只向模型暴露 ``search_kb``：LLM 可自主决定是否检索，
工具结果回填后继续生成回答。提单由 pipeline 的固定字段状态机负责，
本模块不负责提单意图、字段收集或草稿生成。

参考 Pi Agent 的 agent-loop 内循环：
  LLM 调用（带 tools）→ 有 tool_calls 就执行 → 结果回填 messages → 再调 LLM
  → 直到 LLM 输出纯文本（或达到安全上限）。
"""
import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from ai.core.logging import get_logger

# name 固定 "AI"（直挂 file handler）：logging.getLogger(__name__) 走 root
# propagate 链路，在 uvicorn reload worker 里丢日志（[tool_loop] 不进 ai.log）。
logger = get_logger()

# 工具循环安全上限：防止 LLM 无限调工具。
# 5 → 8：诊断循环需要「查资料→发现不相关→换角度再查→交叉验证」的深层推理，
# 5 轮限制会截断合法的多步检索链。8 轮足够容纳 3-4 次检索 + 追问 + 提单。
_MAX_ITERATIONS = 8


async def run_tool_loop_stream(
    llm,
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    tool_executors: Dict[str, Any],
    max_iterations: int = _MAX_ITERATIONS,
    thinking: Optional[bool] = None,
    emit_tool_status: bool = False,
    guard_fn=None,
):
    """工具循环的流式版本：yield {"event": "token", "data": "..."} 供前端实时渲染。

    内部逻辑与 run_tool_loop 完全一致，唯一区别是 LLM 的正文 token 直接
    yield 出去（工具调用轮无正文，不 yield）。最终用 StopAsyncIteration
    前 yield 一个 {"event": "done", "final_text": ..., "tool_results": [...]}。

    thinking: 透传给 LLM 的思考开关。提单收集等结构化任务传 False 可大幅
    降低首 token 等待（DeepSeek/中转站 Claude 均生效），诊断检索任务保持
    None（走 LLM 默认，深度推理）。

    调用方式：
      async for ev in run_tool_loop_stream(...):
          if ev["event"] == "token": 转发前端
          elif ev["event"] == "done": 取 final_text / tool_results
    """
    results: List[Dict[str, Any]] = []
    _empty_search_streak = 0
    _search_call_count = 0
    _code_called = False
    _code_budget_notified = False
    try:
        from ai.core.code_intel.tools import (
            ALL_CODE_TOOLS as _CODE_TOOLS,
            TOOL_LABEL_KEY as _TOOL_LABEL_KEYS,
            status_event as _status_event,
        )
    except Exception:  # noqa: BLE001
        _CODE_TOOLS, _TOOL_LABEL_KEYS, _status_event = (), {}, None

    def _tool_status(tool_name: str, phase: str, args: Optional[dict] = None,
                     status: Optional[str] = None, elapsed_ms: Optional[int] = None):
        if not emit_tool_status or _status_event is None:
            return None
        if tool_name not in _TOOL_LABEL_KEYS:
            return None
        detail: Dict[str, Any] = {}
        if tool_name == "search_version_diff":
            detail = {
                "from_version": (args or {}).get("from_version"),
                "to_version": (args or {}).get("to_version"),
            }
        elif (args or {}).get("version"):
            detail = {"version": (args or {}).get("version")}
        return {"event": "status", "data": _status_event(
            tool_name, phase, detail=detail, status=status, elapsed_ms=elapsed_ms)}

    # 消费器：外层把 run_tool_loop_stream 产出的 token 直接 yield 给前端。
    # 注意：token 不能等整轮结束再统一发——工具调用轮正文为空，但一轮包含
    # thinking + 工具执行，耗时 5-8 秒；若等轮结束才发，前端表现为「卡几秒
    # 突然一坨」（非流式）。这里 LLM 每产出一个 token 就立即转发。
    async def _llm_round(buffer_tokens: bool = False):
        """一轮 LLM 调用：yield token 事件（随到随发），最后 yield
        {"_final": True, "content": ..., "tool_calls": ...} 哨兵事件。

        buffer_tokens=True（已调用过代码工具时）：不即时下发 token，等整轮
        完成后由输出守卫检查/重写再下发，防止源码/路径/注释泄漏。

        async generator 不能带值 return（语法非法），所以用哨兵事件
        传回 (content, tool_calls)。

        流式铁律：token 到一批就 yield 一批，**绝不攒到列表等整轮流结束再回放**。
        攒缓冲 = 前端卡几秒后突然一坨（实测用户反馈「非流式」「先出一个字再卡」）。
        工具调用轮的正文（过渡语）也会显示——无法预知本轮是否调工具，
        抑制只能靠缓冲（破坏流式），所以过渡语照常流式，重复由工具结果的
        防复述提示（[不要复述] 注入）在下一轮消除。
        """
        stream_fn = getattr(llm, "stream_with_tools", None)
        if stream_fn is not None and callable(stream_fn):
            final_ev = None
            async for ev in stream_fn(messages=messages, tools=tools,
                                      max_tokens=1200, temperature=0.2,
                                      thinking=thinking):
                if ev.get("type") == "token" and ev.get("content"):
                    if not buffer_tokens:
                        yield {"event": "token", "data": ev["content"]}
                else:
                    final_ev = ev
            if final_ev is None:
                yield {"_final": True, "content": "", "tool_calls": [],
                       "reasoning": ""}
                return
            yield {"_final": True,
                   "content": final_ev.get("content") or "",
                   "tool_calls": final_ev.get("tool_calls") or [],
                   "reasoning": final_ev.get("reasoning_content") or ""}
            return
        resp = await llm.complete_with_tools(
            messages=messages, tools=tools, max_tokens=1200, temperature=0.2,
            thinking=thinking)
        content = resp.get("content") or ""
        if content and not buffer_tokens:
            yield {"event": "token", "data": content}
        yield {"_final": True, "content": content, "tool_calls": resp.get("tool_calls") or [],
               "reasoning": resp.get("reasoning") or ""}

    for _ in range(max_iterations):
        content = ""
        tool_calls = []
        reasoning = ""
        # 代码工具暴露的循环：所有轮次先缓冲 token，避免模型在首轮工具调用前
        # 被 prompt injection 诱导直接输出源码/路径而游标已流式发出。
        _buffer_tokens = bool(guard_fn)
        async for ev in _llm_round(buffer_tokens=_buffer_tokens):
            if ev.get("_final"):
                content = ev["content"]
                tool_calls = ev["tool_calls"]
                reasoning = ev.get("reasoning") or ""
            else:
                yield ev

        if not tool_calls:
            if guard_fn and _code_called:
                # 调用过代码工具：显示「正在整理结论…」，输出守卫检查/重写后再下发正文
                yield {"event": "status", "data": {
                    "stage": "organizing", "label_key": "status_organizing",
                    "label": "正在整理结论…"}}
                try:
                    _clean, _res = guard_fn(content or "")
                    if _clean is not None:
                        content = _clean
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[tool_loop] 输出守卫异常（降级安全话术）: {e}")
                    content = (
                        "这个问题涉及内部实现细节，不便展示源码、文件路径或内部注释。"
                        "可以告诉我具体现象，我从功能层面帮你分析。")
                for _i in range(0, len(content or ""), 500):
                    yield {"event": "token", "data": (content or "")[_i:_i + 500]}
            elif guard_fn and content:
                # 未调用代码工具（缓冲期间未下发）：按原样分块下发
                for _i in range(0, len(content or ""), 500):
                    yield {"event": "token", "data": content[_i:_i + 500]}
            yield {"event": "done", "final_text": content, "tool_results": results}
            return

        _assistant_msg = {
            "role": "assistant",
            "content": content or None,
            "tool_calls": [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"], ensure_ascii=False)},
                }
                for tc in tool_calls
            ],
        }
        # DeepSeek 协议：tools + 思考开启时，中间 assistant 的 reasoning_content
        # 必须回传给后续请求（否则官方文档声明返回 400）。空时不写字段，
        # 避免对额外字段敏感的中转后端出错。
        if reasoning:
            _assistant_msg["reasoning_content"] = reasoning
        messages.append(_assistant_msg)

        terminate = False
        unknown_tool = False
        for tc in tool_calls:
            name = tc["name"]
            executor = tool_executors.get(name)
            _t_tool = time.perf_counter()
            _start_ev = _tool_status(name, "start", tc.get("arguments") or {})
            if _start_ev is not None:
                yield _start_ev
            if executor is None:
                unknown_tool = True
                tool_result = {
                    "content": f"工具名无效：{name}。可用工具只有：{', '.join(tool_executors)}。请不要重试工具，直接用中文回答用户。",
                    "details": {"status": "error", "error": f"unknown tool {name}"},
                    "terminate": False,
                }
            else:
                try:
                    result = executor(tc["arguments"])
                    if asyncio.iscoroutine(result):
                        result = await result
                    tool_result = result
                except Exception as e:
                    logger.warning(f"[tool_loop] 工具 {name} 执行失败: {e}")
                    tool_result = {
                        "content": f"工具执行失败：{e}",
                        "details": {"status": "error", "error": str(e)},
                        "terminate": False,
                    }
            results.append({"name": name, "arguments": tc["arguments"], **tool_result})
            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": json.dumps(tool_result["content"], ensure_ascii=False),
            })
            if tool_result.get("terminate"):
                terminate = True

            _elapsed_ms = int((time.perf_counter() - _t_tool) * 1000)
            if name in _CODE_TOOLS:
                _code_called = True
            _details = tool_result.get("details") if isinstance(tool_result.get("details"), dict) else {}
            _end_status = "ok"
            if tool_result.get("terminate"):
                _end_status = "ok"
            elif _details.get("budget_exhausted"):
                _end_status = "budget_exhausted"
            elif _details.get("status") in ("error", "timeout", "not_found"):
                _end_status = "error"
            _end_ev = _tool_status(name, "end", tc.get("arguments") or {},
                                   status=_end_status, elapsed_ms=_elapsed_ms)
            if _end_ev is not None:
                yield _end_ev

            if name in _CODE_TOOLS and not _code_budget_notified:
                # 代码工具次数/累计耗时耗尽 → 自动移除剩余代码工具并要求基于已有证据收口
                _remain_s = _details.get("remaining_seconds")
                _remain_calls = _details.get("remaining_code_calls")
                _exhausted = bool(_details.get("budget_exhausted"))
                try:
                    if _remain_s is not None and float(_remain_s) <= 0.05:
                        _exhausted = True
                    if _remain_calls is not None and float(_remain_calls) <= 0:
                        _exhausted = True
                except (TypeError, ValueError):
                    pass
                if _exhausted:
                    _code_budget_notified = True
                    tools = [t for t in tools
                             if t.get("function", {}).get("name") not in _CODE_TOOLS]
                    messages.append({
                        "role": "system",
                        "content": "代码工具预算已用完（次数/累计耗时达到上限）。不要再调用代码工具，"
                                   "请基于已有证据直接回答用户；未能核实的内容如实说明，不要编造。",
                    })

            if name == "search_kb":
                _search_call_count += 1
                if "暂无匹配" in (tool_result.get("content") or ""):
                    _empty_search_streak += 1
                else:
                    _empty_search_streak = 0
            if _empty_search_streak >= 2 or _search_call_count >= 3:
                logger.warning(f"[tool_loop] 检索 {_search_call_count} 次（连续无结果 "
                               f"{_empty_search_streak} 次），移除所有工具，强制进入文本回答")
                # 仅允许诊断检索循环：达到上限后移除 search_kb，
                # 下一轮直接生成有界文本回答。
                tools = [tool for tool in tools
                         if tool.get("function", {}).get("name") != "search_kb"]
                messages.append({
                    "role": "system",
                    "content": "知识库检索已达上限（多次检索均无强相关结果，或结果相关度很低）。"
                               "不要再尝试检索。请基于已有检索结果 + 你的 AGV/AMR 领域知识给用户一个"
                               "**有界分析**：可能的通用原因和排查方向，"
                               "明确说明「这是通用分析，具体操作请以现场工程师确认为准」，"
                               "并可建议转工单。不要编造「手册里有XX步骤」这类具体指引，"
                               "也不要指引用户去某个页面/菜单查看——界面位置必须出自检索原文，"
                               "检索结果里没有提到的页面不要提。",
                })
                _empty_search_streak = 0

        if terminate:
            yield {"event": "done", "final_text": "", "tool_results": results}
            return

    logger.warning(f"[tool_loop] 达到最大迭代次数 {max_iterations}，强制结束")
    yield {"event": "done", "final_text": "", "tool_results": results}


async def run_tool_loop(
    llm,
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    tool_executors: Dict[str, Any],
    max_iterations: int = _MAX_ITERATIONS,
    on_token=None,
    thinking: Optional[bool] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """运行工具循环。

    messages: OpenAI 格式消息历史（含 system）。
    tools: 工具 schema 列表（给 LLM 看）。
    tool_executors: {tool_name: async callable(params) -> {content, details, terminate}}。
    on_token: 可选回调 async fn(token_str)——LLM 流式输出正文时逐 token 调用
      （用于前端实时渲染；非流式路径整段调用一次）。
    thinking: 透传给 LLM 的思考开关（None=LLM 默认；结构化任务传 False 提速）。

    返回 (final_text, tool_results)：
    - final_text: 最终回复文本（LLM 在工具结束后输出的正文）
    - tool_results: 历次工具执行结果列表（含 details，供调用方取 draft 等）

    异常策略：工具执行抛错 → 回填错误消息给 LLM，让它知道并继续；LLM 调用
    失败 → 向上抛（调用方处理超时降级）。
    """
    results: List[Dict[str, Any]] = []
    _empty_search_streak = 0  # 连续「知识库暂无匹配」次数——死磕保险
    _search_call_count = 0  # 检索总次数——即便结果非空但弱相关，也强制封顶

    async def _llm_round():
        """一轮 LLM 调用：优先流式（逐 token 回调），回退非流式。

        与 run_tool_loop_stream 同一策略：token 随到随回调 on_token，绝不缓冲。
        """
        stream_fn = getattr(llm, "stream_with_tools", None)
        if stream_fn is not None and callable(stream_fn):
            final_ev = None
            async for ev in stream_fn(messages=messages, tools=tools,
                                      max_tokens=1200, temperature=0.2,
                                      thinking=thinking):
                if ev.get("type") == "token" and ev.get("content"):
                    if on_token:
                        r = on_token(ev["content"])
                        if asyncio.iscoroutine(r):
                            await r
                else:
                    final_ev = ev
            if final_ev is None:
                return "", [], ""
            return (final_ev.get("content") or "", final_ev.get("tool_calls") or [],
                    final_ev.get("reasoning_content") or "")
        # 非流式回退
        resp = await llm.complete_with_tools(
            messages=messages, tools=tools, max_tokens=1200, temperature=0.2,
            thinking=thinking)
        content = resp.get("content") or ""
        if content and on_token:
            r = on_token(content)
            if asyncio.iscoroutine(r):
                await r
        return content, resp.get("tool_calls") or [], resp.get("reasoning") or ""

    for _ in range(max_iterations):
        content, tool_calls, reasoning = await _llm_round()

        if not tool_calls:
            # LLM 不再调工具：循环结束，返回正文
            return content, results

        # 记录 assistant 消息（含 tool_calls，保持 OpenAI 对话格式）
        _assistant_msg = {
            "role": "assistant",
            "content": content or None,
            "tool_calls": [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"], ensure_ascii=False)},
                }
                for tc in tool_calls
            ],
        }
        # DeepSeek 协议：tools + 思考开启时中间 assistant 的 reasoning_content
        # 必须回传（空时不写字段，避免对额外字段敏感的中转后端出错）
        if reasoning:
            _assistant_msg["reasoning_content"] = reasoning
        messages.append(_assistant_msg)

        # 逐个执行工具
        terminate = False
        unknown_tool = False
        for tc in tool_calls:
            name = tc["name"]
            executor = tool_executors.get(name)
            if executor is None:
                unknown_tool = True
                tool_result = {
                    "content": f"工具名无效：{name}。可用工具只有：{', '.join(tool_executors)}。请不要重试工具，直接用中文回答用户。",
                    "details": {"status": "error", "error": f"unknown tool {name}"},
                    "terminate": False,
                }
            else:
                try:
                    result = executor(tc["arguments"])
                    if asyncio.iscoroutine(result):
                        result = await result
                    tool_result = result
                except Exception as e:
                    logger.warning(f"[tool_loop] 工具 {name} 执行失败: {e}")
                    tool_result = {
                        "content": f"工具执行失败：{e}",
                        "details": {"status": "error", "error": str(e)},
                        "terminate": False,
                    }
            results.append({"name": name, "arguments": tc["arguments"], **tool_result})
            # 回填 tool 结果消息（OpenAI 格式）
            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": json.dumps(tool_result["content"], ensure_ascii=False),
            })
            if tool_result.get("terminate"):
                terminate = True

            # 死磕保险：连续 2 次「知识库暂无匹配」，或累计检索满 3 次（即便每次
            # 都有弱相关结果）→ 物理移除 search_kb 并明确指令。
            # 纯 prompt 约束「最多查 2-3 次」不同模型遵守程度不同：DeepSeek 大体
            # 会照做，但换成 Claude（中转站）后实测会无视这条约束、每轮换个说法
            # 继续查，8 轮打满仍未答复用户（final_text 为空，用户看到的是纯沉默）。
            # 只靠"暂无匹配"文本匹配防不住这种情况——弱相关结果永远不是空，所以
            # 额外用调用次数计数兜底，与具体模型是否守约束无关。
            if name == "search_kb":
                _search_call_count += 1
                if "暂无匹配" in (tool_result.get("content") or ""):
                    _empty_search_streak += 1
                else:
                    _empty_search_streak = 0  # 有命中就重置
            if _empty_search_streak >= 2 or _search_call_count >= 3:
                logger.warning(f"[tool_loop] 检索 {_search_call_count} 次（连续无结果 "
                               f"{_empty_search_streak} 次），移除所有工具，强制进入文本回答")
                # 仅允许诊断检索循环：达到上限后移除 search_kb，
                # 下一轮直接生成有界文本回答。
                tools = [tool for tool in tools
                         if tool.get("function", {}).get("name") != "search_kb"]
                messages.append({
                    "role": "system",
                    "content": "知识库检索已达上限（多次检索均无强相关结果，或结果相关度很低）。"
                               "不要再尝试检索。请基于已有检索结果 + 你的 AGV/AMR 领域知识给用户一个"
                               "**有界分析**：可能的通用原因和排查方向，"
                               "明确说明「这是通用分析，具体操作请以现场工程师确认为准」，"
                               "并可建议转工单。不要编造「手册里有XX步骤」这类具体指引，"
                               "也不要指引用户去某个页面/菜单查看——界面位置必须出自检索原文，"
                               "检索结果里没有提到的页面不要提。",
                })
                _empty_search_streak = 0  # 重置，防重复插入

        if terminate:
            # 工具要求终止（草稿已生成）：不再让 LLM 说收尾——收尾话术是
            # 固定文案，由调用方兜底（如「工单草稿已生成…」）。
            # 之前这里再调一次 LLM（thinking 开启 ~2s）纯属浪费。
            return "", results

        if unknown_tool:
            # Claude/中转站偶尔会返回自造的工具名（例如 mcp__local__search_kb）。
            # 继续把错误回填给模型会触发「纠正工具名→再次调用→再纠正」死循环。
            # 已经把错误说明回填，下一轮不再提供工具，强制模型输出最终答复。
            tools = []
            messages.append({
                "role": "system",
                "content": "检测到无效工具调用。现在禁止调用任何工具，请直接用中文回答用户原问题。"
                           "如果知识库结果不足，请给出基于 AGV/AMR 通用原理的有界分析，"
                           "明确说明具体操作以现场工程师确认为准。",
            })
            continue
    logger.warning(f"[tool_loop] 达到最大迭代次数 {max_iterations}，强制结束")
    return "", results
