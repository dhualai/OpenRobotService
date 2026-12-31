"""@U老师 讨论流程 — 从 pipeline.py 拆分出的 Mixin

含 AiTaskAgent 的 discuss 方法（保持 self.xxx 调用不变，仅拆分文件）。
讨论请求由 Supervisor 结合已有材料规划，显式附件请求保留确定性兜底。
"""

import asyncio
import time
from contextlib import AsyncExitStack

from ai.agents.AiTaskPlatform.log_analyzer.log_window import usp_log_now
from ai.core.logging import get_logger
from ai.agents.AiTaskPlatform.handlers.discussion_reply import (
    attachment_hint, ruled_out_text, build_reply_prompt, stream_reply, finish_reply, _emit_discuss_hook,
    _ACTION_BOUNDARY_REPLY as _ACTION_BOUNDARY_REPLY,
    _fix_reply_kb_images as _fix_reply_kb_images,
    _guard_fake_ticket_action_claim as _guard_fake_ticket_action_claim,
)
# @# 跨工单引用解析/注入（模块顶层导入，避免运行时静默降级掩盖 import 错误）
from ai.agents.AiTaskPlatform.contexts import (
    extract_referenced_task_ids,
    format_referenced_tickets,
    format_quoted_comment_block,
    load_quoted_comment,
    render_comment_lines,
)
from ai.agents.AiTaskPlatform.contexts.discussion_files import DiscussionFiles, temporary_logs
from ai.agents.AiTaskPlatform.contexts.history_compact import fit_ticket_history
from ai.agents.AiTaskPlatform.runtime.host_progress import attach_host_queue_progress
from ai.agents.AiTaskPlatform.runtime.run_guard import run_guarded
from ai.agents.AiTaskPlatform.tracing import nest_progress_todos

logger = get_logger("TASK_AGENT")


# USP 现场取证能力（SSH 只读）：选了现场环境才暴露给调度器
_USP_FORENSIC_CAPS = ("usp_log_window", "usp_vehicle_state", "usp_ray_status")


def _method_only_caps(runtime, available):
    """只教方法时保留附件分析，禁止通过日志分析间接连接现场。"""
    runtime.pop("usp_ssh_env_id", None)
    return [c for c in available if c not in _USP_FORENSIC_CAPS
            and (c != "log_analyze" or runtime.get("log_path"))]


def _discussion_requirements(runtime, query, quoted_comment, quoted_paths,
                             kind_of, images, reanalyze_log, *, intent=None, all_images=False):
    """先确定图片范围，让正常派发与补派使用相同输入。日志路径仍要延迟判断。"""
    from ai.agents.AiTaskPlatform.capabilities.core.supervisor import RequiredStep

    query = query or ""
    quoted = [a for a in images if (a.get("object_path") or a.get("path")) in quoted_paths]
    requested = []
    if all_images:
        requested = quoted + [a for a in images if a not in quoted]
    elif quoted:
        requested = quoted
    if requested:
        runtime["requested_images"] = requested

    def steps():
        if requested:
            yield RequiredStep("image_analyze", "分析工单图片", query, {"attachments": requested})

        quoted_file = "#clipboard(" in query or "#clipboard(" in (quoted_comment or "") or any(
            kind_of.get(p) in ("log", "doc", "other") for p in quoted_paths
        )
        ask_files = intent == "attachment_analysis" or (intent == "log_analysis" and not runtime.get("log_path"))
        files = runtime.get("attachments") or runtime.get("all_attachments")
        if files and (quoted_file or ask_files):
            yield RequiredStep("attachment_parse", "解析工单附件", query, {"attachments": files})

        if reanalyze_log and (runtime.get("log_paths") or runtime.get("log_path")):
            yield RequiredStep("log_analyze", "按用户要求重新分析日志", query)

    return steps


