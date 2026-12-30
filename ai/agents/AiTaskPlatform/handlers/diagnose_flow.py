"""诊断报告流程（[帮我分析] 按钮）— 从 pipeline.py 拆分出的 Mixin

含 AiTaskAgent 的 diagnose 方法（保持 self.xxx 调用不变，仅拆分文件）。
diagnose = 全量通盘：读评论 + Discovery/日志分析 + 历史/平台检索 → 一次性报告（不落库）。
"""

import asyncio
import json
import re
import time
from pathlib import Path

from ai.core.logging import get_logger
from ai.agents.AiTaskPlatform.prompts import (
    DIAGNOSE_USER_TEMPLATE,
    select_system_prompt as _select_system_prompt,
)
from ai.agents.AiTaskPlatform.contexts import build_task_ctx, build_img_ctx
from ai.agents.AiTaskPlatform.runtime.host_progress import attach_host_queue_progress
from ai.agents.AiTaskPlatform.runtime.run_guard import run_guarded
# 复用 discuss 的进度广播封装（同一语义：事件封套 phase 只 running，收尾单独 done）
from ai.agents.AiTaskPlatform.handlers.discuss_flow import (
    _broadcast_ai_progress,
    _broadcast_ai_progress_await,
)

logger = get_logger("TASK_AGENT")
_MAX_DIAGNOSE_LOG_FILES = 3


def _merge_log_results(log_paths, results):
    has_evidence = False
    parts = []
    primary_result = None
    for path, result in zip(log_paths, results):
        name = Path(path).name
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, Exception):
            logger.warning("[diagnose] 日志文件 %s 分析异常: %s", name, result)
            parts.append(f"【查询失败】{name} 的分析未完成。")
            continue

        has_logs, summary, sub_result = result
        if has_logs and summary:
            has_evidence = True
            parts.append(f"【日志文件: {name}】\n{summary}")
        else:
            parts.append(f"【证据不足】{name} 未返回可用的分析结果。")
        if primary_result is None and sub_result is not None:
            primary_result = sub_result

    skipped = log_paths[len(results):]
    if skipped:
        names = "、".join(Path(path).name for path in skipped[:5])
        more = "等" if len(skipped) > 5 else ""
        parts.append(f"【未覆盖】受本轮文件数上限限制，未分析 {len(skipped)} 份日志（{names}{more}）。")
    return has_evidence, "\n\n".join(parts), primary_result


class _DiagProgress:
    """diagnose 过程区进度：按固定阶段累积 todo 并广播 ai.progress 到工单 WS 房间。

    与 discuss 同语义（见 memory：ai-progress-envelope-vs-item-phase）：
      - 事件封套 phase 只发 running，逐阶段更新单项 status/phase，前端实时看到"正在做哪一步"；
      - 收尾单独发一次 done（await 确保送达），前端据此收起过程区。
    """

    def __init__(self, task_id: str, run_id: str):
        self._task_id = task_id
        self._run_id = run_id
        self._todos: list[dict] = []
        self._idx: dict[str, dict] = {}

    def snapshot(self) -> list[dict]:
        from ai.agents.AiTaskPlatform.tracing import nest_progress_todos
        return nest_progress_todos([dict(t) for t in self._todos])

    def seed(self, key: str, description: str, capability: str = "") -> None:
        """仅登记首个「进行中」待办项，不广播。

        首个 running 需由调用方用 await 版本确定性送达，前端才会建立执行过程区
        （与 discuss 同理：若首个 running 走 fire-and-forget 丢失，前端只收到收尾
        done 时过程区恒不显示）。
        """
        todo = {
            "id": key,
            "description": description,
            "status": "in_progress",
            "capability": capability,
            "phase": "running",
        }
        self._idx[key] = todo
        self._todos.append(todo)

    def _emit(self, phase: str = "running") -> None:
        try:
            _broadcast_ai_progress(self._task_id, self._run_id, self.snapshot(), phase)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[diagnose] ai.progress 广播失败 phase={phase} task={self._task_id}: {e}")

    def add(self, key: str, description: str, status: str = "in_progress", capability: str = "", result_summary: str = "") -> None:
        """新增一个待办项（或更新已有项描述），并广播当前快照。"""
        todo = self._idx.get(key)
        if todo is None:
            todo = {
                "id": key,
                "description": description,
                "status": status,
                "capability": capability,
                "phase": "running" if status == "in_progress" else "done",
            }
            self._idx[key] = todo
            self._todos.append(todo)
        else:
            todo["description"] = description
        if result_summary:
            todo["result_summary"] = result_summary[:80]
        self._emit("running")

    def done(self, key: str, description: str | None = None, result_summary: str = "") -> None:
        """把指定待办项标记完成，并广播当前快照。"""
        todo = self._idx.get(key)
        if todo is None:
            # 兜底：没 add 过就直接补一条完成态（防御乱序）
            todo = {"id": key, "description": description or key,
                    "status": "completed", "capability": "", "phase": "done"}
            self._idx[key] = todo
            self._todos.append(todo)
        else:
            todo["status"] = "completed"
            todo["phase"] = "done"
            if description:
                todo["description"] = description
        if result_summary:
            todo["result_summary"] = result_summary[:80]
        self._emit("running")

    def update(self, key: str, description: str | None = None, result_summary: str = "") -> None:
        """更新待办项描述/结果（不改动状态），用于子步骤进度刷新。"""
        todo = self._idx.get(key)
        if todo is None:
            return
        if description:
            todo["description"] = description
        if result_summary:
            todo["result_summary"] = result_summary[:80]
        self._emit("running")

    async def finish(self) -> None:
        """收尾：把残留 in_progress 归一化为 completed 并广播 done（await 确保送达）。"""
        for todo in self._todos:
            if todo.get("status") == "in_progress":
                todo["status"] = "completed"
            if todo.get("phase") in ("running", "in_progress"):
                todo["phase"] = "done"
        try:
            await _broadcast_ai_progress_await(self._task_id, self._run_id, self.snapshot(), "done")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[diagnose] ai.progress 收尾广播失败 task={self._task_id}: {e}")



