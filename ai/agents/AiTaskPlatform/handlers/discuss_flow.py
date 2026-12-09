"""@U老师 讨论流程 — 从 pipeline.py 拆分出的 Mixin

含 AiTaskAgent 的 discuss 方法（保持 self.xxx 调用不变，仅拆分文件）。
discuss = 针对性：按 query 关键词触发日志/图片/代码/历史，组合讨论历史回复。
"""

import asyncio
import os
import time
from datetime import datetime
from pathlib import Path

from ai.core.logging import get_logger
from ai.agents.AiTaskPlatform.prompts import (
    DISCUSS_SYSTEM_PROMPT, DISCUSS_USER_TEMPLATE,
    select_system_prompt as _select_system_prompt,
)
# @# 跨工单引用解析/注入（模块顶层导入，避免运行时静默降级掩盖 import 错误）
from ai.agents.AiTaskPlatform.contexts import (
    build_task_ctx,
    extract_referenced_task_ids,
    format_referenced_tickets,
    format_quoted_comment_block,
    load_ticket_comment_rows,
    render_comment_lines,
)
from ai.agents.AiTaskPlatform.contexts.history_compact import fit_ticket_history
from ai.agents.AiTaskPlatform.tracing import nest_progress_todos

logger = get_logger("TASK_AGENT")


# USP 现场取证能力（SSH 只读）：选了现场环境才暴露给调度器
_USP_FORENSIC_CAPS = ("usp_log_window", "usp_vehicle_state", "usp_ray_status")


def _usp_forensics_rules(occurred_at: str = "") -> str:
    """选了现场环境时追加给调度器的取证规则。

    schema 只能约束 params 是对象，字段含义与何时用哪个能力写在这里与各能力 description 里。
    """
    now = datetime.now()
    wd = "一二三四五六日"[now.weekday()]
    known = f"已知故障发生时间：{occurred_at}。" if occurred_at else "尚未确定故障发生时间。"
    return (
        "\n【现场取证规则】已选 USP 现场环境，可 SSH 只读取证（usp_log_window / usp_vehicle_state / usp_ray_status）：\n"
        "- 用户描述某车/某任务在某个时间点前后出问题 → 派 usp_log_window，**有故障时间点时 params.at 必填（完整日期时间）；知道车号就填 vehicles（车号数组）**，"
        "不要只把时间和车号写进 goal。**没有车号也照样派**——不带车号就是取该时间窗的全部日志，"
        "不要因为缺车号就反问用户或放弃取证；已知故障发生时间时，**历史日志优先于实时快照**，先取日志。"
        "已有日志附件时优先 log_analyze。\n"
        "- 问「最后一条日志是什么时候的」「某服务/平台还在不在写日志」「服务挂了日志停在哪」这类**没有时间点**的问法 → 派 usp_log_window，"
        "**params.mode=latest**（看每个服务最新日志的最后一行与最后命中，不需要时间点、不需要车号）；"
        "sources 写对应服务：算法某服务写 algo:<服务名>（如 algo:DYNAMIC_MAP），其它平台写 mod:<模块名>。\n"
        "- 问「某个时间点有没有某种日志」（如心跳、某服务是否还在打日志）→ 派 usp_log_window，params.at=时间点，"
        "**params.keywords 填关键词**；结果会给出时间点前后最近一次命中的时间，据此回答，**不要自己从原文节选里数**。\n"
        "  「心跳」要按对象分开理解（已在真实日志里核实）：**车的心跳** = 车的状态上报，sources=base.mqtt，keywords=[\"/state]\"]，并带车号（形如 robot/2.0/EP/<车号>/state，约 1 条/秒/车）；**TMS 实例 / TASK-MANAGER 的心跳** = sources=algo:<服务名>，keywords=[\"ALIVE\"]（形如 TMS-<地图>-SERVICES-ALIVE、TASK-MANAGER-SERVICE-ALIVE）；**动态地图没有 ALIVE 行**，判断它在不在工作就看最新模式里它最后一行的时间；**不要把 update_robot_states / refreshRobotStates 当心跳**（平台内部每秒刷新，与某车无关）。\n"
        "- 车号、任务号、原子任务编号是定位问题的三个关键：有就分别填 vehicles / tasks（原子任务编号在各平台可能叫 taskNodeId、子任务号等，一律写进 tasks）；"
        "缺哪个都能查，只是结果会更宽，**不要因此反问用户**。\n"
        "- 问「现在」车是什么状态 → usp_vehicle_state，**不写 at**；问「当时」车态 → 同一能力，params.at 写那个时间点。\n"
        "- 问某个算法服务/actor（动态地图、TMS、任务管理…）是否还活着、正不正常、有没有反应，或怀疑服务挂了/规划无响应"
        " → **必须派 usp_ray_status**，哪怕问得很简短也不要判成 simple。三者互不依赖，需要时可并行。\n"
        "- **complexity 必须与 plan 一致**：只要要派任何取证能力，complexity 至少写 medium；"
        "写了 simple 程序会清空 plan，取证就不会发生。\n"
        "- **同一能力一轮只派一次**：多个车号/多个来源写进同一个 params 的数组，不要拆成多步。\n"
        f"- 时间一律用现场容器本地时间（CST）写成 YYYY-MM-DD HH:MM[:SS]，**必须带日期**。"
        f"当前时间 {now:%Y-%m-%d %H:%M}（周{wd}）；用户只说「昨晚」「刚才」时据此换算。**当前时间不是故障发生时间**：用户没说时间，就不要把当前时间填进 at；要看最新记录用 mode=latest。{known}\n"
        "- 时间点既不在材料里、也无法由当前时间推出，且是在排查某次故障 → 不要猜，设 ask_user=true 问清楚发生时间；"
        "只问「最新 / 最后一条 / 有没有心跳」这类问题不需要时间点，走 mode=latest 或 keywords。\n"
        "- 取证结果的「注意事项」（截断/未读/未覆盖来源/命中为0）必须如实带进结论；命中为 0 不等于没发生。\n"
    )


def _bind_runtime_logs(runtime_ctx: dict, log_paths, tmp_dirs=None, query: str = "", extra: str = "", prefer_map_id: str = "") -> None:
    """压缩包解出的每一份日志都进 log_paths，按问题选头文件。"""
    from ai.agents.AiTaskPlatform.log_analyzer.sub_agent import order_logs_for_analysis

    seen = set()
    merged: list[str] = []
    for p in list(runtime_ctx.get("log_paths") or []) + list(log_paths or []):
        if not p:
            continue
        try:
            k = os.path.normcase(os.path.abspath(p))
        except Exception:
            k = str(p)
        if k in seen:
            continue
        seen.add(k)
        merged.append(p)
    hint = " ".join(filter(None, [query, extra]))
    ordered = order_logs_for_analysis(merged, hint, prefer_map_id=prefer_map_id)
    if not ordered:
        return
    runtime_ctx["log_path"] = ordered[0]
    runtime_ctx["log_paths"] = ordered
    if tmp_dirs:
        runtime_ctx.setdefault("_tmp_dirs", []).extend(tmp_dirs)


async def _client_cancelled(is_cancelled) -> bool:
    """浏览器 AbortController 断开后，服务端应停止写评论、停止拉过程区。"""
    if not is_cancelled:
        return False
    try:
        res = is_cancelled()
        if asyncio.iscoroutine(res):
            res = await res
        return bool(res)
    except Exception:
        return False


async def _emit_discuss_hook(hook, payload) -> None:
    """调用可选 discuss 流式钩子（sync/async 均可）；失败不阻断主流程。"""
    if hook is None:
        return
    try:
        res = hook(payload)
        if asyncio.iscoroutine(res):
            await res
    except Exception as e:
        logger.warning(f"[discuss] 流式钩子失败: {type(e).__name__}: {e}")


# 澄清建议的稳定标记（P4）：追加"建议补充信息"时以该标记开头，
# 后续轮次检测到此标记即视为"已建议过一次"，不再重复建议（只建议一次）。
CLARIFY_SUGGEST_MARKER = "🔄 U老师已建议补充"


async def _append_round_supplements(task_id: str, runtime_ctx: dict | None, prompt: str) -> str:
    """把「插入本轮」邮箱 + 本轮已消费补充拼进最终回复 prompt。"""
    extra: list[str] = []
    try:
        from ai.agents.AiTaskPlatform.runtime.inject_mailbox import drain, format_block
        extra = await drain(task_id)
    except Exception as e:
        logger.warning(f"[discuss] inject drain 失败: {e}")
        return prompt
    bag: list[str] = []
    if runtime_ctx is not None:
        bag = list(runtime_ctx.get("round_supplements") or [])
        bag.extend(extra)
        runtime_ctx["round_supplements"] = bag
    else:
        bag = extra
    try:
        from ai.agents.AiTaskPlatform.runtime.inject_mailbox import format_block
        block = format_block(bag)
    except Exception:
        block = ""
    if not block:
        return prompt
    return f"{prompt}\n\n{block}"


# ── 附件记忆「大脑决策」分类 ─────────────────────────────────────────
# 只维护 attachment_analysis（已解读附件记忆）。每次 discuss 据此决定读哪些附件：
#   - 未解读（object_path 不在记忆）         → 必须读文件分析
#   - 已解读 + 图片                          → 不重读，直接用记忆摘要（截图结论稳定）
#   - 已解读 + 日志/其他文件                 → 摘要仅作历史参考，**不替代真实分析**；
#     用户可能告知"之前的分析是错的"，故日志始终可作为 log_analyze 资源，由 Supervisor
#     决定是否真实重读（复用缓存索引，只重跑推理不重建索引）。
def _classify_attachments(ctx):
    """按记忆 + 扩展名把 ctx.attachments 分为 new（需读）与 known（已解读，含可重读附件）。

    Returns:
        (new_atts, known_map, known_atts, kind_of)
          new_atts:  需要本次真正读文件分析的附件 dict 列表
          known_map: {object_path: {filename, kind, summary}} 已解读摘要（供大脑参考）
          known_atts:已解读附件的完整 dict 列表（kind=non-image 的可在需要重读时取用）
          kind_of:   {object_path: 'image'|'log'|'doc'|'other'}
    """
    memo = getattr(ctx, "attachment_analysis", None) or {}
    new_atts = []
    known_map = {}
    known_atts = []
    kind_of = {}
    for att in ctx.attachments or []:
        try:
            from ai.agents.AiTaskPlatform.attachments.utils import (
                normalize_attachment, attachment_kind,
            )
            att = normalize_attachment(att) or att
        except Exception:
            attachment_kind = None
        if not isinstance(att, dict):
            continue
        obj = att.get("object_path") or att.get("path") or att.get("url") or ""
        fname = att.get("filename") or att.get("name") or ""
        ext = attachment_kind(fname, obj) if attachment_kind else _attachment_kind(fname, obj)
        kind_of[obj] = ext
        mem = memo.get(obj) if obj and isinstance(memo, dict) else None
        if mem and mem.get("analyzed"):
            known_map[obj] = {
                "filename": fname,
                "kind": mem.get("kind") or ext,
                "summary": mem.get("summary", ""),
            }
            known_atts.append(att)
        else:
            new_atts.append(att)  # 未解读 → 本次必读
    return new_atts, known_map, known_atts, kind_of


