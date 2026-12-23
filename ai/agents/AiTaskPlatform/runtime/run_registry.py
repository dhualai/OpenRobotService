"""进程内运行注册表：一次 AI 执行 = 一个 run。

解决的问题（见 需求方案/TaskAgent现场排查架构.md「运行与并发」）：
  - 同一工单、同一问题同时只跑一个执行。重复提交（双击、主动模式重复触发、
    多标签页、两个用户同时点）直接复用已在跑的那一个，不再双开；
  - 运行状态（running / done / failed / stale）可查，给后续的排队、取消、
    主动介入（把新证据送进同一运行）留统一挂靠点。

边界（首版）：进程内存 + 单事件循环，不持久化，进程重启即清空。多 worker 部署时
需要换成共享存储（文档「运行与并发」第 5 条）。超期未收尾的运行按 TTL 自动置 stale，
避免异常路径把同一工单的入口永久锁死。

当前 run 通过 contextvar 暴露给下层：`server_pull/host_queue.py` 用它在等待现场机
时把排队状态挂到进度区。FastAPI 每个请求一个 task，context 不会跨请求泄漏。
"""

from __future__ import annotations

import asyncio
import contextvars
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ai.core.logging import get_logger

logger = get_logger("TASK_AGENT")

DEFAULT_TTL_SECONDS = 15 * 60  # 兜底：异常路径没收尾的运行，最多占位这么久
MAX_HISTORY = 200              # 保留多少条已结束运行供状态查询

STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_STALE = "stale"

_WS_RE = re.compile(r"\s+")


@dataclass
class Run:
    run_id: str
    ticket_id: str
    kind: str
    question: str
    question_key: str
    status: str = STATUS_RUNNING
    created_at: float = field(default_factory=time.monotonic)
    deadline: float = 0.0
    # 进度/排队事件回调（sync）。由 flow 在进度区建好后挂上；
    # 早于它发生的等待事件会被丢弃（此时还没有过程区可展示）。
    on_event: Optional[Callable[[dict], None]] = None
    # 执行本运行的事件循环任务，取消入口据此 task.cancel()。
    task: Any = None
    # 插入本轮的补充随运行走。主动排查保留已消费部分，供显式 @ 接管。
    steering: list[str] = field(default_factory=list, repr=False)
    consumed: int = 0
    steering_closed: bool = False
    superseded: bool = False

    def emit(self, event: dict) -> None:
        cb = self.on_event
        if cb is None:
            return
        try:
            cb(event)
        except Exception as e:  # noqa: BLE001 — 展示失败不能影响排查
            logger.warning(f"[run] 事件回调失败 run={self.run_id}: {e}")

    def snapshot(self) -> dict:
        return {
            "run_id": self.run_id,
            "ticket_id": self.ticket_id,
            "kind": self.kind,
            "question": self.question[:200],
            "status": self.status,
            "age_s": round(time.monotonic() - self.created_at, 1),
        }


_runs: dict[str, Run] = {}
# (ticket_id, question_key) -> 在跑 run_id。只装 running，结束即摘除。
_active: dict[tuple[str, str], str] = {}
_current: contextvars.ContextVar[Optional[Run]] = contextvars.ContextVar(
    "task_agent_current_run", default=None,
)


def question_key(question: str) -> str:
    """同一问题的归一化键：空白折叠、忽略大小写与句末标点。

    只做保守归一化——宁可漏合并（跑两次），也不要把两个不同问题并成一个。
    """
    s = _WS_RE.sub(" ", (question or "").strip().lower())
    return s.strip("。.!！?？~～ ")


def steering_owner(ticket_id: str) -> Optional[Run]:
    """没有指定运行的补充优先交给最近的手动讨论。"""
    _prune_stale()
    active = (r for r in _runs.values() if r.ticket_id == ticket_id
              and r.status == STATUS_RUNNING and not r.superseded)
    return max(active, key=lambda r: (r.kind == "discuss", r.created_at), default=None)