def _discovery_to_text(triage_result: dict) -> str:
    """把 triage(Discovery) 的结构化结果转成给诊断 LLM 看的文本。"""
    if not triage_result:
        return ""
    parts = ["【日志 Discovery 摘要】"]

    mod = triage_result.get("module") or {}
    if mod.get("name"):
        parts.append(f"日志所属模块: {mod['name']}")

    guide = triage_result.get("guide") or {}
    routed = guide.get("routed") or {}
    if routed.get("category", {}).get("name"):
        parts.append(f"手册路由: 产品类别={routed['category']['name']}, "
                     f"命中手册数={len(routed.get('selected') or [])}")

    scenario = triage_result.get("scenario") or {}
    if scenario.get("name"):
        parts.append(f"场景分类: {scenario['name']} (置信度 {scenario.get('confidence', 0)})")
        if scenario.get("template_hint"):
            parts.append(f"排查模板提示: {scenario['template_hint']}")

    # —— 错误级别统计优先（先看日志到底有没有 ERROR 输出，再谈稀有信号词）——
    lv = triage_result.get("level_dist") or {}
    if lv:
        if lv.get("has_error"):
            parts.append(
                f"错误级别分布: ERROR={lv.get('ERROR', 0)}, "
                f"WARNING={lv.get('WARNING', 0)}, FATAL={lv.get('FATAL', 0)}, "
                f"INFO={lv.get('INFO', 0)} (错误占比 {lv.get('err_ratio', 0)}%)"
            )
        else:
            parts.append(
                f"未发现 ERROR/WARNING 输出 (仅 {lv.get('INFO', 0)} 条 INFO, "
                f"共 {lv.get('total_tagged', 0)} 条带级别标注)"
            )

    top_errs = triage_result.get("top_errors") or {}
    primary = top_errs.get("primary") or []
    warning = top_errs.get("warning") or []
    has_err = top_errs.get("has_error", False)
    if primary:
        if has_err:
            # 存在 ERROR：ERROR 根因优先呈现（明确标注），WARNING 作为次生信号
            te = ", ".join(f"「{e['code']}」({e['count']})" for e in primary[:6])
            parts.append(f"⚠️ ERROR 根因 (优先): {te}")
            if warning:
                tw = ", ".join(f"「{e['code']}」({e['count']})" for e in warning[:5])
                parts.append(f"WARNING 次生信号: {tw}")
        else:
            # 无 ERROR：退而用 WARNING 作为主信号
            te = ", ".join(f"「{e['code']}」({e['count']})" for e in primary[:6])
            parts.append(f"高频异常信号 (无ERROR，以WARNING为主): {te}")

    signals = triage_result.get("signals") or []
    if signals:
        top = ", ".join(f"{s['name']}({s['count']})" for s in signals[:8])
        parts.append(f"Top 信号: {top}")

    hw = triage_result.get("hot_windows") or []
    if hw:
        w = hw[0]
        parts.append(f"异常最密集时段: {w.get('start')}~{w.get('end')} ({w.get('count')} 条)")

    ent = triage_result.get("entities") or {}
    robots = ent.get("robots") or []
    if robots:
        parts.append("该时段活跃车型: " + ", ".join(f"{r['id']}({r['count']})" for r in robots[:5]))

    facts = triage_result.get("facts") or {}
    if facts.get("time_start") and facts.get("time_end"):
        parts.append(f"日志时间范围: {facts['time_start']} ~ {facts['time_end']}")

    return "\n".join(parts)


