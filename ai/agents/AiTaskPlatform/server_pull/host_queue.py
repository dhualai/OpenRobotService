"""按主机排队的现场查询闸门（host_lock 的队列化实现）。

同一台现场机同一时间只开一条 SSH 会话（与旧 host_lock 一致）；等待方按到达顺序
排队，一个运行用完一次现场查询就回到队尾（文档「运行与并发」第 4 条）。

与旧实现的区别：锁说不出「谁在等、前面还有几个、等了多久」。这里把排队状态通过
当前 run 的事件回调抛给进度区，所以同工单之外的用户也能看到「等待现场机空闲」，
而不是无解释地转圈。

排队等待有上限（默认 180 秒，`HOST_QUEUE_WAIT_TIMEOUT_S`，≤0 不限）：超时只让这一次
取证失败（HostQueueTimeout，说明前方还有几个、本次未执行），排查继续用已有证据出结论。

取消运行会让等待者立刻出队；已经在执行的远端命令要等它退出才释放名额，由调用方
drain（见 usp_ops.execute / usp_live_probe）——否则同一台机会同时开两条会话。

边界：单进程、单事件循环（与 host_lock / report_cache 一致）。多 worker 部署时
按主机排队会失效，需换共享队列（文档「运行与并发」第 5 条）。
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, Optional


class HostQueueTimeout(Exception):
    """排队等现场会话超时。与执行阶段超时区分（文档「运行与并发」第 4 条）。"""


@dataclass
class _Waiter:
    label: str
    event: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: bool = False


class HostGate:
    """一台主机的会话名额：一个持有者 + FIFO 等待队列。"""

    def __init__(self, host: str, port: int = 22):
        self.host = host
        self.port = port
        self._holder: Optional[str] = None
        self._holder_since: Optional[float] = None
        self._waiters: Deque[_Waiter] = deque()

    # ── 状态 ──────────────────────────────────────────────
    @property
    def busy(self) -> bool:
        return self._holder is not None

    def snapshot(self) -> dict:
        now = time.monotonic()
        return {
            "host": self.host,
            "port": self.port,
            "busy": self.busy,
            "holder": self._holder,
            "holder_s": (
                round(now - self._holder_since, 1)
                if self._holder_since is not None else None
            ),
            "waiting": len(self._waiters),
            "waiters": [w.label for w in self._waiters if not w.cancelled],
        }

    # ── 取/还 ─────────────────────────────────────────────
    async def acquire(self, *, label: str = "", wait_timeout: Optional[float] = None) -> None:
        label = label or _current_label() or "<anonymous>"
        if self._holder is None:
            self._take(label)
            return

        waiter = _Waiter(label=label)
        self._waiters.append(waiter)
        _emit({
            "type": "host_wait",
            "host": self.host,
            "port": self.port,
            "position": len(self._waiters),  # 1 = 队首
        })
        timeout = _resolve_wait_timeout(wait_timeout)
        try:
            if timeout is None:
                await waiter.event.wait()
            else:
                await asyncio.wait_for(waiter.event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            ahead = self._ahead(waiter)
            self._abandon(waiter)
            _emit({
                "type": "host_wait_timeout",
                "host": self.host,
                "port": self.port,
                "ahead": ahead,
                "timeout": int(timeout or 0),
            })
            raise HostQueueTimeout(
                f"现场机 {self.host} 排队超时：前面仍有 {ahead} 个查询，"
                f"等待上限 {int(timeout or 0)} 秒。本次现场取证没有执行"
                "（不等于现场没有问题），可以稍后重试。"
            ) from None
        except asyncio.CancelledError:
            # 已拿到名额的同时被取消：必须归还，否则这台机永远锁死。
            if waiter.event.is_set():
                self.release()
            else:
                self._abandon(waiter)
            raise

    def release(self) -> None:
        self._holder = None
        self._holder_since = None
        self._promote()

    async def __aenter__(self) -> "HostGate":
        await self.acquire()
        return self

    async def __aexit__(self, *exc) -> bool:
        self.release()
        return False

    # ── 内部 ──────────────────────────────────────────────
    def _take(self, label: str) -> None:
        self._holder = label
        self._holder_since = time.monotonic()
        _emit({"type": "host_acquired", "host": self.host, "port": self.port})

    def _promote(self) -> None:
        """把名额交给队首未取消的等待者；没有就空着。"""
        while self._waiters:
            waiter = self._waiters.popleft()
            if waiter.cancelled or waiter.event.is_set():
                continue
            self._take(waiter.label)
            waiter.event.set()
            return

    def _abandon(self, waiter: _Waiter) -> None:
        waiter.cancelled = True
        try:
            self._waiters.remove(waiter)
        except ValueError:
            pass  # 已被 _promote 弹出

    def _ahead(self, waiter: _Waiter) -> int:
        try:
            return self._waiters.index(waiter)
        except ValueError:
            return 0


# (host, port) -> (弱引用的事件循环, 闸门)。不用 id(循环)：循环被回收后 id 会复用。
_gates: dict[tuple[str, int], tuple["weakref.ReferenceType", HostGate]] = {}


def gate_for(host: str, port: int = 22) -> HostGate:
    loop = asyncio.get_running_loop()
    key = (str(host or ""), int(port or 22))
    hit = _gates.get(key)
    if hit is not None and hit[0]() is loop:
        return hit[1]
    gate = HostGate(*key)
    _gates[key] = (weakref.ref(loop), gate)
    return gate


def gate_for_cfg(cfg: Dict[str, Any]) -> HostGate:
    """从现场环境配置取 SSH 主机与端口，映射到同一把主机闸门。"""
    return gate_for(
        str(cfg.get("host") or cfg.get("ssh_host") or ""),
        int(cfg.get("port") or cfg.get("ssh_port") or 22),
    )


def snapshot() -> list[dict]:
    """当前事件循环下所有主机闸门的状态（供状态查询/排查）。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    out = []
    for ref, gate in _gates.values():
        if loop is not None and ref() is not loop:
            continue
        out.append(gate.snapshot())
    return out


def reset_all() -> None:
    _gates.clear()


def _resolve_wait_timeout(wait_timeout: Optional[float]) -> Optional[float]:
    """排队等待上限：显式参数优先；None 用配置（≤0 = 不限）。

    配置见 ai/config.host_queue_wait_timeout（HOST_QUEUE_WAIT_TIMEOUT_S，默认 180 秒）。
    """
    if wait_timeout is not None:
        return wait_timeout if wait_timeout > 0 else None
    try:
        from ai.config import host_queue_wait_timeout
        value = float(host_queue_wait_timeout())
    except Exception:  # noqa: BLE001 — 配置读不到就用默认口径
        value = 180.0
    return value if value > 0 else None


def _current_label() -> str:
    try:
        from ai.agents.AiTaskPlatform.runtime.run_registry import current_run
        run = current_run()
        return run.run_id if run is not None else ""
    except Exception:  # noqa: BLE001 — 状态标签失败不能影响取证
        return ""


def _emit(event: dict) -> None:
    try:
        from ai.agents.AiTaskPlatform.runtime.run_registry import current_run
        run = current_run()
        if run is not None:
            run.emit(event)
    except Exception:  # noqa: BLE001
        pass
