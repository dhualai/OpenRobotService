"""现场 SSH 会话闸门的兼容入口（实现见 host_queue）。

所有走 SSH 的现场取证路径都必须经过这里：`usp_ops`（窗口取证 / 车态 / Ray / 盘点）
与 `usp_live_probe`（实时车态探测）。同一台现场机同一时间只开一个会话；并发派能力
时不加锁会同时开多条会话去扫同一批大文件。

实现已从 asyncio.Lock 换成按主机排队的闸门：语义仍是「同一时间一个会话」，但等待方
按到达顺序排队，排队状态会经当前 run 的事件回调进入进度区（见 runtime/run_registry）。

闸门绑定事件循环，所以按循环隔离：换循环（如测试里多次 asyncio.run）不会串。
"""

from __future__ import annotations

from typing import Any, Dict

from ai.agents.AiTaskPlatform.server_pull.host_queue import HostGate, gate_for, reset_all


def lock_for(host: str, port: int = 22) -> HostGate:
    return gate_for(host, port)


def lock_for_cfg(cfg: Dict[str, Any]) -> HostGate:
    return gate_for(
        str(cfg.get("host") or cfg.get("ssh_host") or ""),
        int(cfg.get("port") or cfg.get("ssh_port") or 22),
    )


def reset_for_tests() -> None:
    reset_all()