class DiagnoseFlow:
    # ============================================================
    # diagnose — 诊断报告（[帮我分析] 按钮）
    # ============================================================

    async def _diag_reference(self, query: str, kind: str) -> str:
        """空命中取决于检索器返回的记录，不从文档正文推断。"""
        from ..retrieval.retrieval_utils import format_retrieval_results
        try:
            if kind == "ai_kb":
                from ai.core.kb_retrieval import NO_HIT_TEXT
                text = await self._retriever.retrieve_ai_kb(query, top_k=6)
                return text[:1200] if text and text != NO_HIT_TEXT else ""
            retrieve = getattr(self._retriever, f"retrieve_{kind}")
            rows = await retrieve(query, top_k=3)
            records = [row for row in rows or [] if (getattr(row, "content", None) or "").strip()]
            return format_retrieval_results(records, kind)[:1000] if records else ""
        except Exception as exc:
            logger.warning("[diagnose] %s 检索不可用: %s", kind, type(exc).__name__)
            return ""

    async def _diag_load_discussion(self, task_id) -> str:
        """读取讨论评论（独立只读）。"""
        try:
            return self._load_discussion(task_id, limit=20)
        except Exception:
            return ""

    async def diagnose(self, task_id: str, username: str = "") -> dict:
        """「帮我分析」入口：登记运行（同工单只跑一个）后执行。

        两个用户同时点、或多开标签页重复点，第二下不再另起一遍分析，直接提示
        正在分析。运行状态由 runtime/run_registry 统一维护，异常路径标记 failed。
        """
        t0 = time.perf_counter()

        async def _runner(run):
            return await self._diagnose_impl(task_id=task_id, username=username, run=run)

        def _duplicate(dup):
            return {
                "task_id": task_id,
                "root_cause_analysis": "",
                "suggested_actions": [],
                "references": [],
                "confidence": 0.0,
                "needs_more_info": False,
                "missing_info": [],
                "attachment_analysis": {"has_logs": False, "summary": ""},
                "history_found": False,
                "report_md": "该工单的分析正在进行中，完成后刷新即可看到结果。",
                "duplicate_of": dup.run_id,
                "_trace": self._pop_trace(),
                "_total_ms": round((time.perf_counter() - t0) * 1000),
            }

        return await run_guarded(
            ticket_id=task_id,
            question="__diagnose__",
            kind="diagnose",
            duplicate=_duplicate,
            runner=_runner,
        )

    async def _diagnose_impl(self, task_id: str, username: str = "", run=None) -> dict:
        """综合附件、讨论、历史和候选机制生成报告；只保存诊断摘要。"""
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
                logger.warning(f"[diagnose] 用户画像解析失败(降级无画像): user={username}, err={e}")

        # 过程区进度：与 discuss 同款 ai.progress（事件封套只 running，收尾 done），
        # 让 [帮我分析] 也能在讨论区上方实时看到 AI 正在执行哪一步（像 @AI 讨论一样）。
        # 运行标识来自 run_registry（与去重、排队、状态查询同一实体）
        run_id = run.run_id if run is not None else f"{task_id}:{int(time.time() * 1000)}"
        prog = _DiagProgress(task_id, run_id)
        # 首个 running 必须 await 确定性送达 → 前端才建立「执行过程区」；
        # 否则只收到收尾 done 时过程区恒不显示（与 discuss 首条 running 同等处理）。
        prog.seed("planning", "正在加载工单上下文并规划分析", capability="planning")
        await _broadcast_ai_progress_await(task_id, run_id, prog.snapshot(), "running")

        # 现场机排队可见化：主机队列的等待/拿到事件挂到过程区（见 server_pull/host_queue.py）
        def _add_host_wait(description: str) -> None:
            prog.add("host_wait", description, capability="ssh")

        def _complete_host_wait(description: str, result_summary: str) -> None:
            prog.done("host_wait", description, result_summary=result_summary)

        attach_host_queue_progress(
            run, add_wait=_add_host_wait, complete_wait=_complete_host_wait,
        )

        # 1. 加载工单上下文
        t1 = time.perf_counter()
        context = await self._load_task_context(task_id)
        prog.done("planning", "已加载工单上下文")
        self._add_trace(self.NODE_LOAD_CONTEXT, "ok",
                        input={"task_id": task_id},
                        output={"has_title": bool(context.title),
                                "has_problem_summary": bool(context.problem_summary)},
                        elapsed_ms=round((time.perf_counter() - t1) * 1000))

        memory_block = ""
        try:
            from ai.agents.AiTaskPlatform.memory import prepare_diagnose_memory
            recall_q = " ".join(filter(None, [
                context.title or "",
                context.problem_summary or "",
                (context.description or "")[:200],
            ]))
            memory_block = await prepare_diagnose_memory(recall_q)
        except Exception as _m_e:
            logger.warning(f"[diagnose] 长期记忆召回失败: {_m_e}")

        # 2. 附件分析（能力一：日志/非日志/图片 并行分析，改造点 B / G2）
        t2 = time.perf_counter()
        prog.add("attachment", "分析附件与日志", capability="log_analyze")
        att_has_logs = False
        att_log_summary = ""
        log_sub_result = None
        _tmp_dirs: list[str] = []
        try:
            if context.attachments:
                # 2a. 日志文件提取（压缩包自动解压；带 task_id 落到稳定日志缓存目录跨讨论复用）
                log_paths, _tmp_dirs = self._extract_log_paths(
                    context.attachments,
                    task_id=getattr(context, "task_id", "") or "",
                )
                if log_paths:
                    from ai.agents.AiTaskPlatform.log_analyzer.sub_agent import order_logs_for_analysis
                    log_paths = order_logs_for_analysis(
                        log_paths,
                        " ".join(filter(None, [
                            context.problem_summary or "",
                            context.title or "",
                            (context.description or "")[:400],
                        ])),
                    )

                from ai.agents.AiTaskPlatform.server_pull.occurrence_resolve import from_structured, from_text_regex

                log_occurrence, _ = from_structured(context.collected_info, context.occurrence_time)
                if not log_occurrence:
                    log_occurrence, _ = from_text_regex(context.title, context.description, context.problem_summary)

                # ── 并行任务定义 ──────────────────────────────────────────
                async def _analyze_single_log(
                    log_path: str, task_ctx: dict, question: str,
                ) -> tuple[bool, str, dict]:
                    from ai.agents.AiTaskPlatform.capabilities.tools.log_analyze import LogAnalyzeCapability

                    def _sub_progress(payload: dict) -> None:
                        pid = payload.get("id", "")
                        if not pid.startswith("log_r"):
                            return
                        sub_key = f"log_{Path(log_path).name}_{pid}"
                        desc = payload.get("description", "")
                        summary = payload.get("result_summary", "")
                        if payload.get("status") == "in_progress":
                            prog.add(sub_key, desc, capability="log_analyze", result_summary=summary)
                        elif payload.get("status") == "completed":
                            prog.done(sub_key, desc, result_summary=summary)

                    result = await LogAnalyzeCapability()(
                        log_path=log_path,
                        task_context=task_ctx,
                        query=question,
                        occurred_at=log_occurrence,
                        progress_emitter=_sub_progress,
                    )
                    if result.ok and result.text:
                        return True, result.text, result.meta

                    # 诊断报告仍可使用本地确定性扫描结果，模型没得出结论时也有证据可展示。
                    from ai.agents.AiTaskPlatform.log_analyzer.triage import run_triage
                    discovery = _discovery_to_text(run_triage(log_path, user_question=question))
                    return bool(discovery), discovery, result.meta

                async def _analyze_log() -> tuple[bool, str, object]:
                    """日志分析：支持多日志文件并行分析，合并结果。返回 (has_logs, summary, primary_sub_result)。"""
                    if not log_paths:
                        return False, "", None
                    _disc = ""
                    try:
                        from ai.agents.AiTaskPlatform.contexts.comments import load_ticket_discussion
                        _disc = load_ticket_discussion(task_id)
                    except Exception as _de:
                        logger.warning(f"[diagnose] 读取讨论史失败: {_de}")
                    _sums = []
                    for _obj, _rec in (context.attachment_analysis or {}).items():
                        if isinstance(_rec, dict):
                            _sums.append(f"{_rec.get('filename') or _obj}: {_rec.get('summary') or ''}")
                    _facts = ""
                    try:
                        from ai.agents.AiTaskPlatform.capabilities.tools.project_info import (
                            site_facts_for_log,
                        )
                        _facts = site_facts_for_log(getattr(context, "project_id", "") or "")
                    except Exception as _fe:
                        logger.warning(f"[diagnose] 现场档案读取失败: {type(_fe).__name__}")
                    task_ctx = build_task_ctx(
                        context,
                        discussion=_disc,
                        attachment_summaries=_sums,
                        project_facts=_facts,
                    )
                    auto_question = f"日志分析，重点排查: {context.problem_summary}"
                    if context.hypotheses:
                        auto_question += f"，可能原因: {'/'.join(context.hypotheses)}"
                    if context.fault_code:
                        auto_question += f"，故障码: {context.fault_code}"
                    if context.robot_type:
                        auto_question += f"，车型: {context.robot_type}"

                    log_futures = [
                        _analyze_single_log(lp, task_ctx, auto_question)
                        for lp in log_paths[:_MAX_DIAGNOSE_LOG_FILES]
                    ]
                    log_results = await asyncio.gather(*log_futures, return_exceptions=True)
                    return _merge_log_results(log_paths, log_results)

                async def _analyze_non_log() -> tuple[bool, str]:
                    """非日志附件解析。返回 (has_logs, summary)。"""
                    from ai.agents.AiTaskPlatform.retrieval import rules as _rules
                    _PIPED_EXTS = _rules.PIPED_LOG_EXTS
                    non_log_atts = [
                        a for a in context.attachments
                        if not (a.get("filename") or a.get("name") or "").lower().endswith(_PIPED_EXTS)
                    ]
                    if not non_log_atts:
                        return False, ""
                    from ai.agents.AiTaskPlatform.attachments.parser import parse_attachments
                    att_analysis = await parse_attachments(non_log_atts)
                    return att_analysis.has_logs, (att_analysis.log_summary or "")[:500]

                async def _analyze_images() -> str:
                    """图片附件视觉分析。返回分析文本（空字符串表示无结果/异常）。"""
                    try:
                        from ai.agents.AiTaskPlatform.attachments.parser import analyze_images
                        img_ctx = build_img_ctx(context)
                        return await analyze_images(context.attachments, img_ctx) or ""
                    except Exception:
                        return ""

                # 日志分析必须先完成 Discovery（串行），但 LogSubAgent.analyze 可与图片/非日志并行
                # 实际并行：先跑日志（含 Discovery），同时启动图片和非日志
                # 为了最大化并行，把 "日志提取+Discovery" 作为前置，然后 analyze 与图片/非日志并行
                # 但 Discovery 是同步的且很快，所以整体把三个分析并行 gather
                log_has, log_summary, log_sub_result = False, "", None
                non_log_has, non_log_summary = False, ""
                image_summary = ""

                # 并行执行三个分析任务
                log_future = _analyze_log()
                non_log_future = _analyze_non_log()
                image_future = _analyze_images()

                results = await asyncio.gather(
                    log_future, non_log_future, image_future,
                    return_exceptions=True,
                )

                # 解包结果（异常降级）
                if isinstance(results[0], Exception):
                    logger.warning(f"[diagnose] 日志分析异常: {results[0]}")
                else:
                    log_has, log_summary, log_sub_result = results[0]

                if isinstance(results[1], Exception):
                    logger.warning(f"[diagnose] 非日志附件解析异常: {results[1]}")
                else:
                    non_log_has, non_log_summary = results[1]

                if isinstance(results[2], Exception):
                    logger.warning(f"[diagnose] 图片分析异常: {results[2]}")
                else:
                    image_summary = results[2]

                # 合并结果
                att_has_logs = log_has or non_log_has
                parts: list[str] = []
                if log_summary:
                    parts.append(log_summary)
                if non_log_summary:
                    parts.append(non_log_summary)
                if image_summary:
                    parts.append(image_summary)
                att_log_summary = "\n\n".join(parts).strip()

                self._add_trace(self.NODE_ATTACHMENT, "ok",
                                output={"has_logs": att_has_logs,
                                        "log_sub_rounds": (log_sub_result or {}).get("queries", 0),
                                        "evidence_count": len((log_sub_result or {}).get("evidence") or [])},
                                elapsed_ms=round((time.perf_counter() - t2) * 1000))

                # 清理临时目录
                import shutil
                for td in _tmp_dirs:
                    try:
                        shutil.rmtree(td, ignore_errors=True)
                    except Exception:
                        pass
            else:
                self._add_trace(self.NODE_ATTACHMENT, "skipped", elapsed_ms=0)
        except Exception as e:
            self._add_trace(self.NODE_ATTACHMENT, "error",
                            input={"error": str(e)},
                            elapsed_ms=round((time.perf_counter() - t2) * 1000))

        prog.done("attachment", "附件与日志分析完成",
                  result_summary=("含日志" if att_has_logs else "无附件") if not att_log_summary else att_log_summary)

        # 3. 历史工单检索 + 平台参考 + 讨论评论（改造点 B / G2 并行化：均为独立只读，用 gather 并行）
        t3 = time.perf_counter()
        prog.add("retrieval", "检索历史工单与平台资料", capability="retrieve_history")
        query = self._build_query(context)
        platform = self._is_platform_ticket(context)
        hist_summary, platform_ref, kb_ref, ts_ref, user_discussion = await asyncio.gather(
            self._diag_reference(query, "task_resolutions"),
            self._diag_reference(query, "platform_reference") if platform else asyncio.sleep(0, result=""),
            self._diag_reference(query, "ai_kb"),
            self._diag_reference(query, "troubleshooting"),
            self._diag_load_discussion(task_id),
        )
        hist_found = bool(hist_summary)
        self._add_trace(self.NODE_KNOWLEDGE, "ok",
                        output={"hist_found": hist_found, "platform": bool(platform_ref),
                                "kb": bool(kb_ref), "troubleshooting": bool(ts_ref),
                                "discussion": bool(user_discussion)},
                        elapsed_ms=round((time.perf_counter() - t3) * 1000))

        prog.done("retrieval", "历史工单与平台资料检索完成",
                  result_summary=("命中历史方案" if hist_found else "无历史方案"))

        # 4. LLM 综合分析
        t4 = time.perf_counter()
        prog.add("llm", "综合分析并生成诊断报告", capability="llm")
        att_text = att_log_summary or "（无附件或无可解析内容）"
        hist_text = hist_summary if hist_found else "（无相似的历史工单方案）"

        # 知识库（操作手册/FAQ/错误码/VDA5050）与排查树结论：作为通用依据供 AI 参考，
        # 无命中时明确标注，避免 AI 误以为已查知识库而编造。
        kb_text = kb_ref or "（知识库未检索到相关依据）"
        ts_text = ts_ref or "（排查树未检索到相关结论）"
        kb_context = f"## 知识库依据\n{kb_text}\n\n## 排查树结论（根因+方案）\n{ts_text}"

        fault_parts = []
        if context.fault_code:
            fault_parts.append(f"故障码: {context.fault_code}")
        if context.robot_type:
            fault_parts.append(f"车型: {context.robot_type}")
        if context.location:
            fault_parts.append(f"位置: {context.location}")
        fault_info = "\n".join(fault_parts) if fault_parts else "（无特殊故障信息）"

        from ai.agents.AiTaskPlatform.troubleshoot import build_investigation_for_context
        _investigation = build_investigation_for_context(
            context,
            semantic=True,
            ssh_env_id=None,  # 诊断入口不带现场环境；现场取证由 discuss 侧按选择的环境进行
            has_discussion=bool((user_discussion or "").strip()),
        )

        from ai.agents.AiTaskPlatform.troubleshoot.investigation import CAUSAL_CONTEXT, Investigation
        knowledge = ""
        if not platform:
            guide = Investigation(_investigation.domain, [], None)
            await guide.prepare(context.title, context.description, user_discussion or "")
            if guide.brief:
                knowledge = "\n【USP 候选流程，仅供核对，不代表本单归属或实际执行】\n" + guide.brief
            knowledge += guide.product_context

        prompt = DIAGNOSE_USER_TEMPLATE.format(
            investigation_context=_investigation.render() + knowledge,
            title=context.title or "",
            description=context.description or "",
            task_type=context.task_type or "problem",
            priority=context.priority or "中",
            problem_summary=context.problem_summary or "（提单 Agent 未提供）",
            hypotheses="、".join(context.hypotheses) if context.hypotheses else "（无）",
            ruled_out="、".join(context.ruled_out) if context.ruled_out else "（无）",
            collected_info=json.dumps(context.collected_info, ensure_ascii=False) if context.collected_info else "（无）",
            rounds=context.diagnosis_rounds,
            fault_info=fault_info,
            platform_reference=platform_ref or "（本次没有可用的平台参考材料）",
            kb_context=kb_context,
            attachment_analysis=att_text,
            historical_solutions=hist_text,
            user_discussion=user_discussion or "（无用户讨论补充）",
        )

        system_prompt = _select_system_prompt(platform, "diagnose") + "\n" + CAUSAL_CONTEXT
        # 注入用户画像到 system prompt（有画像时追加，无画像保持原样）
        if user_profile_block:
            system_prompt = f"{system_prompt}\n\n{user_profile_block}"
        if memory_block:
            prompt = f"{prompt}\n\n{memory_block}"

        raw = await self._llm_client.complete(
            prompt=prompt,
            system_prompt=system_prompt,
            max_tokens=1500, temperature=0.3,
        )
        self._add_trace(self.NODE_LLM, "ok",
                        input={"model": self._llm_client.model, "prompt_chars": len(prompt)},
                        output={"response_chars": len(raw)},
                        elapsed_ms=round((time.perf_counter() - t4) * 1000))

        # 5. 报告即初稿（自评/重写已整体移除，见 issues.md）
        t5 = time.perf_counter()
        report_md = raw.strip()
        conf = 0.0
        m = re.search(r'置信度[：:]\s*(\d+\.?\d*)', report_md)
        if m:
            try:
                conf = float(m.group(1))
            except ValueError:
                pass
        root_cause = report_md
        for line in report_md.split('\n'):
            stripped = line.strip()
            if stripped and not stripped.startswith('#') and len(stripped) > 10:
                root_cause = stripped[:200]
                break
        self._add_trace(self.NODE_PARSE, "ok",
                        output={"report_chars": len(report_md), "confidence": conf},
                        elapsed_ms=round((time.perf_counter() - t5) * 1000))

        total_ms = round((time.perf_counter() - t0) * 1000)

        # 收尾：LLM 分析完成 + 整体 done（await 确保送达，前端据此收起执行过程区）
        prog.done("llm", "诊断报告已生成", result_summary=report_md[:80] or "完成")
        await prog.finish()

        # 报告不落库（有意），但留一份进程内快照：讨论区 @# 引用本工单时能拿到它
        from ai.agents.AiTaskPlatform.runtime import report_cache
        report_cache.put(task_id, report_md)

        # 只保存报告摘录和置信度，不能将首行当作已证实的根因。
        # 供 discuss 流跨进程 / 重启后引用"上次诊断说了啥"。
        # 按实际情况记录，没话不硬说：root_cause 取报告首条实质行（≤200字），无则留空。
        from datetime import datetime
        try:
            from ai.core.task_adapter import save_diag_summary
            save_diag_summary(task_id, {
                "root_cause": root_cause[:200] if root_cause and root_cause != report_md else "",
                "confidence": conf,
                "missing_info": [],
                "created_at": datetime.now().isoformat(timespec="seconds"),
            })
        except Exception as _e:
            logger.warning(f"[diagnose] 写入 diag_summary 失败 task={task_id}: {_e}")

        # 具体取证建议由本次诊断结合原始材料给出，不再根据措辞生成缺失字段清单。
        return {
            "task_id": task_id,
            "root_cause_analysis": root_cause,
            "suggested_actions": [],
            "references": [],
            "confidence": conf,
            "needs_more_info": conf < 0.5,
            "missing_info": [],
            "attachment_analysis": {"has_logs": att_has_logs, "summary": att_log_summary},
            "history_found": hist_found,
            "report_md": report_md,
            "_trace": self._pop_trace(),
            "_total_ms": total_ms,
        }