def _attachment_kind(filename: str, path: str = "") -> str:
    """按扩展名粗略判断附件类型：image / log / doc / other。"""
    try:
        from ai.agents.AiTaskPlatform.attachments.utils import attachment_kind
        return attachment_kind(filename, path)
    except Exception:
        pass
    name = ((filename or path) or "").lower()
    for ext in (".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"):
        if name.endswith(ext):
            return "image"
    for ext in (".log", ".txt", ".csv"):
        if name.endswith(ext):
            return "log"
    for ext in (".docx", ".pdf", ".xlsx", ".md", ".xls", ".doc"):
        if name.endswith(ext):
            return "doc"
    return "log" if ("log" in name) else "other"


def _is_chat_record_name(name: str) -> bool:
    n = name or ""
    return "对话记录" in n or "chat_record" in n.lower()


def _attachment_inventory(ctx, kinds: dict, has_log_file: bool) -> str:
    """给调度 LLM / 回复用的附件实情，避免把对话记录.md 当成现场日志。"""
    rows = []
    for att in ctx.attachments or []:
        if not isinstance(att, dict):
            rows.append(f"- {att}")
            continue
        fname = att.get("filename") or att.get("name") or att.get("object_path") or "未命名"
        obj = att.get("object_path") or att.get("path") or ""
        kind = kinds.get(obj) or _attachment_kind(fname, obj)
        extra = "（摇人吧转工单的聊天记录，不是车端/服务端日志）" if _is_chat_record_name(fname) else ""
        rows.append(f"- [{kind}] {fname}{extra}")
    if not rows:
        return "工单附件清单：空（没有可下载的文件）"
    head = f"工单附件清单（共 {len(rows)} 个，已从存储读到）：\n" + "\n".join(rows)
    if has_log_file:
        return head + "\n其中含可分析的日志文件，应派 log_analyze。"
    return head + "\n没有 .log/.zip 等现场日志，不能做日志逐行分析；有文档则应派 attachment_parse 读内容。"


def _log_site_facts(project_id: str) -> str:
    """车型与调度版本。读不到就空着，不阻断讨论。"""
    if not (project_id or "").strip():
        return ""
    try:
        from ai.agents.AiTaskPlatform.capabilities.tools.project_info import site_facts_for_log
        return site_facts_for_log(project_id)
    except Exception as exc:
        logger.warning(f"[discuss] 现场档案读取失败: {type(exc).__name__}")
        return ""


def _span_tree(trace_bus):
    if trace_bus is None:
        return None
    try:
        return trace_bus.tree()
    except Exception:
        return None


def _build_progress_emitter(task_id, run_id, live_todo: dict, trace_bus=None):
    """构造 Supervisor 单项进度回调：累积 live_todo 并广播 ai.progress 到后端 WS。

    让前端在执行过程中实时看到"正在做哪一步 / 已完成哪步"。
    """
    def emitter(payload: dict) -> None:
        tid = payload.get("id")
        if tid is not None:
            live_todo[tid] = payload
        # 事件封套 phase 固定为 running：只要 Supervisor 还在派发能力（>0 项尚未收尾），
        # 前端就应保持「正在排查执行」的进行中状态（头部转圈 + 文案）。
        # 单项完成的 done 只体现在该 todo 项自身的 phase/status（图标 ✅），
        # 而**不是**整场执行完成——否则第一项一完成，头部就跳到"排查执行完成"，
        # 但剩下的项还在 ⏳，造成「完成了却还在转」的自相矛盾困惑。
        # 整场收尾的 done 由 _broadcast_ai_progress_await(..., "done") 单独发送。
        phase = "running"
        _broadcast_ai_progress(
            task_id, run_id,
            todos=nest_progress_todos(list(live_todo.values()), span_tree=_span_tree(trace_bus)),
            phase=phase,
        )
    return emitter


def _broadcast_ai_progress(task_id, run_id, todos, phase: str) -> None:
    """跨进程通知后端把 AI 执行进度广播进该工单的 WS 房间（best-effort 不阻塞主流程）。"""
    try:
        from ai.agents.AiTaskPlatform.contexts import notify_backend_ai_progress
        notify_backend_ai_progress(task_id, run_id, todos, phase)
    except Exception as e:
        logger.warning(f"[discuss] ai.progress 广播失败 phase={phase} task={task_id}: {e}")


async def _broadcast_ai_progress_await(task_id, run_id, todos, phase: str) -> None:
    """整体阶段的确定性广播（await 等待发出后返回），用于收尾 done 信号。

    相比 best-effort 的火花线程，这里保证 done 一定送达后端，前端据此收起执行过程。
    """
    try:
        from ai.agents.AiTaskPlatform.contexts import notify_backend_ai_progress_await
        await notify_backend_ai_progress_await(task_id, run_id, todos, phase)
    except Exception as e:
        logger.warning(f"[discuss] ai.progress 收尾广播失败 phase={phase} task={task_id}: {e}")


