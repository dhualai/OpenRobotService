"""LogAnalyzeCapability — 日志分析能力（第一个真实能力，F1 落地）

把现有 `LogSubAgent` 的领域逻辑包装为一个 `BaseCapability` 子类，
让 Supervisor 可调度。产品无关：内部自动通过 `product_registry` 选产品手册（多产品）。

对应设计（见 TASK_AGENT_TARGET_ARCH.md §6c）：
  - F1 = A：日志多轮推理由本能力内部（LogSubAgent）承担；上层多轮编排由 Supervisor 负责
  - 产品无关内核：本能力不写死某个产品，靠 `pick_manual_dir(log_path)` 选对应产品手册
  - 多产品：调度 UPS（当前大头） / 车端 / 服务号 / 未来其它 ORS 产品

入口：
  - 调用方（discuss/diagnose 流程）把日志路径 + 问题传进来
  - run(log_path=..., query=...) → 内部调 LogSubAgent 分析 → 返回 CapabilityResult
  - 若 runtime 注入 log_paths（USP 多服务包），首文件 fallback/空结论时自动试下一份
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import List, Optional, Set

from ai.core.logging import get_logger
from ai.agents.AiTaskPlatform.capabilities.core.base import BaseCapability, CapabilityResult

logger = get_logger("TASK_AGENT")

# 首文件弱结论 / need_feed 换文件时最多再试几份（含首份一共）
_MAX_LOG_TRIES = 3

_WEAK_MARKERS = (
    "未能精确定位",
    "未发现可用错误",
    "无法定位",
    "判不了",
    "没有明确结论",
    "休息/充电",
    "TASK-MANAGER心跳",
    "仅含TASK-MANAGER",
    "无明确结论",
)


def _input_rows(path, evidence):
    """行号仅是索引。只回读本次分析输入中的原行，限制大文件额外 I/O。"""
    from ai.agents.AiTaskPlatform.server_pull.redact import redact_text
    wanted = {e["line"] for e in evidence if isinstance(e, dict) and not e.get("ref")
              and type(e.get("line")) is int and e["line"] > 0}
    if not wanted:
        return []
    rows = []
    try:
        with open(path, "rb") as stream:
            remaining = 8 * 1024 * 1024
            for number in range(1, max(wanted) + 1):
                raw = stream.readline(remaining + 1)
                remaining -= len(raw)
                if not raw or remaining < 0:
                    break
                if number in wanted:
                    clean = redact_text(raw.decode("utf8", "replace").strip())[0]
                    rows.append((number, clean[:400]))
                    if len(rows) == min(6, len(wanted)):
                        break
    except OSError:
        return []
    return rows


class LogAnalyzeCapability(BaseCapability):
    """日志分析能力：内部调 LogSubAgent 做领域内多轮推理（上层多轮编排由 Supervisor 负责）。"""

    name = "log_analyze"
    description = (
        "日志分析：分析 AGV/USP 车端或平台日志，定位故障根因。适用于有日志附件、"
        "需从日志查错误码/异常/时序的问题。\n"
        "重要：有故障/任务时间时，默认只截取该时刻**前 15 分钟**（前因窗口）再分析；"
        "window_minutes 可调。before/after_minutes 仅作可选兜底（如瞬间事件的 ±2 分钟完整窗）。\n"
        "输入: log_path + query + (可选)occurred_at + (可选)window/before/after_minutes + (可选)log_paths。"
        "输出: 日志分析结论。"
    )
    tags = ["log", "日志", "日志分析"]
    max_usage_per_session = 3

    def is_available(self) -> bool:
        return True

    async def run(self, **kwargs) -> CapabilityResult:
        """执行日志分析；USP 多文件时弱结论自动换下一份再试。"""
        query = kwargs.get("query") or kwargs.get("user_question") or ""
        task_context = kwargs.get("task_context") or self._default_context(query)
        occurred_at = kwargs.get("occurred_at") or kwargs.get("event_time")
        # 主路径：故障前 window_minutes（默认 15）；before/after 仅显式传入时作兜底覆盖
        before_minutes, after_minutes, window_minutes, use_ba = self._resolve_window(kwargs)

        candidates = self._candidate_paths(kwargs)
        if not candidates:
            return CapabilityResult.failure("日志分析需要 log_path 参数")
        log_windows = kwargs.get("log_windows") or {}

        from ai.agents.AiTaskPlatform.log_analyzer.log_window import (
            extract_time_window, find_occurred_at, parse_occurred_at,
        )

        occurred_ts = occurred_at or find_occurred_at(query)

        try:
            from ai.agents.AiTaskPlatform.log_analyzer.sub_agent import LogSubAgent
        except Exception as e:
            return CapabilityResult.failure(f"日志分析模块加载失败: {type(e).__name__}: {e}")

        current = kwargs.get("current_task") or {}
        if not isinstance(task_context, dict):
            task_context = {}
        if not (task_context.get("title") or task_context.get("description") or task_context.get("discussion")):
            task_context = self._default_context(query)
        if not task_context.get("task_id") and isinstance(current, dict) and current.get("task_id"):
            task_context = {**task_context, "task_id": current.get("task_id")}
        bag = kwargs.get("round_supplements")
        if not isinstance(bag, list):
            bag = []
            kwargs["round_supplements"] = bag
        orig_progress = kwargs.get("progress_emitter")
        bus = kwargs.get("trace_bus")

        def _progress(payload: dict) -> None:
            if bus is not None:
                try:
                    desc = (payload or {}).get("description") or (payload or {}).get("id") or ""
                    if desc:
                        bus.add_event(
                            str(desc),
                            id=(payload or {}).get("id"),
                            status=(payload or {}).get("status"),
                        )
                except Exception:
                    pass
            if orig_progress is not None:
                orig_progress(payload)

        from ai.agents.AiTaskPlatform.log_analyzer.sub_agent import (
            _detect_algo_log_module,
            _is_specified_robot_dispatch,
            match_log_path_for_need_feed,
            order_logs_for_analysis,
            tms_map_need_feed_needle,
        )

        last_fail: Optional[CapabilityResult] = None
        tried_names: List[str] = []
        tried_keys: Set[str] = set()
        if not (kwargs.get("log_path") or kwargs.get("path")):
            candidates = order_logs_for_analysis(candidates, query)
        queue: List[str] = list(candidates)
        attempt = 0
        switch_reason = ""
        max_tries = _MAX_LOG_TRIES
        specified_dispatch = _is_specified_robot_dispatch(
            query, task_context if isinstance(task_context, dict) else {}
        )
        while queue and attempt < max_tries:
            raw_path = queue.pop(0)
            key = os.path.normcase(os.path.abspath(raw_path))
            if key in tried_keys:
                continue
            tried_keys.add(key)
            attempt += 1

            name = Path(raw_path).name
            module = _detect_algo_log_module(raw_path)
            tried_names.append(name)
            analyze_path = raw_path
            window_applied = False
            tmp_path: Optional[str] = None
            no_time_applied = False

            collected_window = log_windows.get(raw_path)
            if collected_window:
                win_log = f"现场窗口 {collected_window['start']} ~ {collected_window['end']}"
            elif occurred_ts and parse_occurred_at(occurred_ts) is not None:
                if use_ba:
                    tmp_path = extract_time_window(
                        raw_path,
                        occurred_at=occurred_ts,
                        before_minutes=before_minutes,
                        after_minutes=after_minutes,
                    )
                    win_log = f"{occurred_ts} 前{before_minutes}m~后{after_minutes}m（兜底窗）"
                else:
                    tmp_path = extract_time_window(
                        raw_path,
                        occurred_at=occurred_ts,
                        window_minutes=window_minutes,
                    )
                    win_log = f"{occurred_ts} 前{window_minutes}m"
                if tmp_path and tmp_path != raw_path:
                    window_applied = True
                    analyze_path = tmp_path
                    logger.info(f"[log_analyze] 时间窗分析 {name}：{win_log}")
            else:
                try:
                    size_mb = Path(raw_path).stat().st_size / (1024 * 1024)
                except Exception:
                    size_mb = 0
                no_time_applied = True
                win_log = f"全量（无发生时间，{size_mb:.0f}MB）"
                logger.info(
                    f"[log_analyze] 无发生时间，全量分析 {name}（{size_mb:.0f}MB）"
                )

            # 过程区必须显示「真实文件名 + 角色 + 时间窗」
            _progress({
                "id": f"log_file_{attempt}",
                "description": (
                    f"正在分析：{name} [{module}]"
                    + f"（{win_log}）"
                    + (f"；因{switch_reason}切入" if switch_reason else "")
                ),
                "status": "in_progress",
                "capability": "log_analyze",
                "phase": "running",
            })

            if attempt > 1:
                logger.info(
                    f"[log_analyze] 换文件 {attempt}/{_MAX_LOG_TRIES}: {name} "
                    f"module={module} reason={switch_reason or 'queue'}"
                )
                _progress({
                    "id": f"log_retry_{attempt}",
                    "description": (
                        f"按角色切换日志：{name} [{module}]"
                        + (f"（{switch_reason}）" if switch_reason else "")
                    ),
                    "status": "in_progress",
                    "capability": "log_analyze",
                    "phase": "running",
                })

            try:
                sub = LogSubAgent(analyze_path, source_name=raw_path)
                result = await sub.analyze(
                    task_context=task_context,
                    user_question=query,
                    progress=_progress,
                    is_cancelled=kwargs.get("is_cancelled"),
                    task_id=str(current.get("task_id") or (task_context or {}).get("task_id") or ""),
                    supplements_bag=bag,
                    live_probe=kwargs.get("usp_live_probe") or kwargs.get("live_probe"),
                    available_log_paths=candidates,
                    # 仅在本轮选了现场环境时，允许按时间窗补充证据。
                    pull_env_id=(int(kwargs["usp_ssh_env_id"])
                                 if str(kwargs.get("usp_ssh_env_id") or "").strip().isdigit() else None),
                )
            except asyncio.CancelledError:
                self._cleanup_tmp(tmp_path, analyze_path)
                raise
            except Exception as e:
                logger.error(f"LogAnalyzeCapability 执行失败 file={name}: {e}")
                last_fail = CapabilityResult.failure(
                    f"日志分析失败({name}): {type(e).__name__}: {e}"
                )
                self._cleanup_tmp(tmp_path, analyze_path)
                switch_reason = "上一份失败"
                continue

            weak = self._is_weak_result(result)
            if not result or not getattr(result, "conclusion", ""):
                last_fail = CapabilityResult(
                    text="（日志分析未得到明确结论）",
                    meta={
                        "conclusion": "",
                        "evidence": [],
                        "queries": getattr(result, "queries_made", 0) if result else 0,
                        "tried_files": tried_names,
                    },
                    ok=False,
                    error="日志分析无明确结论",
                )
                self._cleanup_tmp(tmp_path, analyze_path)
                switch_reason = "上一份无结论"
                continue

            rendered_result = result.to_prompt_text() or result.conclusion
            need_feed = (getattr(result, "need_feed", None) or "").strip()
            if not need_feed:
                # 结论正文里也可能带 need_feed
                m_nf = re.search(
                    r"(?:\*\*need_feed\*\*|need_feed|建议补充数据)\s*[:：]\s*(.+)",
                    rendered_result,
                    re.I,
                )
                if m_nf:
                    need_feed = m_nf.group(1).strip().split("\n")[0].strip()

            # need_feed 命中未读文件 → 按角色切入，不只靠「弱结论」
            next_by_feed = None
            if need_feed and attempt < max_tries:
                next_by_feed = match_log_path_for_need_feed(
                    need_feed, candidates, exclude=tried_keys,
                )
            if next_by_feed:
                logger.info(
                    f"[log_analyze] {name} need_feed={need_feed!r} "
                    f"→ 切换 {Path(next_by_feed).name}"
                )
                switch_reason = f"need_feed→{Path(next_by_feed).name}"
                nk = os.path.normcase(os.path.abspath(next_by_feed))
                queue = [next_by_feed] + [
                    p for p in queue
                    if os.path.normcase(os.path.abspath(p)) != nk
                ]
                self._cleanup_tmp(tmp_path, analyze_path)
                continue

            needle = tms_map_need_feed_needle(need_feed) if need_feed else None

            if weak and attempt < _MAX_LOG_TRIES and (
                queue or any(
                    os.path.normcase(os.path.abspath(p)) not in tried_keys
                    for p in candidates
                )
            ):
                logger.info(
                    f"[log_analyze] {name} 结论偏弱(fallback="
                    f"{getattr(result, 'fallback_used', False)})，将试下一份"
                )
                # 队列空时把未试过的候选补进队尾
                if not queue:
                    for p in candidates:
                        pk = os.path.normcase(os.path.abspath(p))
                        if pk not in tried_keys:
                            queue.append(p)
                switch_reason = "结论偏弱"
                self._cleanup_tmp(tmp_path, analyze_path)
                continue

            meta = {
                "conclusion": result.conclusion,
                "evidence": getattr(result, "evidence", [])[:10],
                "queries": getattr(result, "queries_made", 0),
                "fallback": getattr(result, "fallback_used", False),
                "need_feed": need_feed,
                "module": module,
                "product": self._detect_product(raw_path),
                "window_applied": window_applied,
                "no_time_applied": no_time_applied,
                "occurred_at": occurred_ts if window_applied else None,
                "window_minutes": window_minutes if window_applied and not use_ba else None,
                "before_minutes": before_minutes if window_applied and use_ba else None,
                "after_minutes": after_minutes if window_applied and use_ba else None,
                "log_file": name,
                "tried_files": tried_names,
            }
            source = (kwargs.get("log_sources") or {}).get(raw_path)
            if source and not weak:
                meta["attachment_summaries"] = {source: result.conclusion[:800]}
            text = rendered_result
            if collected_window:
                meta["window"] = collected_window
                text += f"\n\n（{win_log}）"
            elif window_applied:
                if use_ba:
                    text += (
                        f"\n\n（分析时间窗兜底：{occurred_ts} 前{before_minutes}分钟"
                        f"~后{after_minutes}分钟）"
                    )
                else:
                    text += (
                        f"\n\n（分析时间窗：{occurred_ts} 前{window_minutes}分钟）"
                    )
            if no_time_applied and not window_applied:
                text += (
                    "\n\n（提示：若告知故障发生的大致时间，可用时间窗加速定位，速度更快。）"
                )
            if len(tried_names) > 1:
                text += f"\n\n（已按角色依次分析：{' → '.join(tried_names)}）"
            if need_feed:
                if specified_dispatch and needle:
                    text += (
                        f"\n\n（need_feed={need_feed}：指定车直发，已禁止二次拉取 TMS-MAP）"
                    )
                else:
                    text += (
                        f"\n\n（仍建议补充：{need_feed}；"
                        "已有日志未覆盖所需证据）"
                    )
            if kwargs.get("investigating_fault") and not weak:
                ranges = []
                for line, raw in await asyncio.to_thread(_input_rows, analyze_path, meta["evidence"]):
                    text += f"\n分析输入 L{line}："
                    ranges.append((f"L{line}", len(text), len(text) + len(raw)))
                    text += raw
                meta["quote_ranges"] = ranges
            cap = CapabilityResult(text=text, meta=meta, ok=True)
            if bus is not None:
                try:
                    bus.set_attribute("window_applied", window_applied)
                    bus.set_attribute("queries", meta.get("queries") or 0)
                    bus.set_attribute("log_file", name)
                    bus.set_attribute("module", module)
                except Exception:
                    pass
            self._cleanup_tmp(tmp_path, analyze_path)
            return cap

        return last_fail or CapabilityResult.failure("日志分析未得到明确结论")

    # ── 辅助 ──

    @staticmethod
    def _resolve_window(kwargs: dict) -> tuple:
        """返回 (before, after, window_minutes, use_ba)。

        主路径：window_minutes 默认 15（故障前窗）。
        仅当显式传入 before_minutes / after_minutes 时启用前后窗兜底。
        """
        def _as_int(v, default):
            try:
                if v is None:
                    return default
                return max(0, int(v))
            except (TypeError, ValueError):
                return default

        use_ba = "before_minutes" in kwargs or "after_minutes" in kwargs
        if use_ba:
            return (
                _as_int(kwargs.get("before_minutes"), 0),
                _as_int(kwargs.get("after_minutes"), 0),
                15,
                True,
            )
        span = _as_int(kwargs.get("window_minutes"), 15) or 15
        return 0, 0, span, False

    @staticmethod
    def _candidate_paths(kwargs: dict) -> List[str]:
        """合并 log_path + log_paths，去重保序；跳过不存在的文件。"""
        out: List[str] = []
        seen = set()
        primary = kwargs.get("log_path") or kwargs.get("path") or ""
        extras = kwargs.get("log_paths") or []
        if not isinstance(extras, (list, tuple)):
            extras = []
        for p in [primary, *extras]:
            if not p or not isinstance(p, str):
                continue
            key = os.path.normcase(os.path.abspath(p))
            if key in seen:
                continue
            if not os.path.isfile(p):
                continue
            seen.add(key)
            out.append(p)
        return out

    @staticmethod
    def _is_weak_result(result) -> bool:
        if not result:
            return True
        if getattr(result, "fallback_used", False):
            return True
        conclusion = (getattr(result, "conclusion", None) or "").strip()
        if not conclusion:
            return True
        if any(m in conclusion for m in _WEAK_MARKERS):
            return True
        # 几乎无证据且自称找不到
        evidence = getattr(result, "evidence", None) or []
        if len(evidence) < 3 and any(
            x in conclusion for x in ("无法", "没有", "未找到", "不含", "无任")
        ):
            return True
        return False

    @staticmethod
    def _cleanup_tmp(tmp_path: Optional[str], analyze_path: str) -> None:
        if tmp_path and tmp_path != analyze_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

    @staticmethod
    def _default_context(query: str) -> dict:
        return {
            "title": "",
            "description": query,
            "problem_summary": query,
            "hypotheses": [],
            "ruled_out": [],
            "robot_type": "",
            "fault_code": "",
            "collected_info": {},
        }

    @staticmethod
    def _detect_product(log_path: str) -> str:
        try:
            from ai.agents.AiTaskPlatform.product_registry import pick_manual_dir
            d = pick_manual_dir(log_path)
            if d:
                return d
        except Exception:
            pass
        return "unknown"