def begin(
    *,
    ticket_id,
    question: str = "",
    kind: str = "discuss",
    ttl_s: float = DEFAULT_TTL_SECONDS,
    on_event: Optional[Callable[[dict], None]] = None,
) -> tuple[Optional[Run], Optional[Run]]:
    """登记一个新运行。

    返回 (run, existing)，两者恰有一个非 None：
      - 正常：run 为新运行，existing 为 None；
      - 同工单同问题已有运行在跑：run 为 None，existing 为那个运行。

    空工单或空问题不去重（问题无法判定是否相同），每次都是独立运行。
    """
    _prune_stale()
    ticket = str(ticket_id or "").strip()
    key = question_key(question)
    # 同题的显式 @ 必须能接手，不能与可能被取消发布的主动排查去重。
    if kind == "proactive" and key:
        key = "proactive:" + key
    dedupe = bool(ticket and key)
    if dedupe:
        hit = _active.get((ticket, key))
        if hit is not None:
            existing = _runs.get(hit)
            if existing is not None and existing.status == STATUS_RUNNING:
                return None, existing
            _active.pop((ticket, key), None)

    base_id = f"{ticket or 'run'}:{int(time.time() * 1000)}"
    run_id = base_id
    if run_id in _runs:
        run_id = f"{base_id}:{uuid.uuid4().hex[:4]}"
    try:
        task = asyncio.current_task()
    except RuntimeError:  # 没有运行中的事件循环（理论不会走到）
        task = None
    run = Run(
        run_id=run_id,
        ticket_id=ticket,
        kind=kind,
        question=(question or "").strip(),
        question_key=key or f"~{uuid.uuid4().hex[:8]}",
        deadline=time.monotonic() + max(0.0, float(ttl_s)),
        on_event=on_event,
        task=task,
    )
    if ticket and kind == "discuss":
        for other in _runs.values():
            if (other.ticket_id == ticket and other.kind == "proactive"
                    and other.status == STATUS_RUNNING and not other.superseded):
                other.superseded = True
                run.steering.extend(other.steering)
                other.steering.clear()
    elif ticket and kind == "proactive":
        owner = steering_owner(ticket)
        run.superseded = bool(owner and owner.kind == "discuss")
    _runs[run.run_id] = run
    if dedupe:
        _active[(ticket, key)] = run.run_id
    _trim_history()
    logger.info(
        f"[run] 开始 run={run.run_id} ticket={ticket} kind={kind} "
        f"q={(run.question or '（空）')[:40]}"
    )
    return run, None


def finish(run_id: str, status: str = STATUS_DONE) -> None:
    """收尾：置状态并释放去重占位。重复调用幂等。"""
    run = _runs.get(run_id or "")
    if run is None:
        return
    run.status = status
    _release_key(run)
    run.on_event = None
    run.task = None
    logger.info(
        f"[run] 结束 run={run_id} status={status} "
        f"用时={round(time.monotonic() - run.created_at, 1)}s"
    )


def cancel(*, ticket_id="", run_id: str = "") -> list[Run]:
    """取消运行：置 cancelled 并取消其执行任务。

    指定 run_id 时只取消那一个；否则取消该工单下所有在跑的运行（工单级「停止」）。
    取消后等待/执行中的流程会收到 CancelledError：排队立即出队，已在执行的远端
    命令由调用方 drain 到退出再释放主机名额。返回被取消的运行列表（可空）。
    """
    _prune_stale()
    if run_id:
        hit = _runs.get(run_id)
        targets = [hit] if hit is not None and hit.status == STATUS_RUNNING else []
    else:
        ticket = str(ticket_id or "").strip()
        targets = [
            r for r in _runs.values()
            if r.status == STATUS_RUNNING and r.ticket_id == ticket
        ]
    try:
        current = asyncio.current_task()
    except RuntimeError:
        current = None
    for run in targets:
        run.status = STATUS_CANCELLED
        _release_key(run)
        task = run.task
        # 取消入口若和运行在同一任务（不会发生在 HTTP 场景，但测试/嵌入调用会），
        # 只置状态不自取消，避免把取消请求自己打断。
        if task is not None and task is not current and not task.done():
            task.cancel()
        logger.info(
            f"[run] 取消 run={run.run_id} ticket={run.ticket_id} kind={run.kind}"
            f"{'' if task is None else '（已通知执行任务）'}"
        )
    return targets


def set_current(run: Optional[Run]) -> None:
    """把当前运行放进 contextvar（同一请求 task 内下层可取到）。"""
    _current.set(run)


def current_run() -> Optional[Run]:
    return _current.get()


def snapshot(include_finished: bool = False) -> list[dict]:
    """当前运行快照（默认只在跑），供状态查询/排查面板使用。"""
    _prune_stale()
    return [
        r.snapshot() for r in _runs.values()
        if include_finished or r.status == STATUS_RUNNING
    ]


def reset_for_tests() -> None:
    _runs.clear()
    _active.clear()
    _current.set(None)


def _release_key(run: Run) -> None:
    run.steering.clear()
    key = (run.ticket_id, run.question_key)
    if _active.get(key) == run.run_id:
        _active.pop(key, None)


def _prune_stale(now: Optional[float] = None) -> None:
    now = time.monotonic() if now is None else now
    for run in list(_runs.values()):
        if run.status == STATUS_RUNNING and now > run.deadline:
            run.status = STATUS_STALE
            _release_key(run)
            logger.warning(
                f"[run] 运行超期未收尾，按 stale 释放 run={run.run_id} "
                f"ticket={run.ticket_id} kind={run.kind}"
            )


def _trim_history() -> None:
    if len(_runs) <= MAX_HISTORY:
        return
    for run_id in list(_runs):
        if len(_runs) <= MAX_HISTORY:
            break
        if _runs[run_id].status != STATUS_RUNNING:
            _runs.pop(run_id, None)
