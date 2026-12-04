"""同一台现场机同一时间只开一个 SSH 会话（按 host:port 加锁）。

所有走 SSH 的现场取证路径都必须经过这里：`usp_ops`（窗口取证 / 车态 / Ray / 盘点）与
`usp_live_probe`（实时车态探测）。调度器会并发派能力，不加锁会同时开多条会话去扫同一批大文件。

asyncio.Lock 绑定事件循环，所以键里带上循环 id：换循环（如测试里多次 asyncio.run）不会串。
"""
from __future__ import annotations

import asyncio
import weakref
from typing import Any, Dict, Tuple

# (host, port) -> (弱引用的事件循环, 锁)。不用 id(循环)：循环被回收后 id 会被复用，旧锁会串到新循环上。
_locks: Dict[Tuple[str, int], Tuple["weakref.ReferenceType", asyncio.Lock]] = {}


def lock_for(host: str, port: int = 22) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = (str(host or ""), int(port or 22))
    hit = _locks.get(key)
    if hit is not None and hit[0]() is loop:
        return hit[1]
    lock = asyncio.Lock()
    _locks[key] = (weakref.ref(loop), lock)
    return lock


def lock_for_cfg(cfg: Dict[str, Any]) -> asyncio.Lock:
    return lock_for(str(cfg.get("host") or cfg.get("ssh_host") or ""),
                    int(cfg.get("port") or cfg.get("ssh_port") or 22))


def reset_for_tests() -> None:
    _locks.clear()