def _usp_forensics_rules(occurred_at: str = "") -> str:
    """选了现场环境时追加给调度器的取证规则。

    schema 只能约束 params 是对象，字段含义与何时用哪个能力写在这里与各能力 description 里。
    """
    now = usp_log_now()
    wd = "一二三四五六日"[now.weekday()]
    known = f"已知故障发生时间：{occurred_at}。" if occurred_at else "尚未确定故障发生时间。"
    return (
        "\n【现场取证规则】已选 USP 现场环境，可 SSH 只读取证（usp_log_window / usp_vehicle_state / usp_ray_status）：\n"
        "- 用户描述某车/某任务在某个时间点前后出问题 → 派 usp_log_window，**有故障时间点时 params.at 必填（完整日期时间）；知道车号就填 vehicles（车号数组）**，"
        "不要只把时间和车号写进 goal。**没有车号也照样派**——不带车号就是取该时间窗的全部日志，"
        "不要因为缺车号就反问用户或放弃取证；已知故障发生时间时，**历史日志优先于实时快照**，先取日志。"
        "已有日志附件时优先 log_analyze。需要深入分析现场窗口时，先派 usp_log_window，"
        "再派 log_analyze，设置 after=[\"usp_log_window\"]；单纯查询时间或状态直接用取证结果。\n"
        "- 问「最后一条日志是什么时候的」「某服务/平台还在不在写日志」「服务挂了日志停在哪」这类**没有时间点**的问法 → 派 usp_log_window，"
        "**params.mode=latest**（看每个服务最新日志的最后一行与最后命中，不需要时间点、不需要车号）；"
        "sources 写对应服务：算法某服务写 algo:<服务名>（如 algo:DYNAMIC_MAP），其它平台写 mod:<模块名>。\n"
        "- 问「某个时间点有没有某种日志」（如心跳、某服务是否还在打日志）→ 派 usp_log_window，params.at=时间点，"
        "**params.keywords 填关键词**；结果会给出时间点前后最近一次命中的时间，据此回答，**不要自己从原文节选里数**。\n"
        "  **车的心跳**是车的状态上报，用 sources=base.mqtt、keywords=[\"/state]\"] 并指定车号，主题形如 robot/2.0/<厂商>/<车号>/state。**TMS 实例 / TASK-MANAGER 的心跳**用 sources=algo:<服务名>、keywords=[\"ALIVE\"]，形如 TMS-<地图>-SERVICES-ALIVE、TASK-MANAGER-SERVICE-ALIVE。**动态地图没有 ALIVE 行**，用最新模式查看最后一条日志的时间。update_robot_states / refreshRobotStates 是平台内部状态刷新，不能作为单车心跳证据。\n"
        "- 车号填 vehicles。已知类型优先用 atomicId、uspTaskId、taskNodeId、eventId、deviceTaskId、deviceDispatchId 或 orderId；类型不明才填 tasks。"
        "缺哪个都能查，只是结果会更宽，**不要因此反问用户**。\n"
        "- 问「现在」车是什么状态 → usp_vehicle_state，**不写 at**；问「当时」车态 → 同一能力，params.at 写那个时间点。\n"
        "- 问某个算法服务/actor（动态地图、TMS、任务管理…）是否还活着、正不正常、有没有反应，或怀疑服务挂了/规划无响应"
        " → 查现状时并行派 usp_ray_status 和 usp_log_window(mode=latest) 核对对应服务。只问方法不执行。\n"
        "- **complexity 必须与 plan 一致**：只要要派任何取证能力，complexity 至少写 medium；"
        "写了 simple 程序会清空 plan，取证就不会发生。\n"
        "- **同一能力一轮只派一次**：多个车号/多个来源写进同一个 params 的数组，不要拆成多步。\n"
        f"- 时间一律用现场容器本地时间（CST）写成 YYYY-MM-DD HH:MM[:SS]，**必须带日期**。"
        f"当前时间 {now:%Y-%m-%d %H:%M}（周{wd}）；用户只说「昨晚」「刚才」时据此换算。**当前时间不是故障发生时间**：用户没说时间，就不要把当前时间填进 at；要看最新记录用 mode=latest。{known}\n"
        "- 时间点既不在材料里、也无法由当前时间推出，且是在排查某次故障 → 不要猜，设 ask_user=true 问清楚发生时间；"
        "只问「最新 / 最后一条 / 有没有心跳」这类问题不需要时间点，走 mode=latest 或 keywords。\n"
        "- 取证结果的「注意事项」（截断/未读/未覆盖来源/命中为0）必须如实带进结论；命中为 0 不等于没发生。\n"
    )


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