class DiscussFlow:
    # ============================================================
    # discuss — @U老师 讨论回复
    # ============================================================

    async def discuss(
        self,
        task_id: str,
        query: str,
        context: dict,
        username: str = "",
        is_cancelled=None,
        on_token=None,
        on_rewrite=None,
    ) -> dict:
        """@U老师 讨论入口：登记运行（同工单同问题去重）后执行。

        去重覆盖双击、主动模式重复触发、多标签页 / 两个用户同时提交：第二个请求
        不另起一遍排查、不重复写评论，直接说明结果会回复在同一工单。
        运行状态由 runtime/run_registry 统一维护，异常路径也会标记 failed。
        """
        from ai.agents.AiTaskPlatform.runtime import run_registry

        t0 = time.perf_counter()
        run, dup = run_registry.begin(
            ticket_id=task_id, question=query or "", kind="discuss",
        )
        if dup is not None:
            logger.info(
                f"[discuss] 重复提交，复用在跑运行 task={task_id} run={dup.run_id}"
            )
            return {
                "task_id": task_id,
                "reply": "这个问题我已经在排查了，结果会直接回复在这个工单里，不用重复 @我。",
                "comment_id": None,
                "reasoning_trace": {"duplicate_of": dup.run_id},
                "_trace": self._pop_trace(),
                "_total_ms": round((time.perf_counter() - t0) * 1000),
            }
        run_registry.set_current(run)
        try:
            result = await self._discuss_impl(
                task_id=task_id,
                query=query,
                context=context,
                username=username,
                is_cancelled=is_cancelled,
                on_token=on_token,
                on_rewrite=on_rewrite,
                run=run,
            )
        except asyncio.CancelledError:
            # 取消入口（/task/cancel）或客户端断开：与失败区分，便于统计与重试判断
            run_registry.finish(run.run_id, run_registry.STATUS_CANCELLED)
            raise
        except Exception:
            run_registry.finish(run.run_id, run_registry.STATUS_FAILED)
            raise
        run_registry.finish(run.run_id, run_registry.STATUS_DONE)
        return result

    async def _discuss_impl(
        self,
        task_id: str,
        query: str,
        context: dict,
        username: str = "",
        is_cancelled=None,
        on_token=None,
        on_rewrite=None,
        run=None,
    ) -> dict:
        """@U老师 讨论：基于讨论历史 + 工单上下文 + 按需附件/历史工单 回复。

        Supervisor 派发能力时的实时进度会通过后端 WS 广播 ai.progress，前端动态
        展示执行过程；最终回复只写纯粹答复（不含过程块）。

        on_token / on_rewrite：可选回调（sync 或 async）。流式出字时逐 token 调用
        on_token；澄清附录等追加正文后调用 on_rewrite(完整正文)。
        """
        t0 = time.perf_counter()
        self._pop_trace()
        await self._ensure_clients()

        # 0. 用户画像注入（诊断 Agent 复用）
        user_profile_block = ""
        if username:
            try:
                from ai.core.user_profile import resolve_user_profile, format_user_profile_block
                profile = await resolve_user_profile(username)
                user_profile_block = format_user_profile_block(profile)
            except Exception as e:
                logger.warning(f"[discuss] 用户画像解析失败(降级无画像): user={username}, err={e}")

        # 1. 工单上下文
        ctx = await self._load_task_context(task_id)

        # 1b. @# 跨工单引用（L2 注入）：解析用户 query 里 @#编号 引用的历史工单，
        #     预加载其上下文（基本信息 + diagnosis + solution + 讨论评论），
        #     作为"新加入的上下文"注入 prompt。预加载路径（Q3c=B）：不走 Supervisor。
        referenced_tickets = ""
        if query:
            try:
                _ref_ids = extract_referenced_task_ids(query)
                if _ref_ids:
                    referenced_tickets = format_referenced_tickets(_ref_ids)
                    self._add_trace(
                        self.NODE_DISCUSS, "ok",
                        output={"ticket_ref": _ref_ids},
                    )
            except Exception as _ref_e:
                logger.warning(f"[discuss] @# 引用工单注入失败: {_ref_e}")
                referenced_tickets = ""

        # 2. 本工单讨论史：从评论表按时间整段读取原文。未到窗口不压缩。
        comment_lines: list[str] = []
        try:
            comment_lines = render_comment_lines(load_ticket_comment_rows(task_id))
        except Exception as _hist_e:
            logger.warning(f"[discuss] 读取工单讨论史失败: {_hist_e}")
        recent = context.get("recent_comments", []) if context else []
        if not comment_lines:
            comment_lines = render_comment_lines(recent if isinstance(recent, list) else [])
        discussion_history = "\n".join(comment_lines) if comment_lines else "（暂无讨论）"
        discussion_lines = comment_lines

        # 2.1 工单 Agent 状态：把较早的讨论折叠成结构化状态，prompt 里只留最近 N 条原文。
        #     开关关时 comment_lines 完全不动，行为与改造前逐字一致。
        #     读状态/渲染失败一律回退全量原文（状态丢了不致命，原文还在）。
        state_block = ""
        _as_on = False
        _all_comments = len(comment_lines)
        try:
            from ai.config import (
                agent_state_enabled as _as_on_fn,
                agent_state_raw_window as _as_window,
            )
            _as_on = bool(_as_on_fn())
            if _as_on:
                from ai.agents.AiTaskPlatform.contexts.agent_state import (
                    load_state as _load_state,
                    render_state_block as _render_state,
                )
                block = _render_state(_load_state(task_id).get("state"))
                if block:
                    _window = max(0, int(_as_window() or 0))
                    _kept = comment_lines[-_window:] if _window else []
                    # 全部算完才改写：否则中途抛错会「原文被裁了、状态又没上」，反而更差。
                    state_block = block
                    comment_lines = _kept
                    discussion_lines = _kept
                    discussion_history = (
                        "\n".join(_kept) if _kept else "（更早的讨论已并入上方状态）"
                    )
        except Exception as _st_e:
            logger.warning(f"[discuss] 读取工单状态失败，回退全量原文: {_st_e}")
            state_block = ""

        # 分层结果打一行日志：这是「状态到底有没有生效」最直接的观测点。
        # 不带正文（正文另外由 dump 开关控制），所以可以常开、好 grep。
        if not _as_on:
            logger.info(
                f"[discuss] 上下文分层 task={task_id} 开关=关 原文=全量{_all_comments}条"
            )
        elif state_block:
            logger.info(
                f"[discuss] 上下文分层 task={task_id} 开关=开 状态=有({len(state_block)}字) "
                f"原文=最近{len(comment_lines)}/{_all_comments}条"
            )
        else:
            logger.info(
                f"[discuss] 上下文分层 task={task_id} 开关=开 状态=空"
                f"（本单还没折叠过历史）原文=全量{_all_comments}条"
            )
        if state_block:
            try:
                from ai.config import agent_state_debug_dump as _dump
                if _dump():
                    logger.info(f"[discuss] 状态块原文 task={task_id}:\n{state_block}")
            except Exception:
                pass

        # 2b. 讨论区「引用这句话」：用户引用某条评论后再 @U老师。
        #     与 @# 同款预加载，单独成段，避免淹没在最近 10 条历史里。
        quoted_comment = ""
        try:
            from ai.config import discuss_quoted_context_k as _qk
            quoted_comment = format_quoted_comment_block(context or {}, k=_qk())
        except Exception as _q_e:
            logger.warning(f"[discuss] 引用评论注入失败: {_q_e}")
            quoted_comment = ""

        # 2c. 长期记忆：用户明确「记住 XX」则写入；召回注入 prompt（失败不阻断）。
        memory_block = ""
        saved_memory = ""
        try:
            from ai.agents.AiTaskPlatform.memory import prepare_discuss_memory
            memory_block, saved_memory = await prepare_discuss_memory(query or "", task_id)
        except Exception as _m_e:
            logger.warning(f"[discuss] 长期记忆准备失败: {_m_e}")

        # 3. Supervisor 自主调度能力（方案甲全量收敛：图片/日志/代码/历史都由调度 LLM 决定）
        #    替代原先 3a/3b/3c/3d 写死的关键词触发。
        from ai.agents.AiTaskPlatform.capabilities import Supervisor, CapabilityRegistry
        from ai.agents.AiTaskPlatform.contexts import build_img_ctx

        facultative = ""
        reasoning_trace = {}  # 透明化 planning（G6）：记录 Supervisor 的调度 plan/todo
        progress_done_payload = None  # (run_id, todos)，评论落库后再广播 done
        # 澄清闭环（P4）：当 Supervisor 判定需向用户确认关键信息且无子任务可派时为 True
        is_clarify = False
        clarify_questions: list[str] = []
        available_caps = CapabilityRegistry.list_available()  # 含 log_analyze（本版全量收敛）

        # 3.0 附件记忆「大脑决策」：区分本次需新读的附件与历史已解读摘要
        new_atts, known_map, known_atts, kind_of = _classify_attachments(ctx)

        # 运行时上下文（供能力取资源；attachments 默认只给"本次需新读"的附件）
        # user_query：用户本轮原话；勿用 key=query，避免 Supervisor 用它覆盖 step.goal
        runtime_ctx = {
            "attachments": new_atts,          # 默认只读新附件（能力据此分析）
            "all_attachments": ctx.attachments or [],   # 全量（需要时扩展）
            "attachment_memory": known_map,   # 已解读附件的摘要（能力/LLM 参考，不必重读）
            "retriever": self._retriever,
            "user_query": (query or "").strip(),
            # 当前工单上下文（供 ticket_ref 在"无 @#编号、需大脑按需检索相似工单"时作检索基准）
            "current_task": {
                "task_id": getattr(ctx, "task_id", "") or task_id,
                "title": ctx.title or "",
                "description": ctx.description or "",
                "problem_summary": ctx.problem_summary or "",
                "fault_code": ctx.fault_code or "",
                "robot_type": ctx.robot_type or "",
                "project_id": getattr(ctx, "project_id", "") or "",
            },
            # 日志分析用的完整工单上下文：描述、讨论原文、附件摘要、现场车型与调度版本。
            "task_context": build_task_ctx(
                ctx,
                discussion="\n".join(comment_lines),
                attachment_summaries=[
                    f"{rec.get('filename') or obj}: {rec.get('summary') or ''}"
                    for obj, rec in known_map.items()
                    if isinstance(rec, dict)
                ],
                project_facts=_log_site_facts(getattr(ctx, "project_id", "") or ""),
            ),
            "is_cancelled": is_cancelled,
            "round_supplements": [],
        }
        try:
            from ai.agents.AiTaskPlatform.tracing import TraceBus
            runtime_ctx["trace_bus"] = TraceBus()
        except Exception:
            pass
        # @# 确定性引用已在本函数入口预加载注入（Q3c=B 主路径）→ 让大脑不再派发 ticket_ref，
        # 避免对同一个 @#编号 重复注入。只有当入口 query 没有顶层 @#（没有预加载）时，
        # 才保留 ticket_ref 给大脑"按需检索相似工单"（形态 C 大脑决策版）。
        if referenced_tickets:
            available_caps = [c for c in available_caps if c != "ticket_ref"]
        # memory_store 由入口触发词确定性写入，不让 Supervisor 自行抽取
        available_caps = [c for c in available_caps if c != "memory_store"]
        if ctx.attachments:
            runtime_ctx["img_ctx"] = build_img_ctx(ctx)
            try:
                log_paths, _tmp_dirs = self._extract_log_paths(ctx.attachments, task_id)
                if log_paths:
                    _bind_runtime_logs(
                        runtime_ctx, log_paths, _tmp_dirs,
                        query=query or "",
                        extra=" ".join(filter(None, [ctx.title or "", ctx.description or "", ctx.problem_summary or ""])),
                    )
                    logger.info(
                        f"[discuss] 解析到 {len(runtime_ctx.get('log_paths') or log_paths)} 个日志文件 "
                        f"first={Path(runtime_ctx['log_path']).name}"
                    )
            except Exception:
                log_paths, _tmp_dirs = [], []
            runtime_ctx.setdefault("_tmp_dirs", _tmp_dirs)

        # 3.0a 解析选中的可达 USP 环境（实际拉取放到过程区启动后，便于前端看见进度）
        usp_env_id = None
        try:
            raw_env = (context or {}).get("usp_env_id")
            if raw_env is not None and str(raw_env).strip() != "":
                usp_env_id = int(raw_env)
        except (TypeError, ValueError):
            usp_env_id = None

        if usp_env_id is not None:
            # 取证能力专用键；不提前注入 usp_env_id（log_analyze 看到它会对上传包做 SSH 补拉）
            runtime_ctx["usp_ssh_env_id"] = usp_env_id

        # 3.0b 大脑重读决策（确定性走廊 + 记忆）：
        #   - 新增附件必读（记忆判断，already in new_atts）
        #   - 历史图片：不重读（解读结论相对稳定，用摘要即可，除非用户明确要重看）
        #   - 历史日志/文档：**摘要只是历史参考，不能替代真实分析**。用户可能告诉 AI
        #     "之前的分析是错的"，故日志要始终可作为 log_analyze 资源（是否真正分析由
        #     Supervisor 决定）；用户明确提到日志/分析时无条件纳入重读。
        from ai.agents.AiTaskPlatform.retrieval import rules as _rules
        analyzed_atts = list(runtime_ctx["attachments"])  # 已计划要读的（当前=new_atts）
        # 把历史已解读的日志/文档始终纳入分析资源（供 Supervisor 决定是否真实重读）
        for att in known_atts:
            obj2 = att.get("object_path") or att.get("path") or att.get("url") or ""
            if kind_of.get(obj2) in ("log", "doc", "other"):
                analyzed_atts.append(att)
        if analyzed_atts:
            runtime_ctx["attachments"] = analyzed_atts
            try:
                lpaths, _td = self._extract_log_paths(analyzed_atts, task_id)
                if lpaths:
                    _bind_runtime_logs(
                        runtime_ctx, lpaths, _td,
                        query=query or "",
                        extra=" ".join(filter(None, [ctx.title or "", ctx.description or "", ctx.problem_summary or ""])),
                    )
            except Exception:
                pass
        # 用户在质疑此前的结论时，强制重读日志并让 Supervisor 重走 log_analyze
        # （复用缓存索引，只重跑推理，不重建索引）。
        #
        # 判据用**并集**：意图分类的语义判断（_llm_challenge，下面 3.2b 的 Router 填）
        # + 关键词兜底。
        # - 语义判断能接住关键词表接不住的换说法（"你这结论站不住"），这是原来缺的；
        # - 关键词表**故意保留**作为兜底：分类失败/低置信时 _llm_challenge 是 None，
        #   而「用户在质疑就必须真重跑」是产品承诺，不能因为一次分类抖动就失守。
        #
        # ⚠️ _llm_challenge 初始化必须在**这里**（Router 在下面 3.2b 赋值）。
        #    _ask_reanalyze_log 在 Router 之后计算，确保语义判断生效。
        _llm_challenge: bool | None = None
        _kw_reanalyze = bool(
            query
            and any(kw in query for kw in ("重新分析", "再分析", "重新看", "再看一下", "分析是错的", "分析错了", "不对吧", "之前分析", "重新查"))
        )

        # 3.1 构造给调度 LLM 看的能力描述清单（只把"当前可用的、有意义的"交给它）
        #   - 确定性程序护栏：能力所需资源缺失时直接从可用清单剔除，避免 LLM 派发必然失败的能力
        #     （如工单没有日志 → 不提供 log_analyze；没有非图片附件 → 不提供 attachment_parse）。
        _cap_att = runtime_ctx.get("attachments") or []
        _cap_all = ctx.attachments or []
        _kinds = set(kind_of.values())
        _has_log = bool(runtime_ctx.get("log_path")) or bool(usp_env_id)
        _has_image = "image" in _kinds
        _has_non_image = bool(_kinds & {"log", "doc", "other"})
        # 附件的 object_path 集合（供 image_analyze 判断是否有可分析的图片）
        _img_paths = [a for a in _cap_all if kind_of.get(a.get("object_path") or a.get("path") or "") == "image"]

        _RESOURCE_GUARD = {
            "log_analyze": _has_log,                       # 需日志路径
            "attachment_parse": _has_non_image,            # 需非图片附件（日志/文档）
            "image_analyze": bool(_has_image or _img_paths),  # 需图片附件
            "project_info": bool(getattr(ctx, "project_id", "")),  # 需工单关联项目
            **{c: usp_env_id is not None for c in _USP_FORENSIC_CAPS},  # 需选中现场环境才能 SSH 取证
        }
        available_caps = [
            c for c in available_caps
            if _RESOURCE_GUARD.get(c, True)  # 未在守卫表内的能力（历史/代码/排查树等）视为可用
        ]
        if available_caps != CapabilityRegistry.list_available():
            removed = [c for c in CapabilityRegistry.list_available() if c not in available_caps]
            att_names = []
            for a in (ctx.attachments or []):
                if isinstance(a, dict):
                    att_names.append(a.get("filename") or a.get("object_path") or "")
                else:
                    att_names.append(str(a)[:80])
            logger.info(
                f"[discuss] 按资源剔除不可用能力: {removed}（可用: {available_caps}）"
                f" attachments={att_names[:8]} kinds={sorted(_kinds)} log_path={bool(runtime_ctx.get('log_path'))}"
            )

        # 需求工单不派取证能力：先判工单性质（正文明确是需求且无故障词时纠正提单类型）
        from ai.agents.AiTaskPlatform.troubleshoot.resolver import classify_kind as _classify_kind
        _ticket_kind, _ticket_kind_reason = _classify_kind(
            getattr(ctx, "task_type", "") or "", ctx.title or "", ctx.description or "",
        )
        if _ticket_kind == "feature":
            _forensic_like = ("log_analyze",) + _USP_FORENSIC_CAPS
            _removed_for_feature = [c for c in available_caps if c in _forensic_like]
            if _removed_for_feature:
                available_caps = [c for c in available_caps if c not in _forensic_like]
                logger.info(
                    f"[discuss] 需求工单（{_ticket_kind_reason}），剔除取证能力: {_removed_for_feature}"
                )

        cap_hint = ", ".join(available_caps) or "（无可用能力）"
        has_att = bool(ctx.attachments)
        has_logs = bool(runtime_ctx.get("log_path"))

        # 已解读摘要的简述（让大脑知道历史结论，不必重读；日志可再读）
        known_lines = []
        for obj, rec in known_map.items():
            kind_label = {"image": "图片", "log": "日志", "doc": "文档"}.get(rec.get("kind"), rec.get("kind"))
            known_lines.append(f"- [{kind_label}] {rec.get('filename') or obj}: {rec.get('summary') or '（已分析）'}")
        known_txt = "\n".join(known_lines) if known_lines else "（无）"
        new_lines = []
        for att in new_atts:
            obj = att.get("object_path") or att.get("path") or ""
            fname = att.get("filename") or att.get("name") or ""
            new_lines.append(f"- {kind_of.get(obj, 'other')}: {fname or obj}")
        new_txt = "\n".join(new_lines) if new_lines else "（无）"
        att_inventory = _attachment_inventory(ctx, kind_of, bool(runtime_ctx.get("log_path")))

        project_catalog = ""
        project_roles = ""
        _pid = getattr(ctx, "project_id", "") or ""
        _pname = getattr(ctx, "project_name", "") or ""
        if _pid or _pname:
            try:
                from ai.agents.AiTaskPlatform.capabilities.tools.project_info import safe_catalog
                if _pid:
                    project_catalog = safe_catalog(_pid)
            except Exception as _pi_e:
                logger.warning(f"[discuss] 项目信息目录失败: {_pi_e}")
            try:
                from ai.agents.AiTaskPlatform.contexts import format_project_roles
                project_roles = format_project_roles(_pid, _pname)
            except Exception as _pr_e:
                logger.warning(f"[discuss] 项目主数据角色失败: {_pr_e}")
        if not project_catalog:
            project_catalog = "（工单未关联项目，或该项目还没有可引用的现场信息）"
        if not project_roles:
            project_roles = "（工单未关联项目，或项目表无对接人/经理/销售等角色）"

        # 问对接人等：确定性短路——用 project 表主数据作答，禁止再派 project_info（档案会盖掉权威字段）
        from ai.agents.AiTaskPlatform.contexts import asks_project_role
        _role_q = asks_project_role(query or "")
        if _role_q:
            available_caps = [c for c in available_caps if c != "project_info"]
            cap_hint = ", ".join(available_caps) or "（无可用能力）"
            facultative = (
                f"{project_roles}\n"
                "（以上为项目主数据，与讨论区 @ 置顶同源；直接据此回答对接人/经理/销售。"
                "不要用现场档案「项目人员」组，也不要用讨论历史里档案说法覆盖。）"
            )
            logger.info(f"[discuss] 角色问句短路，跳过 project_info task={task_id}")

        async def _fit_history(extra: str = "", *, for_plan: bool = False) -> tuple[str, str]:
            parts = [
                ctx.title or "",
                query or "",
                quoted_comment or "",
                memory_block or "",
                referenced_tickets or "",
                user_profile_block or "",
                extra or "",
            ]
            if for_plan:
                parts.extend([att_inventory, known_txt, new_txt, project_roles, project_catalog])
            desc, disc = await fit_ticket_history(
                description=ctx.description or "",
                comment_lines=comment_lines,
                fixed_text="\n".join(parts),
                llm_client=self._llm_client,
            )
            if state_block:
                # 状态在前、原文在后：状态是较早讨论的结论层，原文是最近的逐字记录。
                disc = f"{state_block}\n## 最近讨论（原文）\n{disc}"
            return desc, disc

        # 3.2b LLM 意图路由（提前到 _fit_history 之前）：
        #      先做意图分类，pure_chat 直接跳过 _fit_history(for_plan=True) 的 LLM 压缩调用，
        #      省一次 LLM round-trip + token。同时修复：Router 的 challenge 判定现在能被
        #      _ask_reanalyze_log 正确使用（此前 _ask_reanalyze_log 在 Router 之前计算，
        #      _llm_challenge 恒为 None，语义判断实际未生效）。
        is_pure_chat = False
        if query:
            try:
                from ai.agents.AiTaskPlatform.capabilities import Router
                _cls = await Router.classify_full(
                    llm_client=self._llm_client,
                    query=query,
                    has_attachments=has_att,
                    has_logs=has_logs,
                )
                if _cls:
                    is_pure_chat = (_cls["intent"] == "pure_chat")
                    _llm_challenge = bool(_cls.get("challenge"))
                    self._add_trace(self.NODE_DISCUSS, "ok", output={
                        "router_intent": _cls["intent"],
                        "router_challenge": _llm_challenge,
                    })
                else:
                    self._add_trace(self.NODE_DISCUSS, "ok",
                                    output={"router_intent": "fallback"})
            except Exception:
                is_pure_chat = False

        # 现在 _llm_challenge 已由 Router 填充（或 fallback 保持 None），再计算 _ask_reanalyze_log
        _ask_reanalyze_log = bool(_llm_challenge) or _kw_reanalyze

        if _role_q:
            # 角色问句已有主数据，不再进 Supervisor，避免派档案能力冲掉答案
            is_pure_chat = False

        # 3.3 构造 Supervisor 规划上下文（pure_chat / 角色问句短路时跳过，省一次 LLM 压缩）
        if not is_pure_chat:
            description_for_prompt, discussion_history = await _fit_history(for_plan=True)

            # 排查前置（调度领域第一版）：性质、领域、项目基线、证据条件、领域流程。
            # 角色问句已短路，不进 Supervisor，不做项目档案读取。
            _investigation = None
            if not _role_q:
                from ai.agents.AiTaskPlatform.troubleshoot import build_investigation_context
                _investigation = build_investigation_context(
                    ctx,
                    query=query or "",
                    attachment_paths=[
                        str(a.get("filename") or a.get("object_path") or a.get("path") or "")
                        for a in (ctx.attachments or [])
                        if isinstance(a, dict)
                    ],
                    ssh_env_id=usp_env_id,
                    has_discussion=bool(discussion_lines),
                )

            task_ctx_for_plan = (
                (_investigation.render() + "\n\n" if _investigation is not None else "")
                + f"工单: {ctx.title or ''}\n"
                f"描述: {description_for_prompt}\n"
                f"假设: {' / '.join(ctx.hypotheses) if ctx.hypotheses else '无'}\n"
                f"用户问题: {query or '（本轮用户仅@U老师未附加文字，请基于下方讨论历史延续解答）'}\n"
                f"{quoted_comment}"
                f"{memory_block}"
                f"本工单讨论历史（按时间，前文结论和追问都要接着用）:\n{discussion_history}\n"
                f"{att_inventory}\n"
                f"本次新增/未解读附件（需重点分析）:\n{new_txt}\n"
                f"历史已解读附件摘要（**仅作历史参考**：图片结论稳定可复述；"
                f"日志/文档摘要不代表已分析完成，若需分析请派 log_analyze 真实重读）:\n{known_txt}\n"
                f"可用能力: {cap_hint}\n"
                f"{project_roles}\n"
                f"本项目现场信息目录（补充档案，只有组名，没有字段值）:\n{project_catalog}\n\n"
                "根据用户问题（或讨论历史中未解决的疑问）和附件情况，决定派哪些能力分析"
                "（知识库检索/图片/日志/历史/代码）。\n"
                "规则：新增附件必分析；历史图片一般用其摘要即可（除非用户明确要重看）；\n"
                "历史日志/文档摘要**不能替代真实分析**：用户可能说\"之前的分析是错的\"，"
                "只要本问题需要从日志取证，就应派 log_analyze 真实分析日志（内部复用缓存索引，快）。\n"
                "若附件只有「对话记录」md 且本轮**尚未**拉取到服务器算法日志：派 attachment_parse 读取聊天内容，"
                "**不要说工单没有任何附件**，但要说清楚这不是车端日志、没法逐行分析 log。"
                "一旦已从 USP 拉到算法日志，**禁止**再说「只有对话记录/没有车端日志」。\n"
                "若问题属于知识问答（怎么操作/错误码含义/协议标准/产品介绍/排查方法）→ 派 retrieve_kb 查知识库。\n"
                "问「项目对接人 / 项目经理 / 销售是谁」→ 直接用上方「项目主数据角色」回答，"
                "complexity=simple，**不要**派 project_info（现场档案是补充，对接人权威在 project 表）。\n"
                "若用户要看现场信息，或问题依赖车型、软件版本、外设、业务系统、档案人员、风险"
                " → 派 project_info，目标里保留用户原话。"
                "用户明确要「项目信息」时可以展开已填字段；只是闲聊就不要派。\n"
                "若当前轮仅@U老师无新问题，但讨论历史有未决疑问或刚提到需要分析的内容 → 仍应继续深化分析。\n"
                "若确无实质内容可派、只需总结/寒暄，则 complexity=simple 不派生任何能力。"
            )

        # 3.2 是否值得走 Supervisor 调度？
        #    无条件进入：query 非空，**或** 有讨论历史（支持用户上一条说了内容但忘记@U老师、
        #    本条只发 @U老师「补召唤」的场景——此时 query 为空也要基于讨论历史解答）。
        #    由 Supervisor「大脑」自行判断要不要派发能力（知识库 retrieve_kb / 历史 / 日志 /
        #    图片 / 代码）还是 complexity=simple 直接回复。纯闲聊由上面 3.2b 的 Router
        #    （is_pure_chat）把关，不进 Supervisor。
        has_discussion = bool(discussion_lines)
        need_supervisor = bool(query) or has_discussion or bool(quoted_comment)

        # 角色问句已有主数据，不再进 Supervisor（_role_q 在上面 3.0 已判定）
        if _role_q:
            need_supervisor = False

        if need_supervisor and available_caps and not is_pure_chat:
            supervisor = Supervisor(llm_client=self._llm_client)

            # 实时进度流（改造点 G6.5 / 动态执行过程）：
            #  - 每项能力 running/done 时，通过后端 WS 广播 ai.progress，前端边跑边展示；
            #  - 同时把最新状态累积到 reasoning_trace.todo（供最终返回 + 失败保底）。
            # 运行标识来自 run_registry（与去重、排队、状态查询同一实体）
            run_id = run.run_id if run is not None else f"{task_id}:{int(time.time() * 1000)}"
            _live_todo: dict[str, dict] = {}
            _emit_progress = _build_progress_emitter(
                task_id=task_id, run_id=run_id, live_todo=_live_todo,
                trace_bus=runtime_ctx.get("trace_bus"),
            )

            # 现场机排队可见化：主机队列的等待/拿到事件挂到过程区（见 server_pull/host_queue.py）。
            # 别的工单正在扫同一台机器时，这里能看到「等待现场机空闲（前方 N 个查询）」，
            # 而不是无解释地转圈。
            def _on_host_queue_event(ev: dict) -> None:
                if ev.get("type") == "host_wait":
                    ahead = max(0, int(ev.get("position") or 1) - 1)
                    row = {
                        "id": "host_wait",
                        "description": (
                            f"等待现场机 {ev.get('host')} 空闲（前方 {ahead} 个查询）"
                        ),
                        "status": "in_progress",
                        "capability": "ssh",
                        "phase": "running",
                    }
                    _live_todo["host_wait"] = row
                    _emit_progress(row)
                elif ev.get("type") == "host_acquired":
                    row = _live_todo.get("host_wait")
                    if row and row.get("status") != "completed":
                        row.update(
                            status="completed", phase="done",
                            result_summary="已获得现场会话",
                        )
                        _emit_progress(row)
                elif ev.get("type") == "host_wait_timeout":
                    row = _live_todo.get("host_wait")
                    if row:
                        row.update(
                            status="completed", phase="done",
                            description=f"等待现场机 {ev.get('host')} 超时，本次未取证",
                            result_summary=f"前方仍有 {ev.get('ahead')} 个查询",
                        )
                        _emit_progress(row)

            if run is not None:
                run.on_event = _on_host_queue_event

            # 起始 running 信号（确定性广播）：前端只有在收到 phase=running 时才会建立
            # aiRunId 并显示「执行过程区」（DiscussionPanel.showAiProcess）。若首条 running
            # 走 fire-and-forget 而丢失，前端只收到收尾 done 时过程区恒不显示。故这里用
            # await 版本先确保送达一条带占位项的 running；后续逐项 running/done 仍走
            # best-effort（容忍丢失），收尾 done 保持 await 确定性送达。
            await _broadcast_ai_progress_await(
                task_id, run_id,
                todos=[{
                    "id": "planning",
                    "description": "正在分析任务并规划排查步骤",
                    "status": "in_progress",
                    "capability": "",
                    "phase": "running",
                }],
                phase="running",
            )

            # 选中环境且尚无附件日志 → 过程区可见地 SSH 拉 export_logs.sh
            if usp_env_id and not runtime_ctx.get("log_path"):
                _live_todo["usp_pull"] = {
                    "id": "usp_pull",
                    "description": "解析故障发生时间并拉取 USP 算法日志",
                    "status": "in_progress",
                    "capability": "ssh_export_logs",
                    "phase": "running",
                }
                _emit_progress(_live_todo["usp_pull"])
                try:
                    from ai.agents.AiTaskPlatform.server_pull import pull_recent_usp_logs
                    from ai.agents.AiTaskPlatform.server_pull.occurrence_resolve import (
                        resolve_occurrence_time,
                    )
                    # 结构化字段 → 正文正则 → 大模型从工单材料提取（不用 created_at）
                    occurrence, occurrence_src = await resolve_occurrence_time(
                        self._llm_client,
                        collected_info=ctx.collected_info or {},
                        occurrence_time=getattr(ctx, "occurrence_time", "") or "",
                        title=ctx.title or "",
                        description=ctx.description or "",
                        problem_summary=ctx.problem_summary or "",
                        query=query or "",
                        discussion=discussion_history if discussion_lines else "",
                    )
                    if not occurrence:
                        occurrence_src = "now(fallback)"
                    # 先判定「路径规划中」，供时间窗 + 现场探测共用（与是否解析到时间无关）
                    _win_blob = " ".join(
                        filter(
                            None,
                            [
                                query or "",
                                ctx.title or "",
                                ctx.description or "",
                                ctx.problem_summary or "",
                            ],
                        )
                    )
                    _planning_stuck = any(
                        m in _win_blob
                        for m in (
                            "路径规划中", "规划中", "卡在规划", "一直规划",
                            "规划卡住", "没有路径下发", "机器人不动", "车不动",
                        )
                    )
                    if occurrence:
                        runtime_ctx["occurred_at"] = occurrence
                        # 主路径：故障前 15 分钟；不强制 ±2 分钟（那是可选兜底）
                        runtime_ctx["window_minutes"] = 15
                        runtime_ctx.pop("before_minutes", None)
                        runtime_ctx.pop("after_minutes", None)
                        # 「路径规划中」常卡在 T 之后数分钟：需要后窗，否则规划开始/求解成功被砍掉
                        if _planning_stuck:
                            runtime_ctx["before_minutes"] = 15
                            runtime_ctx["after_minutes"] = 5
                            runtime_ctx.pop("window_minutes", None)
                            logger.info(
                                f"[discuss] 路径规划中现象 → 分析窗 "
                                f"{occurrence} 前15m~后5m"
                            )
                        # 本轮内存补上，供后续 log_analyze / 回复引用（不写回 DB）
                        try:
                            ci = dict(ctx.collected_info or {})
                            if not (ci.get("occurrence_time") or ci.get("发生时间")):
                                ci["occurrence_time"] = occurrence
                                ctx.collected_info = ci
                        except Exception:
                            pass

                    # 「路径规划中」：先 SSH+Ray 探车态，再拉日志并按 map_id 选 TMS-MAP-{map_id}
                    _probe_map_id = ""
                    if _planning_stuck:
                        try:
                            from ai.agents.AiTaskPlatform.log_analyzer.sub_agent import (
                                _extract_robot_ids,
                            )
                            from ai.agents.AiTaskPlatform.server_pull.usp_live_probe import (
                                probe_usp_robot_live,
                            )
                            _probe_robots = _extract_robot_ids(
                                query or "",
                                {
                                    "title": ctx.title or "",
                                    "description": ctx.description or "",
                                    "problem_summary": ctx.problem_summary or "",
                                },
                            )
                            _probe_robot = _probe_robots[0] if _probe_robots else ""
                            _live_todo["usp_live_probe"] = {
                                "id": "usp_live_probe",
                                "description": (
                                    f"现场探测车态"
                                    + (f"（{_probe_robot}）" if _probe_robot else "")
                                    + "：Ray DYNAMIC-MAP 快照"
                                ),
                                "status": "in_progress",
                                "capability": "ssh_live_probe",
                                "phase": "running",
                            }
                            _emit_progress(_live_todo["usp_live_probe"])
                            _probe = await probe_usp_robot_live(
                                env_id=usp_env_id,
                                robot_id=_probe_robot,
                            )
                            runtime_ctx["usp_live_probe"] = _probe
                            _probe_map_id = (_probe.get("map_id") or "").strip()
                            if _probe.get("ok"):
                                _sum = (
                                    f"车={_probe.get('robot_id') or _probe_robot or '?'} "
                                    f"map_id={_probe_map_id or '?'} "
                                    f"pathId={_probe.get('path_id')} "
                                    f"task={_probe.get('task_id') or '-'} "
                                    f"node={_probe.get('task_node_id') or '-'}"
                                )
                                _live_todo["usp_live_probe"] = {
                                    "id": "usp_live_probe",
                                    "description": f"现场车态已探测：{_sum}",
                                    "status": "completed",
                                    "capability": "ssh_live_probe",
                                    "phase": "done",
                                }
                                task_ctx_for_plan = (
                                    task_ctx_for_plan
                                    + "\n【硬规则·现场快照】已通过 SSH+Ray 读取 DYNAMIC-MAP 车态："
                                    + _sum
                                    + "。"
                                    + (
                                        f"规划日志优先 TMS-MAP-{_probe_map_id}；"
                                        if _probe_map_id
                                        else ""
                                    )
                                    + (
                                        "pathId=None 且有任务 → 卡在等规划下发，不是没任务。"
                                        if _probe.get("path_id_none")
                                        and (_probe.get("task_id") or _probe.get("task_node_id"))
                                        else ""
                                    )
                                    + "缺环判定必须引用此快照字段。\n"
                                )
                            else:
                                _live_todo["usp_live_probe"] = {
                                    "id": "usp_live_probe",
                                    "description": (
                                        "现场车态探测失败，已跳过："
                                        f"{(_probe.get('error') or 'unknown')[:80]}"
                                    ),
                                    "status": "completed",
                                    "capability": "ssh_live_probe",
                                    "phase": "done",
                                }
                            _emit_progress(_live_todo["usp_live_probe"])
                            self._add_trace(
                                self.NODE_DISCUSS, "ok",
                                output={
                                    "usp_live_probe": {
                                        "ok": bool(_probe.get("ok")),
                                        "robot": _probe.get("robot_id"),
                                        "map_id": _probe_map_id,
                                        "path_id_none": _probe.get("path_id_none"),
                                        "task_id": _probe.get("task_id"),
                                        "task_node_id": _probe.get("task_node_id"),
                                    }
                                },
                            )
                        except Exception as _probe_e:
                            logger.warning(
                                f"[discuss] USP 现场探测降级 env={usp_env_id}: {_probe_e}"
                            )
                            _live_todo["usp_live_probe"] = {
                                "id": "usp_live_probe",
                                "description": (
                                    f"现场车态探测异常，已跳过：{type(_probe_e).__name__}"
                                ),
                                "status": "completed",
                                "capability": "ssh_live_probe",
                                "phase": "done",
                            }
                            _emit_progress(_live_todo["usp_live_probe"])

                    logger.info(
                        f"[discuss] 从 USP 环境 env={usp_env_id} 拉取最近日志 "
                        f"anchor={occurrence_src} raw={occurrence!r}"
                    )
                    _live_todo["usp_pull"] = {
                        "id": "usp_pull",
                        "description": (
                            f"按故障时间拉取 USP 日志（{occurrence or '当前时刻'}，来源 {occurrence_src}）"
                        ),
                        "status": "in_progress",
                        "capability": "ssh_export_logs",
                        "phase": "running",
                    }
                    _emit_progress(_live_todo["usp_pull"])
                    pulled, pull_tmps = await pull_recent_usp_logs(
                        env_id=usp_env_id, occurrence_time=occurrence,
                    )
                    if pulled:
                        pick_hint = " ".join(
                            filter(
                                None,
                                [
                                    query or "",
                                    ctx.title or "",
                                    ctx.description or "",
                                    ctx.problem_summary or "",
                                ],
                            )
                        )
                        _bind_runtime_logs(
                            runtime_ctx, pulled, pull_tmps,
                            query=pick_hint,
                            prefer_map_id=_probe_map_id or "",
                        )
                        runtime_ctx["usp_env_id"] = usp_env_id
                        has_logs = True
                        ordered = runtime_ctx.get("log_paths") or [runtime_ctx["log_path"]]
                        chosen = runtime_ctx["log_path"]
                        names = [Path(p).name for p in ordered]
                        has_tms_map = any("TMS-MAP-" in p.replace("\\", "/").upper() for p in ordered)
                        has_tms_only = any(
                            "TMS" in p.replace("\\", "/").upper()
                            and "TMS-MAP-" not in p.replace("\\", "/").upper()
                            for p in ordered
                        )
                        logger.info(
                            f"[discuss] USP 选用日志 first={Path(chosen).name} "
                            f"all={names[:6]} prefer_map={_probe_map_id or '-'}"
                        )
                        if not has_tms_map and has_tms_only:
                            logger.warning(
                                "[discuss] 本次拉包只有通用 TMS、没有 TMS-MAP-*；"
                                "路径规划中场景下规划原文通常在 TMS-MAP-{map_id}，"
                                "通用 TMS 可能只是心跳"
                                + (f"；现场 map_id={_probe_map_id}" if _probe_map_id else "")
                            )
                        self._add_trace(
                            self.NODE_DISCUSS, "ok",
                            output={
                                "usp_pull": {
                                    "env_id": usp_env_id,
                                    "logs": len(pulled),
                                    "chosen": Path(chosen).name,
                                    "prefer_map_id": _probe_map_id or None,
                                }
                            },
                        )
                        _live_todo["usp_pull"] = {
                            "id": "usp_pull",
                            "description": (
                                f"已从 USP 拉取日志（选用 {Path(chosen).name}，共 {len(pulled)} 个"
                                + (f"，锚点 {occurrence}" if occurrence else "")
                                + f"，来源 {occurrence_src}"
                                + (f"，优先地图 {_probe_map_id}" if _probe_map_id else "")
                                + "）"
                            ),
                            "status": "completed",
                            "capability": "ssh_export_logs",
                            "phase": "done",
                        }
                    else:
                        _live_todo["usp_pull"] = {
                            "id": "usp_pull",
                            "description": "USP 拉取未得到日志文件（已跳过）",
                            "status": "completed",
                            "capability": "ssh_export_logs",
                            "phase": "done",
                        }
                except Exception as _pull_e:
                    logger.warning(f"[discuss] USP 拉日志降级 env={usp_env_id}: {_pull_e}")
                    _live_todo["usp_pull"] = {
                        "id": "usp_pull",
                        "description": f"USP 拉取失败，已跳过：{type(_pull_e).__name__}",
                        "status": "completed",
                        "capability": "ssh_export_logs",
                        "phase": "done",
                    }
                _emit_progress(_live_todo["usp_pull"])
                if runtime_ctx.get("log_path"):
                    # 拉取成功后补一句，避免规划上下文仍写「没有现场日志」
                    _occ_hint = runtime_ctx.get("occurred_at") or ""
                    _log_names = [Path(p).name for p in (runtime_ctx.get("log_paths") or [runtime_ctx["log_path"]])]
                    task_ctx_for_plan = (
                        task_ctx_for_plan
                        + f"\n【硬规则】已从可达 USP 环境 #{usp_env_id} 拉取到算法日志"
                        + (f"（故障时间锚点 {_occ_hint}）" if _occ_hint else "")
                        + f"：{', '.join(_log_names[:6])}。"
                        "应优先派 log_analyze；调用时传入 occurred_at。"
                        "**禁止**回复「附件只有对话记录 / 没有车端日志 / 无法直接定位」；"
                        "对话记录.md 只是附属材料，不是唯一材料。\n"
                    )

            if usp_env_id is not None and any(c in available_caps for c in _USP_FORENSIC_CAPS):
                task_ctx_for_plan += _usp_forensics_rules(runtime_ctx.get("occurred_at") or "")

            # 把进度回调注入运行时上下文，供子 Agent（如 LogSubAgent）内部上报子步骤
            runtime_ctx["progress_emitter"] = _emit_progress

            sup_result = await supervisor.run(
                task_context=task_ctx_for_plan,
                available_caps=available_caps,
                runtime_ctx=runtime_ctx,
                on_progress=_emit_progress,
            )
            # 把各能力结果拼进 facultative
            if sup_result.get("results"):
                for cap_name, res in sup_result["results"].items():
                    if isinstance(res, dict) and res.get("text"):
                        label = {
                            "image_analyze": "图片分析",
                            "log_analyze": "日志分析",
                            "code_search": "代码检索",
                            "retrieve_history": "历史相似工单",
                            "retrieve_kb": "知识库参考",
                            "retrieve_troubleshooting": "排查树",
                            "project_info": "项目现场信息",
                            "usp_log_window": "现场日志取证",
                            "usp_vehicle_state": "现场车态",
                            "usp_ray_status": "现场Ray服务状态",
                        }.get(cap_name, cap_name)
                        facultative += f"\n[{label}]\n{res['text']}\n"
                    elif isinstance(res, dict) and (res.get("meta") or {}).get("blocked") == "quota":
                        # 配额拦下 ≠ 执行失败：机制层主动收敛。这里**只负责别把它渲染成失败**
                        # （不加这个分支就会走下面的「真失败」路径，对用户说「日志分析失败」）。
                        # 具体说明由 run() 的 note 统一给出，避免同一句话进两次。
                        logger.info(f"[discuss] 能力 {cap_name} 因配额拦下，未执行（机制层主动收敛）")
                    elif isinstance(res, dict) and not res.get("ok"):
                        # 真失败：记录告警（无发生时间的日志提示已内嵌在结果文本里，不再单独阻断）
                        logger.warning(f"[discuss] 能力 {cap_name} 失败: {res.get('error')}")
                        if cap_name in _USP_FORENSIC_CAPS:
                            _need_time = (res.get('meta') or {}).get('need') == 'time'
                            facultative += (
                                f"\n[现场取证失败说明]\n{cap_name} 没有取到现场数据：{res.get('error') or '未知错误'}。"
                                "**没取到不等于现场没发生**，不要据此下「无异常/无记录」的结论；如实告诉用户现场证据缺失及原因。"
                                + ("需要向用户确认故障发生的具体时间（完整日期时间）后才能取证。" if _need_time else "")
                                + "\n"
                            )
                        if cap_name == "log_analyze" and runtime_ctx.get("log_path"):
                            _enames = [Path(p).name for p in (runtime_ctx.get("log_paths") or [runtime_ctx["log_path"]])]
                            facultative += (
                                f"\n[日志分析失败说明]\n"
                                f"本轮已从 USP 拉取算法日志（{', '.join(_enames[:6])}），"
                                f"但 log_analyze 执行失败：{res.get('error') or '未知错误'}。"
                                "**禁止**对用户说「附件只有对话记录/没有车端日志」；"
                                "应如实说明：服务器算法日志已到位，分析因 LLM/服务异常中断，请稍后重试。\n"
                            )

            # 机制层说明（配额拦下等）统一从这里进正文。
            # 原来它只写进 run() 的 final_text，而 discuss_flow 从不读 final_text
            # → 这句「已达上限、请给出有界结论」从没到过模型（docstring 写着「必须进正文」）。
            _mech_note = (sup_result.get("note") or "").strip()
            if _mech_note:
                facultative += f"\n[机制说明]\n{_mech_note}\n"

            # ── 确定性保底（仅当用户明确要求"分析全部/所有附件/图片"时）——强制补做图片分析 ──
            # LLM 调度偶发只派 attachment_parse（解析文本附件）而不派 image_analyze，
            # 导致"分析全部附件"时截图不被识别。但**不做成无条件的**：用户没明确要求全面分析
            # 图片时，是否派 image_analyze 尊重 Supervisor/用户自己的意图（如用户单独说"分析一下图片"）。
            _ask_all_media = any(kw in query for kw in ("全部", "所有", "全部附件", "所有附件", "分析全部"))
            if (
                _ask_all_media
                and "image_analyze" in available_caps
                and _img_paths
                and "image_analyze" not in sup_result.get("results", {})
            ):
                try:
                    from ai.agents.AiTaskPlatform.capabilities import CapabilityRegistry
                    _img_cap = CapabilityRegistry.get("image_analyze")
                    if _img_cap is not None and _img_cap.is_available():
                        # 复用已回退全量的运行时附件（含图片 object_path），走 image_analyze
                        _img_kw = {
                            "query": "分析工单中的全部图片/截图，识别其中的车辆状态、路径与异常信息",
                            "img_ctx": runtime_ctx.get("img_ctx"),
                            "attachments": _img_paths,          # 仅图片附件
                            "all_attachments": _cap_all,        # 全量兜底
                        }
                        _img_res = await _img_cap(**_img_kw)  # 统一入口 __call__（含配额/异常兜底）
                        _res_dict = _img_res.to_dict() if hasattr(_img_res, "to_dict") else _img_res
                        if isinstance(_res_dict, dict) and _res_dict.get("text"):
                            facultative += f"\n[图片分析]\n{_res_dict['text']}\n"
                            sup_result.setdefault("results", {})["image_analyze"] = _res_dict
                            # 同步补一条 todo（进过程区展示）
                            _live_todo_txt = _res_dict["text"]
                            _live_todo.setdefault("image_analyze", {
                                "id": f"img_{len(_live_todo) + 1}",
                                "description": "分析工单中的图片/截图，识别车辆状态与路径信息",
                                "status": "completed",
                                "capability": "image_analyze",
                                "phase": "done",
                                "result_summary": _live_todo_txt[:80],
                            })
                            logger.info("[discuss] 已强制补做 image_analyze（图片保底分析）")
                except Exception as e:
                    logger.warning(f"[discuss] 强制 image_analyze 失败: {e}")

            # 用户点名日志/全面分析，但 Supervisor 没读文档附件（常见：只有对话记录.md）
            # 若本轮已拉到 USP 算法日志，不要再强推对话记录解析抢叙事（容易胡说「没有车端日志」）
            _ask_logs = any(kw in (query or "") for kw in ("日志", "附件", "全面分析", "分析一下"))
            if (
                _ask_logs
                and not runtime_ctx.get("log_path")
                and "attachment_parse" in available_caps
                and "attachment_parse" not in (sup_result.get("results") or {})
                and (runtime_ctx.get("attachments") or _cap_all)
            ):
                try:
                    from ai.agents.AiTaskPlatform.capabilities import CapabilityRegistry
                    _parse_cap = CapabilityRegistry.get("attachment_parse")
                    if _parse_cap is not None and _parse_cap.is_available():
                        _parse_res = await _parse_cap(
                            query=query,
                            attachments=runtime_ctx.get("attachments") or _cap_all,
                            all_attachments=_cap_all,
                        )
                        _res_dict = _parse_res.to_dict() if hasattr(_parse_res, "to_dict") else _parse_res
                        if isinstance(_res_dict, dict) and _res_dict.get("text"):
                            facultative += f"\n[附件分析]\n{_res_dict['text']}\n"
                            sup_result.setdefault("results", {})["attachment_parse"] = _res_dict
                            _live_todo.setdefault("attachment_parse", {
                                "id": "attachment_parse",
                                "description": "读取工单已有附件（含对话记录）",
                                "status": "completed",
                                "capability": "attachment_parse",
                                "phase": "done",
                                "result_summary": (_res_dict.get("text") or "")[:80],
                            })
                            logger.info("[discuss] 已强制补做 attachment_parse（文档/对话记录保底）")
                except Exception as e:
                    logger.warning(f"[discuss] 强制 attachment_parse 失败: {e}")
            if ctx.attachments and "log_analyze" not in available_caps:
                facultative += f"\n[附件清单]\n{att_inventory}\n"

            # ── 日志「重新分析」确定性保底 ──
            # 用户明确说"重新分析/再分析/前面的分析是错了/不对"时，必须**真实重跑日志分析**
            # （不是看历史摘要敷衍），复用缓存索引只重跑推理、不重建索引。
            # 若 Supervisor 本轮没派 log_analyze，这里确定性补派。
            if (
                _ask_reanalyze_log
                and "log_analyze" in available_caps
                and runtime_ctx.get("log_path")
                and "log_analyze" not in sup_result.get("results", {})
            ):
                try:
                    from ai.agents.AiTaskPlatform.capabilities import CapabilityRegistry
                    _log_cap = CapabilityRegistry.get("log_analyze")
                    if _log_cap is not None and _log_cap.is_available():
                        _log_kw = {
                            "log_path": runtime_ctx["log_path"],
                            "log_paths": runtime_ctx.get("log_paths") or [],
                            "query": query,
                            "task_context": runtime_ctx.get("task_context") or runtime_ctx.get("current_task", {}),
                            "occurred_at": runtime_ctx.get("occurred_at") or "",
                            "window_minutes": runtime_ctx.get("window_minutes", 15),
                        }
                        # before/after 仅显式兜底时传入，不作为默认
                        if "before_minutes" in runtime_ctx:
                            _log_kw["before_minutes"] = runtime_ctx["before_minutes"]
                        if "after_minutes" in runtime_ctx:
                            _log_kw["after_minutes"] = runtime_ctx["after_minutes"]
                        _log_res = await _log_cap(**_log_kw)
                        _res_dict = _log_res.to_dict() if hasattr(_log_res, "to_dict") else _log_res
                        if isinstance(_res_dict, dict) and _res_dict.get("text"):
                            facultative += f"\n[日志分析]\n{_res_dict['text']}\n"
                            sup_result.setdefault("results", {})["log_analyze"] = _res_dict
                            # 同步补一条 todo（进过程区展示）
                            _live_todo.setdefault("log_analyze", {
                                "id": f"log_re",
                                "description": "重新分析日志（按用户要求，复用缓存索引）",
                                "status": "completed",
                                "capability": "log_analyze",
                                "phase": "done",
                                "result_summary": (_res_dict.get("text") or "")[:80],
                            })
                            logger.info("[discuss] 已强制补做 log_analyze（重新分析日志保底）")
                except Exception as e:
                    logger.warning(f"[discuss] 强制 log_analyze 失败: {e}")

            self._add_trace(self.NODE_ATTACHMENT, "ok",
                            output={"supervisor_caps": list(sup_result.get("results", {}).keys())})

            # 透明化 planning（G6）：把 Supervisor 的调度决策、plan、todo 暴露给前端
            final_todo = sup_result.get("todo", [])
            if _live_todo:
                # 用实时进度流累积的 todo 覆盖（含每项状态，前端能拿到完整过程）
                merged = []
                for item in final_todo:
                    live = _live_todo.get(item.get("id"))
                    merged.append(live if live else item)
                final_todo = merged
            # 补充强制 image_analyze 的 todo（若存在），保证过程区能看到图片分析半步
            _img_todo = _live_todo.get("image_analyze")
            if _img_todo and not any(t.get("capability") == "image_analyze" for t in final_todo):
                final_todo = final_todo + [_img_todo]
            # 补充「重新分析日志」保底补派的 log_analyze todo（若存在）
            _log_re_todo = _live_todo.get("log_analyze")
            if _log_re_todo and not any(t.get("capability") == "log_analyze" for t in final_todo):
                final_todo = final_todo + [_log_re_todo]
            if _live_todo:
                present = {t.get("id") for t in final_todo}
                for kid, payload in _live_todo.items():
                    if kid in present:
                        continue
                    final_todo.append(payload)
            reasoning_trace = {
                "complexity": sup_result.get("complexity"),
                "plan": sup_result.get("plan", []),
                "todo": final_todo,
                "decision": sup_result.get("_decision"),
                "run_id": run_id,
                # 每轮派了什么、为什么停（多轮追规的可观测点，供 trace 与排查）
                "rounds": sup_result.get("rounds") or [],
                "spans": sup_result.get("spans") or (
                    runtime_ctx["trace_bus"].tree()
                    if hasattr(runtime_ctx.get("trace_bus"), "tree") else []
                ),
            }
            # 每一轮各打一行：多轮到底有没有发生、停在哪 —— 不用翻 spans 也能看出来
            for _r in reasoning_trace["rounds"]:
                logger.info(
                    f"[discuss] 调度第{_r.get('round')}轮 task={task_id} "
                    f"派={_r.get('planned') or '无'} 停因={_r.get('stop') or '-'}"
                )

            # ── 澄清闭环（P4）：Supervisor 判定还需向用户确认关键信息（ask_user=true）——
            #    作为「排查优先」的补充而非阻塞：把待确认问题作为可选的"结尾补充提问"注入
            #    facultative，让回复"先给分析、后附问"，绝不因追问卡住排查。
            #    下一轮 discuss 会通过 discussion_history 自动看到"问题 + 用户回答"，
            #    从而自然闭合追问循环（无需额外持久化）。
            clarify_questions = sup_result.get("questions") or []
            if sup_result.get("ask_user") and clarify_questions:
                is_clarify = True
                logger.info(f"[discuss] ask_user 澄清：附带确认 {len(clarify_questions)} 项问题")
                reasoning_trace["clarify"] = True
                reasoning_trace["questions"] = clarify_questions

            # 收尾：整体完成广播（前端据此收起执行过程、仅展示纯回复）。
            # 用 await 版本确保 done 一定送达后端，避免出现"一直转不停"。
            # 兜底：把任何残留 in_progress 项归一化为 completed，保证「完成」封套内的
            # 每一项都是完成态，绝不出现「头部说完成、单项还在转圈」的矛盾。
            _final_todo = []
            for _t in final_todo:
                _t = dict(_t)
                if _t.get("status") == "in_progress":
                    _t["status"] = "completed"
                if _t.get("phase") in ("running", "in_progress"):
                    _t["phase"] = "done"
                _final_todo.append(_t)
            final_todo = nest_progress_todos(
                _final_todo, span_tree=_span_tree(runtime_ctx.get("trace_bus")),
            )
            reasoning_trace["todo"] = final_todo
            # 先不广播 done：浏览器离开/刷新时连接会断，若此处就「完成」前端会收起过程区，
            # 后面再跳过写评论就变成「执行完成但没有回复」。等评论落库后再发 done。
            progress_done_payload = (run_id, final_todo)

            # 清理临时目录（如日志解压）
            for td in runtime_ctx.get("_tmp_dirs", []):
                try:
                    import shutil
                    shutil.rmtree(td, ignore_errors=True)
                except Exception:
                    pass
        else:
            # query 为空（或纯闲聊，由上面 is_pure_chat 判定）→ 不走 Supervisor，
            # 直接走纯知识谈话路径（facultative 为空）。知识库等能力的派发判断
            # 已交给上面无条件进入的 Supervisor 大脑。
            pass
        # 3.9 写回附件记忆：本次实际读取分析的附件标记为已解读，供下次「大脑」判断不再重复
        if facultative or runtime_ctx.get("attachments"):
            _read_atts = runtime_ctx.get("attachments") or []
            if _read_atts:
                _updates = {}
                _summary = (facultative or "").strip()[:800]
                for _att in _read_atts:
                    if not isinstance(_att, dict):
                        continue
                    _obj = _att.get("object_path") or _att.get("path") or _att.get("url") or ""
                    if not _obj:
                        continue
                    _updates[_obj] = {
                        "kind": kind_of.get(_obj, "other"),
                        "summary": _summary or _att.get("filename") or _obj,
                    }
                if _updates:
                    try:
                        from ai.core.task_adapter import update_attachment_analysis
                        update_attachment_analysis(task_id, _updates)
                    except Exception as _e:
                        logger.warning(f"[discuss] 写回附件记忆失败: {_e}")

        # 4. LLM（纯闲聊走 light 短 prompt，省 token）
        #    澄清（P4）不单独走 prompt：一律先生成分析答复，待确认问题在 4.7 作为"补充提问"追加。
        #    若用户 @# 引用了历史工单（referenced_tickets 非空），或本轮引用了某条评论
        #    （quoted_comment 非空），说明在针对具体内容提问，绝非闲聊 —— 强制走完整
        #    DISCUSS 模板（light 模板原先没有这些占位，会把引用丢掉）。
        if is_pure_chat and not referenced_tickets and not quoted_comment and not saved_memory:
            from ai.agents.AiTaskPlatform.prompts import (
                DISCUSS_LIGHT_SYSTEM_PROMPT, DISCUSS_LIGHT_USER_TEMPLATE,
            )
            description_for_prompt, discussion_history = await _fit_history()
            prompt = DISCUSS_LIGHT_USER_TEMPLATE.format(
                title=ctx.title or "",
                description=description_for_prompt,
                discussion_history=discussion_history,
                quoted_comment=quoted_comment or "",
                query=query or "",
            )
            system_prompt = DISCUSS_LIGHT_SYSTEM_PROMPT
            max_tokens = 200
        else:
            if not facultative and query:
                att_mentions = _rules.ATTACHMENT_MENTION_WORDS
                if any(kw in query.lower() for kw in att_mentions):
                    n_att = len(ctx.attachments or [])
                    if n_att:
                        facultative = (
                            f"工单上已有 {n_att} 个附件，但本轮未能解析为可分析的日志/图片。"
                            "不要说用户没上传、不要让用户重新上传已经在工单上的文件；"
                            "说明本轮读附件失败，可请对方确认是 zip/log 而非 rar。"
                        )
                    else:
                        facultative = "当前工单没有日志、图片或任何可解析的附件。请如实告知工程师，不要编造。"

            diag_summary = f"推测: {' / '.join(ctx.hypotheses) if ctx.hypotheses else '无'}"
            # 如果有诊断报告摘要，追加"上次诊断结论"（根因一句话 + 置信度），供讨论参考
            _ds = ctx.diag_summary
            if _ds and _ds.get("root_cause"):
                diag_summary += f"\n上次诊断结论: {_ds['root_cause']}（置信度{_ds.get('confidence', 0)}）"
            description_for_prompt, discussion_history = await _fit_history(facultative or "")
            prompt = DISCUSS_USER_TEMPLATE.format(
                title=ctx.title or "",
                description=description_for_prompt,
                diagnosis_summary=diag_summary,
                discussion_history=discussion_history,
                quoted_comment=quoted_comment or "",
                query=query or "请基于讨论历史和工单信息，给出你的分析和建议。",
                referenced_tickets=referenced_tickets or "",
                facultative_analysis=facultative,
            )
            system_prompt = _select_system_prompt(self._is_platform_ticket(ctx), "discuss")
            max_tokens = 600

        prompt = await _append_round_supplements(task_id, runtime_ctx, prompt)

        # 注入用户画像到 system prompt（有画像时追加，无画像保持原样）
        if user_profile_block:
            system_prompt = f"{system_prompt}\n\n{user_profile_block}"
        if memory_block:
            prompt = f"{prompt}\n\n{memory_block}"
        if project_roles and not project_roles.startswith("（"):
            prompt = f"{prompt}\n\n{project_roles}"

        if await _client_cancelled(is_cancelled):
            logger.info(f"[discuss] 客户端已离开，仍生成并写入回复 task={task_id}")

        t_llm = time.perf_counter()
        draft_parts: list[str] = []
        try:
            async for token in self._llm_client.stream(
                prompt=prompt,
                system_prompt=system_prompt,
                max_tokens=max_tokens,
                temperature=0.4,
            ):
                if not token:
                    continue
                draft_parts.append(token)
                await _emit_discuss_hook(on_token, token)
        except Exception as e:
            # 流式失败时回退一次性 complete，保证仍能出答复
            logger.warning(f"[discuss] stream 失败，回退 complete: {type(e).__name__}: {e}")
            draft_parts = [
                await self._llm_client.complete(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    max_tokens=max_tokens,
                    temperature=0.4,
                )
                or ""
            ]
            if draft_parts[0] and on_token is not None:
                await _emit_discuss_hook(on_token, draft_parts[0])
        reply = "".join(draft_parts)
        draft_snapshot = reply
        self._add_trace(self.NODE_LLM, "ok",
                        output={"reply_chars": len(reply), "streamed": True},
                        elapsed_ms=round((time.perf_counter() - t_llm) * 1000))

        # 4.7 澄清闭环（P4）「排查优先 + 一次性建议补充」：
        #      - 分析永远是主体（已经在上面的 DISCUSS 路径生成）；
        #      - 若 Supervisor 判定还缺关键信息，才在答复末尾**建议**补充（是建议，不是提问）；
        #      - **只建议一次**：若此前评论里已出现过建议补充的标记（AI 上一轮已建议过、
        #        而用户仍未提供），则本轮不再建议，转而基于现有信息继续给结论/方向；
        #      - 已覆盖的问题自动跳过。
        _raw_disc = (discussion_history or "").lower()
        _already_suggested = CLARIFY_SUGGEST_MARKER.lower() in _raw_disc
        _disc_low = (discussion_history or "").lower()
        _pending_q = [
            q for q in clarify_questions
            if q and q.strip() and q.strip().lower() not in _disc_low
        ]
        if is_clarify and _pending_q and not _already_suggested:
            _appendix = ("\n\n---\n" + CLARIFY_SUGGEST_MARKER + "\n"
                         + "基于现有信息初步判断到这一步。如果能有以下信息，定位会更准：\n"
                         + "\n".join(f"- {q}" for q in _pending_q[:3])
                         + "\n（没有这些信息也能按上面的方向继续排查。）")
            reply = (reply or "").rstrip() + _appendix
            self._add_trace(self.NODE_LLM, "ok",
                            output={"clarify_appendix": len(_pending_q), "reply_chars": len(reply)})

        if saved_memory:
            marker = f"已记住：{saved_memory}"
            if marker not in (reply or ""):
                reply = f"✅ {marker}\n\n{(reply or '').lstrip()}"

        # 流式草稿被澄清附录 / 记忆标记追加后，推送完整正文替换前端草稿
        if (reply or "") != (draft_snapshot or ""):
            await _emit_discuss_hook(on_rewrite, reply or "")

        # 5. 回复写入 task_comments
        #    最终评论只写入纯粹答复（不含"分析过程"）——执行过程已通过 ai.progress
        #    WS 事件在前端动态展示，不污染最终回复。
        #    浏览器离开工单/刷新会断开 HTTP，但排查已经做完：仍要写评论，回来能看见。
        if await _client_cancelled(is_cancelled):
            logger.info(f"[discuss] 客户端已离开，仍写入评论 task={task_id}")
        comment_reply = (reply or "").strip()
        if not comment_reply:
            comment_reply = "本轮排查步骤已跑完，但没有生成文字结论。请再 @U老师 一次，或根据过程区步骤补充问题。"
            reply = comment_reply
            await _emit_discuss_hook(on_rewrite, reply)
        try:
            self._add_diagnosis_comment_short(int(task_id), comment_reply)
        except Exception as e:
            logger.warning(f"[discuss] 写评论失败 task={task_id}: {e}")

        # 5.1 回复已落库 → 异步刷新工单状态（把新讨论折叠进结构化状态）。
        #     走 Redis 队列，不给用户回复加延迟；入队失败只告警，下次 @ 自然重试。
        try:
            from ai.config import agent_state_enabled as _as_on_en
            if _as_on_en():
                from ai.agents.AiTaskPlatform.services.agent_state_worker import (
                    enqueue_ticket_state,
                )
                await enqueue_ticket_state(task_id)
        except Exception as _as_e:
            logger.warning(f"[discuss] 状态刷新入队失败 task={task_id}: {_as_e}")

        if progress_done_payload:
            try:
                await _broadcast_ai_progress_await(
                    task_id, progress_done_payload[0], progress_done_payload[1], "done",
                )
            except Exception as e:
                logger.warning(f"[discuss] 收尾进度广播失败 task={task_id}: {e}")

        total_ms = round((time.perf_counter() - t0) * 1000)
        return {
            "task_id": task_id,
            "reply": reply.strip(),
            "comment_id": None,
            "reasoning_trace": reasoning_trace,  # 透明化 planning（G6）
            "_trace": self._pop_trace(),
            "_total_ms": total_ms,
        }