async def _review_proactive(context, task_id, reply, evidence):
    if reply is None or reply == "SKIP":
        return "", {"publish": False, "value": "no_value"}
    if not reply:
        return "", None
    from ..server_pull.redact import redact_text
    reply = redact_text(reply)[0].strip()
    try:
        review = await context["_review_reply"](reply, evidence)
    except Exception as exc:
        logger.warning(f"[proactive] 发布审核异常 task={task_id}: {type(exc).__name__}")
        review = {"publish": False, "value": "unavailable"}
    if not review["publish"]:
        logger.info(f"[proactive] 放弃发布 task={task_id} reason={review['value']}")
        return "", review
    return reply, review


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
        trigger: str = "mention",
    ) -> dict:
        """@U老师 讨论入口：登记运行（同工单同问题去重）后执行。

        去重覆盖双击、主动模式重复触发、多标签页 / 两个用户同时提交：第二个请求
        不另起一遍排查、不重复写评论，直接说明结果会回复在同一工单。
        运行状态由 runtime/run_registry 统一维护，异常路径也会标记 failed。

        trigger: 回复来源（mention=用户显式@ / proactive=系统主动介入），
        写入 task_agent_reply_origins 供开发者模式统计。
        """
        t0 = time.perf_counter()

        async def _runner(run):
            async with AsyncExitStack() as cleanup:
                tmp_dirs = cleanup.enter_context(temporary_logs())
                return await self._discuss_impl(
                    cleanup=cleanup,
                    task_id=task_id,
                    query=query,
                    context=context,
                    username=username,
                    is_cancelled=is_cancelled,
                    on_token=on_token,
                    on_rewrite=on_rewrite,
                    run=run,
                    tmp_dirs=tmp_dirs,
                    trigger=trigger,
                )

        def _duplicate(dup):
            return {
                "task_id": task_id,
                "reply": "这个问题我已经在排查了，结果会直接回复在这个工单里，不用重复 @我。",
                "comment_id": None,
                "reasoning_trace": {"duplicate_of": dup.run_id},
                "_trace": self._pop_trace(),
                "_total_ms": round((time.perf_counter() - t0) * 1000),
            }

        return await run_guarded(
            ticket_id=task_id,
            question=query or "",
            kind="proactive" if trigger == "proactive" else "discuss",
            duplicate=_duplicate,
            runner=_runner,
        )

    async def _discuss_impl(
        self,
        task_id: str,
        query: str,
        context: dict,
        cleanup: AsyncExitStack,
        username: str = "",
        is_cancelled=None,
        on_token=None,
        on_rewrite=None,
        run=None,
        tmp_dirs=None,
        trigger: str = "mention",
    ) -> dict:
        """@U老师 讨论：基于讨论历史 + 工单上下文 + 按需附件/历史工单 回复。

        Supervisor 派发能力时的实时进度会通过后端 WS 广播 ai.progress，前端动态
        展示执行过程；最终回复只写纯粹答复（不含过程块）。

        on_token / on_rewrite：可选回调（sync 或 async）。流式出字时逐 token 调用
        on_token；澄清附录等追加正文后调用 on_rewrite(完整正文)。
        """
        t0 = time.perf_counter()
        self._pop_trace()
        proactive = trigger == "proactive"
        if proactive:
            snapshot = (context or {}).get("_proactive_snapshot")
            if not snapshot or str(snapshot["task"]["id"]) != str(task_id):
                return {"reply": "", "comment_id": None}
            if context.get("_proactive_action") == "reply":
                # 保留 run_guarded 的并发保护，但不把内部问题再次交给故障规划器。
                from .discussion_reply import direct_proactive_reply
                from ai.core.llm import get_llm_client
                client = self._llm_client or await get_llm_client()
                draft = await direct_proactive_reply(client, snapshot["task"], context["_direct_material"])
                reply, review = await _review_proactive(context, task_id, draft, "")
                comment_id = await context["_publish_proactive"](reply) if reply else None
                return {"task_id": task_id, "reply": reply, "comment_id": comment_id,
                        "proactive_review": review, "reasoning_trace": {}, "_trace": self._pop_trace(),
                        "_total_ms": round((time.perf_counter() - t0) * 1000)}
            if context.get("_proactive_action") != "investigate":
                return {"reply": "", "comment_id": None}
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
        if proactive:
            from ..services.proactive_api import task_context
            ctx = task_context(snapshot)
        else:
            ctx = await self._load_task_context(task_id)

        # 1b. @# 跨工单引用（L2 注入）：解析用户 query 里 @#编号 引用的历史工单，
        #     预加载其上下文（基本信息 + diagnosis + solution + 讨论评论），
        #     作为"新加入的上下文"注入 prompt。预加载路径（Q3c=B）：不走 Supervisor。
        referenced_tickets = ""
        if query and not proactive:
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

        # 排查进度按工单和所选环境隔离。
        usp_env_id = None
        try:
            raw_env = (context or {}).get("usp_env_id")
            if raw_env is not None and str(raw_env).strip() != "":
                usp_env_id = int(raw_env)
        except (TypeError, ValueError):
            usp_env_id = None

        # 状态折叠与排查各有自己的进度，后台未处理的评论始终按原文参与。
        from ai.agents.AiTaskPlatform.contexts.agent_state import (
            correction_context, discussion_snapshot, load_state, new_discussion,
        )
        investigation = turn = None
        _as_on = False
        if proactive:
            # 复用通过发布前检查的公开快照，禁止回退到本地库或混入后续发言。
            state_block, prior_turns, public_rows, covered = "", [], snapshot["comments"], 0
            correction = None
        else:
            try:
                from ai.config import agent_state_enabled
                _as_on = bool(agent_state_enabled())
                saved = load_state(task_id, include_investigation=True) if _as_on else {}
                state_block, prior_turns, public_rows, covered = discussion_snapshot(task_id, _as_on, usp_env_id, saved=saved)
                correction = saved.get("correction")
                if not isinstance(correction, dict):
                    correction = None
            except Exception as exc:
                logger.warning(f"[discuss] 状态读取失败，回退公开讨论 task={task_id}: {type(exc).__name__}")
                state_block, prior_turns, public_rows, covered = discussion_snapshot(task_id, False)
                correction = None
        correction_block = correction_context(correction)
        comment_lines = render_comment_lines(public_rows)
        discussion_history = "\n".join(comment_lines) or "（暂无讨论）"
        has_discussion = bool(state_block or correction_block or comment_lines)
        logger.info(f"[discuss] task={task_id} 摘要覆盖至={covered} 增量原文={len(comment_lines)}条")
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
        quote = {}
        try:
            from ai.config import discuss_quoted_context_k as _qk
            # 引用只使用当前工单中可公开读取的原文，禁止客户端快照绕过可见性。
            payload = (context or {}).get("quoted_comment")
            qid = (context or {}).get("reply_to") or (payload.get("id") if isinstance(payload, dict) else None)
            quote = load_quoted_comment(qid) if qid else {}
            if quote and str(quote.get("task_id")) == str(task_id):
                quoted_comment = format_quoted_comment_block({"quoted_comment": quote}, k=_qk())
            else:
                quote = {}
        except Exception as _q_e:
            logger.warning(f"[discuss] 引用评论注入失败: {_q_e}")
            quoted_comment = ""

        # 2c. 长期记忆：用户明确「记住 XX」则写入；召回注入 prompt（失败不阻断）。
        memory_block = ""
        saved_memory = ""
        try:
            from ai.agents.AiTaskPlatform.memory import prepare_discuss_memory
            if not proactive:
                memory_block, saved_memory = await prepare_discuss_memory(query or "", task_id)
        except Exception as _m_e:
            logger.warning(f"[discuss] 长期记忆准备失败: {_m_e}")

        # 3. Supervisor 自主调度能力（方案甲全量收敛：图片/日志/代码/历史都由调度 LLM 决定）
        #    替代原先 3a/3b/3c/3d 写死的关键词触发。
        from ai.agents.AiTaskPlatform.capabilities import Supervisor, CapabilityRegistry

        facultative = ""
        review_evidence = []
        reasoning_trace = {}  # 透明化 planning（G6）：记录 Supervisor 的调度 plan/todo
        receipts = {}
        # 澄清闭环（P4）：当 Supervisor 判定需向用户确认关键信息且无子任务可派时为 True
        is_clarify = False
        clarify_questions: list[str] = []
        available_caps = CapabilityRegistry.list_available()  # 含 log_analyze（本版全量收敛）

        files = DiscussionFiles.prepare(ctx, quote)
        # user_query 保留本轮原话，不能覆盖 Supervisor 每步的 query。
        runtime_ctx = {
            "code_context": {},
            "_tmp_dirs": tmp_dirs if tmp_dirs is not None else [],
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
            "is_cancelled": is_cancelled,
            "round_supplements": [],
        }
        if proactive:
            runtime_ctx["public_comments"] = public_rows
        try:
            from ai.agents.AiTaskPlatform.tracing import TraceBus
            runtime_ctx["trace_bus"] = TraceBus()
        except Exception:
            pass
        # @# 确定性引用已在本函数入口预加载注入（Q3c=B 主路径）→ 让大脑不再派发 ticket_ref，
        # 避免对同一个 @#编号 重复注入。只有当入口 query 没有顶层 @#（没有预加载）时，
        # 才保留 ticket_ref 给大脑"按需检索相似工单"（形态 C 大脑决策版）。
        if referenced_tickets or proactive:
            available_caps = [c for c in available_caps if c != "ticket_ref"]
        # memory_store 由入口触发词确定性写入，不让 Supervisor 自行抽取
        available_caps = [c for c in available_caps if c != "memory_store"]
        if "code_search" in available_caps:
            from ..troubleshoot.baseline import ticket_version
            runtime_ctx["ticket_version"] = ticket_version(
                getattr(ctx, "metadata_info", None), getattr(ctx, "collected_info", None))
        files.bind(runtime_ctx, ctx, task_id, comment_lines, self._extract_log_paths)

        if usp_env_id is not None:
            # 声明可用环境，由本轮计划决定是否取证。
            runtime_ctx["usp_ssh_env_id"] = usp_env_id
            from ai.agents.AiTaskPlatform.server_pull.occurrence_resolve import from_structured, from_text_regex

            occurrence, _ = from_structured(ctx.collected_info, getattr(ctx, "occurrence_time", "") or "")
            if not occurrence:
                occurrence, _ = from_text_regex(query, ctx.title, ctx.description, ctx.problem_summary)
            if occurrence:
                runtime_ctx["occurred_at"] = occurrence

        _llm_challenge = False

        # 3.1 构造给调度 LLM 看的能力描述清单（只把"当前可用的、有意义的"交给它）
        #   - 确定性程序护栏：能力所需资源缺失时直接从可用清单剔除，避免 LLM 派发必然失败的能力
        #     （如工单没有日志 → 不提供 log_analyze；没有非图片附件 → 不提供 attachment_parse）。
        guards = {
            "log_analyze": bool(runtime_ctx.get("log_path") or usp_env_id),
            "attachment_parse": any(kind != "image" for kind in files.kinds.values()),
            "image_analyze": "image" in files.kinds.values(),
            "project_info": bool(getattr(ctx, "project_id", "")),
            **{c: usp_env_id is not None for c in _USP_FORENSIC_CAPS},
        }
        removed = [c for c in available_caps if not guards.get(c, True)]
        if removed:
            available_caps = [c for c in available_caps if c not in removed]
            logger.info(f"[discuss] 按资源剔除不可用能力: {removed} 附件数={len(files.files)}")

        # 仅按明确的工单类型限制能力，避免正文中的措辞提前截断取证。
        from ai.agents.AiTaskPlatform.troubleshoot.resolver import declared_kind
        _ticket_kind, _ticket_kind_reason = declared_kind(getattr(ctx, "task_type", "") or "")
        if _ticket_kind == "feature":
            _forensic_like = ("log_analyze",) + _USP_FORENSIC_CAPS
            _removed_for_feature = [c for c in available_caps if c in _forensic_like]
            if _removed_for_feature:
                available_caps = [c for c in available_caps if c not in _forensic_like]
                logger.info(
                    f"[discuss] 需求工单（{_ticket_kind_reason}），剔除取证能力: {_removed_for_feature}"
                )

        has_att = bool(ctx.attachments)
        has_logs = bool(runtime_ctx.get("log_path"))

        known_txt, new_txt = files.known_text, files.new_text
        att_inventory = files.inventory(has_logs)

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

        async def _fit_history(extra: str = "", *, for_plan: bool = False) -> tuple[str, str]:
            parts = [
                ctx.title or "",
                query or "",
                quoted_comment or "",
                memory_block or "",
                referenced_tickets or "",
                user_profile_block or "",
                state_block,
                correction_block,
                extra or "",
            ]
            if for_plan:
                parts.extend([att_inventory, known_txt, new_txt, project_roles, project_catalog])
            desc, disc = await fit_ticket_history(
                description=ctx.description or "",
                comment_lines=comment_lines,
                fixed_text="\n".join(parts),
                llm_client=None if state_block or correction_block else self._llm_client,
            )
            if state_block:
                # 状态在前、原文在后：状态是较早讨论的结论层，原文是最近的逐字记录。
                disc = f"{state_block}\n## 最近讨论（原文）\n{disc}"
            if correction_block:
                disc = f"{correction_block}\n{disc}"
            return desc, disc

        # 3.2b LLM 意图路由（提前到 _fit_history 之前）：
        #      先做意图分类，pure_chat 直接跳过 _fit_history(for_plan=True) 的 LLM 压缩调用，
        is_pure_chat = False
        _cls = None
        from ..troubleshoot.playbook import guide_index, guidance, terminal_context, native_command, TERMINAL_RULE
        if query:
            try:
                from ai.agents.AiTaskPlatform.capabilities import Router
                _cls = await Router.classify_full(
                    llm_client=self._llm_client,
                    query=f"工单主题（仅作背景）：{ctx.title or ''}\n本轮发言：{query}",
                    has_attachments=has_att,
                    has_logs=has_logs,
                    guide_index=guide_index(),
                )
                if _cls:
                    is_pure_chat = _cls["intent"] == "pure_chat"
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

        route = _cls or {}
        intent = route.get("intent")
        platform = bool(route.get("platform")) if route else self._is_platform_ticket(ctx)
        runtime_ctx["guidance"] = "" if platform else guidance(_cls)
        if intent == "howto":
            available_caps = _method_only_caps(runtime_ctx, available_caps)
        cap_hint = ", ".join(available_caps) or "（无可用能力）"
        _role_q = intent == "project_role" and not _llm_challenge
        workflow = ""
        workflow_only = bool(_cls and _cls["intent"] == "workflow" and trigger != "proactive")
        is_pure_chat = is_pure_chat or workflow_only
        if query and trigger != "proactive" and (not _cls or workflow_only or _cls.get("also_workflow")):
            from ..contexts.ticket_workflow import load_workflow
            workflow = await load_workflow(task_id, username)
            runtime_ctx["workflow"] = workflow
            runtime_ctx["workflow_only"] = workflow_only

        _ask_reanalyze_log = bool(_llm_challenge)
        required_steps = _discussion_requirements(
            runtime_ctx, query, quoted_comment, files.quoted_paths,
            files.kinds, files.images, _ask_reanalyze_log,
            intent=intent, all_images=route.get("all_images", False),
        )
        if not workflow_only and (runtime_ctx.get("requested_images") or _llm_challenge):
            is_pure_chat = _role_q = False
        if _role_q and not workflow_only:
            facultative = f"{project_roles}\n仅依据项目主数据回答已登记的项目角色。"
            is_pure_chat = False

        # 3.3 构造 Supervisor 规划上下文（pure_chat / 角色问句短路时跳过，省一次 LLM 压缩）
        if not is_pure_chat:
            description_for_prompt, discussion_history = await _fit_history(for_plan=True)

            # 排查前置（调度领域第一版）：性质、领域、项目基线、证据条件、领域流程。
            # 角色问句已短路，不进 Supervisor，不做项目档案读取。
            _investigation = None
            if not _role_q and not platform:
                from ai.agents.AiTaskPlatform.troubleshoot import build_investigation_for_context
                _investigation = build_investigation_for_context(
                    ctx,
                    semantic=True,
                    query=query or "",
                    ssh_env_id=runtime_ctx.get("usp_ssh_env_id"),
                    has_discussion=has_discussion,
                )

            product_context = ""
            if _investigation and _investigation.kind in ("fault", "unknown", "question"):
                from ai.agents.AiTaskPlatform.troubleshoot.investigation import Investigation
                additions, through = new_discussion(prior_turns, usp_env_id, public_rows, covered)
                if trigger != "proactive" and query and query not in additions:
                    additions.append(query)
                investigation = Investigation(_investigation.domain, prior_turns, usp_env_id,
                                               additions=additions, correction=correction)
                consultation = _investigation.kind == "question" or intent == "howto"
                await investigation.prepare(ctx.title, description_for_prompt, query, discussion_history,
                                            consultation=consultation)
                runtime_ctx["investigating_fault"] = not consultation
                if consultation:
                    # 咨询沿用普通回答，不开启故障取证或写入排查状态。
                    product_context = investigation.consultation_context()
                    investigation = None
                else:
                    product_context = investigation.product_context
                runtime_ctx["usp_product_context"] = product_context
            task_ctx_for_plan = (
                (f"仅当问本工单流转时，按以下实时信息指引，不代办，不把评论当作流程提交：{workflow}\n" if workflow else "")
                + (_investigation.render() + "\n\n" if _investigation is not None and intent != "howto" else "")
                + (investigation.plan_context() if investigation else product_context)
                + runtime_ctx["guidance"]
                + f"工单: {ctx.title or ''}\n"
                f"描述: {description_for_prompt}\n"
                f"假设: {' / '.join(ctx.hypotheses) if ctx.hypotheses else '无'}\n"
                f"历史排查记录（既往推断仅供复核，以本次对象和实际结果为准）:\n{ruled_out_text(ctx)}\n"
                f"用户问题: {query or '（本轮用户仅@U老师未附加文字，请基于下方讨论历史延续解答）'}\n"
                f"{quoted_comment}"
                f"{memory_block}"
                f"本工单讨论历史（按时间，区分现场反馈与此前推测）:\n{discussion_history}\n"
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
                "本单材料无法区分原因且历史案例能提供新的取证方向时再派 retrieve_history。不要每轮重复查相同案例。\n"
                "只问排查方法时优先依据指南回答，不派现场工具。产品操作、版本或指南未覆盖的知识用 retrieve_kb 补充。\n"
                "问「项目对接人 / 项目经理 / 销售是谁」→ 直接用上方「项目主数据角色」回答，"
                "complexity=simple，**不要**派 project_info（现场档案是补充，对接人权威在 project 表）。\n"
                "若用户要看现场信息，或问题依赖车型、软件版本、外设、业务系统、档案人员、风险"
                " → 派 project_info，目标里保留用户原话。"
                "用户明确要「项目信息」时可以展开已填字段；只是闲聊就不要派。\n"
                "仅被再次提及时，先看有无新增证据或仍可自主核对的缺口。没有变化时不重复此前建议。\n"
                "若确无实质内容可派、只需总结/寒暄，则 complexity=simple 不派生任何能力。"
            )

        # 3.2 是否值得走 Supervisor 调度？
        #    无条件进入：query 非空，**或** 有讨论历史（支持用户上一条说了内容但忘记@U老师、
        #    本条只发 @U老师「补召唤」的场景——此时 query 为空也要基于讨论历史解答）。
        #    由 Supervisor「大脑」自行判断要不要派发能力（知识库 retrieve_kb / 历史 / 日志 /
        #    图片 / 代码）还是 complexity=simple 直接回复。纯闲聊由上面 3.2b 的 Router
        #    （is_pure_chat）把关，不进 Supervisor。
        need_supervisor = bool(query) or has_discussion or bool(quoted_comment)

        # 角色问句已有主数据，不再进 Supervisor（_role_q 在上面 3.0 已判定）
        if _role_q:
            need_supervisor = False

        if need_supervisor and available_caps and not is_pure_chat:
            supervisor = Supervisor(llm_client=self._llm_client, investigation=investigation)

            # 实时进度流（改造点 G6.5 / 动态执行过程）：
            #  - 每项能力 running/done 时，通过后端 WS 广播 ai.progress，前端边跑边展示；
            #  - 同时把最新状态累积到 reasoning_trace.todo（供最终返回 + 失败保底）。
            # 运行标识来自 run_registry（与去重、排队、状态查询同一实体）
            run_id = run.run_id if run is not None else f"{task_id}:{int(time.time() * 1000)}"
            _live_todo: dict[str, dict] = {}
            _emit_progress = None if proactive else _build_progress_emitter(
                task_id=task_id, run_id=run_id, live_todo=_live_todo,
                trace_bus=runtime_ctx.get("trace_bus"),
            )

            # 现场机排队可见化：主机队列的等待/拿到事件挂到过程区（见 server_pull/host_queue.py）。
            # 别的工单正在扫同一台机器时，这里能看到「等待现场机空闲（前方 N 个查询）」，
            # 而不是无解释地转圈。
            def _add_host_wait(description: str) -> None:
                row = {
                    "id": "host_wait",
                    "description": description,
                    "status": "in_progress",
                    "capability": "ssh",
                    "phase": "running",
                }
                _live_todo["host_wait"] = row
                _emit_progress(row)

            def _complete_host_wait(description: str, result_summary: str) -> None:
                row = _live_todo.get("host_wait")
                if not row or row.get("status") == "completed":
                    return
                row.update(status="completed", phase="done")
                if result_summary:
                    row.update(description=description, result_summary=result_summary)
                else:
                    row.update(result_summary=description)
                _emit_progress(row)

            completed_todos = []
            if not proactive:
                attach_host_queue_progress(
                    run, add_wait=_add_host_wait, complete_wait=_complete_host_wait,
                )
                # 先登记收尾，确保显式提问在超时、异常和取消时也能关闭进度。
                cleanup.push_async_callback(_broadcast_ai_progress_await, task_id, run_id, completed_todos, "done")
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

            # 把进度回调注入运行时上下文，供子 Agent（如 LogSubAgent）内部上报子步骤
            if not proactive:
                runtime_ctx["progress_emitter"] = _emit_progress

            sup_result = await supervisor.run(
                task_context=task_ctx_for_plan,
                available_caps=available_caps,
                runtime_ctx=runtime_ctx,
                on_progress=_emit_progress,
                required_steps=required_steps,
            )
            has_logs = bool(runtime_ctx.get("log_paths") or runtime_ctx.get("log_path"))
            # 把各能力结果拼进 facultative
            if sup_result.get("results"):
                for cap_name, res in sup_result["results"].items():
                    if cap_name.split("#")[0] in _USP_FORENSIC_CAPS and isinstance(res, dict) and res.get("ok"):
                        receipt = (res.get("meta") or {}).get("evidence")
                        if receipt:
                            receipts[cap_name] = receipt
                    if isinstance(res, dict) and res.get("text"):
                        # 只用本轮成功的公开取证文本，排除规划指令、旧讨论及私有代码上下文。
                        if (trigger == "proactive" and res.get("ok")
                                and cap_name.split("#")[0] in (*_USP_FORENSIC_CAPS, "log_analyze",
                                                              "retrieve_kb", "image_analyze", "attachment_parse")):
                            review_evidence.append(f"[{cap_name}] {res['text'][:1500]}")
                        from ai.agents.AiTaskPlatform.troubleshoot.investigation import TOOLS
                        label = TOOLS.get(cap_name.removesuffix("#1"), cap_name)
                        if cap_name.endswith("#1"):
                            label += f"（前次 {cap_name}）"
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
                        if cap_name == "log_analyze" and has_logs:
                            facultative += (
                                f"\n[日志分析失败说明] 本轮有日志文件，分析未完成："
                                f"{res.get('error') or '未知错误'}。请保留已有证据和失败边界。\n"
                            )

            # 机制层说明（配额拦下等）统一从这里进正文。
            # 原来它只写进 run() 的 final_text，而 discuss_flow 从不读 final_text
            # → 这句「已达上限、请给出有界结论」从没到过模型（docstring 写着「必须进正文」）。
            _mech_note = (sup_result.get("note") or "").strip()
            if _mech_note:
                facultative += f"\n[机制说明]\n{_mech_note}\n"

            if ctx.attachments and "log_analyze" not in available_caps:
                facultative += f"\n[附件清单]\n{att_inventory}\n"

            self._add_trace(self.NODE_ATTACHMENT, "ok",
                            output={"supervisor_caps": list(sup_result.get("results", {}).keys())})

            # 透明化 planning（G6）：把 Supervisor 的调度决策、plan、todo 暴露给前端
            # 保留执行结果摘要，同时合并实时进度和子任务。
            todos = {item["id"]: item for item in sup_result.get("todo", [])}
            for tid, live in _live_todo.items():
                todos[tid] = {**todos.get(tid, {}), **live}
            final_todo = list(todos.values())
            reasoning_trace = {
                "complexity": sup_result.get("complexity"),
                "plan": sup_result.get("plan", []),
                "todo": final_todo,
                # 首轮只记录派发决策，草稿不能覆盖工具回传后的实际判断。
                "decision": {k: v for k, v in (sup_result.get("_decision") or {}).items() if k != "assessment"},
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

            # 排查回复由证据校验器选取一个仍需澄清的问题，普通讨论沿用原有结尾提问。
            clarify_questions = (sup_result.get("questions") or []) if sup_result.get("ask_user") else []
            results = sup_result.get("results") or {}
            if investigation and investigation.handles(results):
                turn = investigation.collect(results, proactive=proactive)
                turn["through"] = through
                reasoning_trace["investigation"] = dict(turn)
                if investigation.scope == "usp" and not investigation.assessment.get("stale"):
                    reasoning_trace["scheduling"] = investigation.expert.decision(
                        turn.get("observed_step"), turn.get("step"))
                    if execution := investigation.execution():
                        reasoning_trace["scheduling"]["execution"] = execution
            elif clarify_questions:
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
            completed_todos.extend(final_todo)

            updates = files.memory_updates(sup_result.get("results") or {})
            if updates and not proactive and not (run and run.superseded):
                try:
                    from ai.core.task_adapter import update_attachment_analysis
                    update_attachment_analysis(task_id, updates)
                except Exception as exc:
                    logger.warning(f"[discuss] 写回附件记忆失败: {exc}")

        # 证据边界共用，只有调度排查回退时才带入候选流程。
        if not turn and investigation and investigation.scope not in ("other", "unknown"):
            facultative += investigation.fallback_context()
        guard = investigation.reply_guard(questions=clarify_questions, history=discussion_history) if turn else None
        if guard and not guard.needs_citation(self._llm_client):
            # 纯讨论已在规划阶段给出建议，不再构造一份不会使用的提示或压缩历史。
            from ai.agents.AiTaskPlatform.runtime.inject_mailbox import drain
            runtime_ctx["round_supplements"].extend(await drain(task_id, final=True))
            history, options = discussion_history, {}
        else:
            if turn:
                facultative += investigation.reply_context(clarify_questions)
            light = workflow_only or (is_pure_chat and not (referenced_tickets or quoted_comment or saved_memory))
            if not light and not facultative and intent in {"image_analysis", "attachment_analysis", "log_analysis"}:
                facultative = attachment_hint(len(files.files))
            if workflow_only:
                # 流转依据来自实时快照，近期讨论仅用于理解指代，不触发长历史压缩。
                description, history = "", "\n".join(comment_lines[-5:])[-1500:]
            else:
                description, history = await _fit_history("" if light else facultative)
            # 复查参数不影响历史压缩阈值，也不拼进可引用的工具原文。
            if receipts and not light and not platform:
                if not runtime_ctx["guidance"]:
                    runtime_ctx["guidance"] = "\n" + TERMINAL_RULE + "\n"
                runtime_ctx["terminal_context"] = "".join(
                    f"{name} {scope}" for name, r in receipts.items() if (scope := terminal_context(r))
                )
            options = await build_reply_prompt(
                ctx, query, light=light, platform=not light and platform,
                description=description, history=history, quote=quoted_comment, references=referenced_tickets,
                evidence=facultative, task_id=task_id, runtime=runtime_ctx, proactive=trigger == "proactive",
                profile=user_profile_block, memory=memory_block, roles=project_roles,
            )
        # 私有代码证据不进入历史压缩、工具文本、进度、引文范围或工单状态。
        from ..capabilities.tools.code_search import private_context
        code = runtime_ctx["code_context"]
        internal = private_context(code) if options else ""
        if internal:
            options["prompt"] += "\n" + internal
        t_llm = time.perf_counter()
        # 主动介入只发布通过发布检查的完整评论，避免流中断时留下半条回复。
        if trigger != "mention":
            on_token = on_rewrite = None
        if guard:
            if internal:
                guard.code_evidence = code["runtime"].evidence
            pending = runtime_ctx["round_supplements"][len(investigation.supplements):]
            draft = await guard.reply(self._llm_client, options, sup_result.get("results") or {}, pending=bool(pending))
            if guard.audit["mode"] == "deferred":
                turn["correction_revision"] = None
                from ai.agents.AiTaskPlatform.runtime.inject_mailbox import put
                for text in pending:
                    await put(task_id, text)
            reasoning_trace["investigation"]["validation"] = guard.audit
            if guard.audit.get("clarification"):
                reasoning_trace.update(clarify=True, questions=[guard.audit["action"]])
            turn.update({key: guard.audit[key] for key in ("action", "target", "comparison")})
            if guard.audit["verified_source"]:
                turn["verified_source"] = guard.audit["verified_source"]
                if guard.verified_fingerprint not in turn["fingerprints"]:
                    turn["fingerprints"].append(guard.verified_fingerprint)
            # 追规失败时 guard 会为显式提问生成解释，主动介入不能把它作为有效答复。
            if trigger == "proactive" and guard.stale:
                draft = ""
            await _emit_discuss_hook(on_token, draft)
        elif internal:
            # 先审查整段再发出首个 token，避免未审原文通过 SSE 提前公开。
            from ai.core.code_intel.guard import sanitize_output
            draft = await stream_reply(self._llm_client, options, None, None)
            draft, _ = sanitize_output(draft, code["runtime"].evidence)
            await _emit_discuss_hook(on_token, draft)
        else:
            draft = await stream_reply(self._llm_client, options, on_token, on_rewrite)
        reply = finish_reply(draft, query, facultative, history,
                             clarify_questions if is_clarify else [], saved_memory, workflow=workflow,
                             investigating_fault=bool(runtime_ctx.get("investigating_fault")), trigger=trigger)
        if turn:
            if turn.get("action") and turn["action"] not in reply:
                turn["action"] = turn["target"] = turn["comparison"] = None
            if guard:
                routes = [r for r in guard.audit.get("conditional_routes", [])
                          if f"若{r['when']}，{r['check']}" in reply]
                if routes:
                    turn["conditional_routes"] = routes
                notes = guard.audit.get("exclusions")
                if notes:
                    turn["exclusions"] = notes
            reasoning_trace["investigation"].update(turn)
            reasoning_trace["investigation"]["assessment"] = {
                "scope": investigation.scope, "step": turn.get("step"),
                "reply": reply, "check": turn.get("action"),
            }
        if receipts:
            reasoning_trace["usp_evidence"] = [{k: v for k, v in r.items() if k not in ("command", "args")}
                                               for r in receipts.values()]
        if (guard and turn.get("action") and not is_clarify and not reasoning_trace.get("clarify")
                and guard.audit.get("mode") != "deferred"):
            command = native_command(guard.terminal, runtime_ctx["guidance"], list(receipts.values()))
            if command:
                reply += f"\n\n```bash\n{command}\n```"
        review = None
        if proactive:
            if guard and guard.stale:
                reply = None
            reply, review = await _review_proactive(context, task_id, reply, "\n".join(review_evidence))
        self._add_trace(self.NODE_LLM, "ok" if draft.strip() else "error",
                        output={"reply_chars": len(reply), "streamed": True},
                        elapsed_ms=round((time.perf_counter() - t_llm) * 1000))
        if reply and reply != draft:
            await _emit_discuss_hook(on_rewrite, reply)

        # 客户端断开后仍保存已完成的回复，主动介入仍须通过发布检查。
        if await _client_cancelled(is_cancelled):
            logger.info(f"[discuss] 客户端已离开，仍写入评论 task={task_id}")
        comment_id = None
        if reply:
            from ..contexts.comments import StaleDiscussion
            try:
                if proactive:
                    comment_id = await context["_publish_proactive"](reply)
                else:
                    comment_id = self._add_diagnosis_comment_short(
                        int(task_id), reply, trigger=trigger or "mention", expected_revision=ctx.discussion_revision,
                    )
            except StaleDiscussion:
                reply = "讨论内容已修改或删除，本次回复未发布，请重新 @我。"
                await _emit_discuss_hook(on_rewrite, reply)
                return {"task_id": task_id, "reply": reply, "comment_id": None, "stale_discussion": True,
                        "reasoning_trace": {}, "_trace": self._pop_trace(),
                        "_total_ms": round((time.perf_counter() - t0) * 1000)}
            except Exception as e:
                logger.warning(f"[discuss] 写评论失败 task={task_id}: {e}")

        if comment_id and _as_on and turn and investigation.should_save(turn, guard):
            try:
                from ai.agents.AiTaskPlatform.contexts.agent_state import save_investigation
                # 使用发布时校验过的快照，状态读取降级时也保留版本保护。
                save_investigation(task_id, comment_id, turn, ctx.discussion_revision)
            except Exception as exc:
                logger.warning(f"[discuss] 取证索引保存失败 task={task_id}: {type(exc).__name__}")

        # 5.1 回复已落库 → 异步刷新工单状态（把新讨论折叠进结构化状态）。
        #     走 Redis 队列，不给用户回复加延迟；入队失败只告警，下次 @ 自然重试。
        try:
            from ai.config import agent_state_enabled as _as_on_en
            if comment_id and _as_on_en():
                from ai.agents.AiTaskPlatform.services.agent_state_worker import (
                    enqueue_ticket_state,
                )
                await enqueue_ticket_state(task_id)
        except Exception as _as_e:
            logger.warning(f"[discuss] 状态刷新入队失败 task={task_id}: {_as_e}")

        total_ms = round((time.perf_counter() - t0) * 1000)
        return {
            "task_id": task_id,
            "reply": reply.strip(),
            "comment_id": comment_id,
            **({"proactive_review": review} if review is not None else {}),
            "reasoning_trace": reasoning_trace,  # 透明化 planning（G6）
            "_trace": self._pop_trace(),
            "_total_ms": total_ms,
        }
