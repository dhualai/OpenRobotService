"""排查进行中的双队列邮箱。

steer：插入本轮。当前日志轮次和能力边界会 drain，纳入正在进行的排查。
followup：结束后跟进。当前排查不会读它，避免跟进被当成这一轮的补充。

只活在进程内存。不跨进程、不落库。
"""

from __future__ import annotations

import asyncio
from typing import Iterable

from . import run_registry

_lock = asyncio.Lock()
_boxes: dict[str, dict[str, list[str]]] = {}


def _key(task_id: str | int | None) -> str:
    return str(task_id or "").strip()


def _lane(lane: str | None) -> str:
    return "followup" if str(lane or "").strip() == "followup" else "steer"


def _empty() -> dict[str, list[str]]:
    return {"steer": [], "followup": []}


def _take(key: str, lane: str) -> list[str]:
    box = _boxes.get(key)
    if not box:
        return []
    items, box[lane] = box[lane], []
    if not any(box.values()):
        _boxes.pop(key, None)
    return items


async def put(task_id: str | int | None, text: str, lane: str = "steer") -> None:
    key = _key(task_id)
    body = (text or "").strip()
    if not key or not body:
        return
    async with _lock:
        if _lane(lane) == "steer":
            owner = run_registry.steering_owner(key)
            if owner and not owner.steering_closed:
                # 先接收运行开始前暂存的补充，顺序为继承、暂存、本轮新增。
                owner.steering.extend(_take(key, "steer"))
                owner.steering.append(body)
                return
        box = _boxes.setdefault(key, _empty())
        box[_lane(lane)].append(body)


async def drain(task_id: str | int | None, lane: str = "steer", *, final: bool = False) -> list[str]:
    """取走指定队列。默认只取 steer，当前排查读不到 followup。"""
    key = _key(task_id)
    if not key:
        return []
    chosen = _lane(lane)
    async with _lock:
        run = run_registry.current_run() if chosen == "steer" else None
        if run and (run.ticket_id != key or run.superseded or run.steering_closed
                    or run.status != run_registry.STATUS_RUNNING):
            return []
        if chosen == "followup":
            return _take(key, chosen)
        owner = run_registry.steering_owner(key)
        if not run:
            return _take(key, chosen) if owner is None else []
        if owner is run:
            run.steering.extend(_take(key, chosen))
        pending = run.steering[run.consumed:]
        run.consumed = len(run.steering)
        # 最终提示已组装，晚到的补充留在工单邮箱，供下轮读取。
        run.steering_closed = final
        return pending


def format_block(texts: Iterable[str]) -> str:
    """拼进最终 discuss prompt 的「工程师本轮补充」段。"""
    parts: list[str] = []
    seen: set[str] = set()
    for raw in texts:
        text = (raw or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        parts.append(f"- {text}")
    if not parts:
        return ""
    return (
        "## 工程师本轮补充\n"
        + "\n".join(parts)
        + "\n请把以上补充纳入本轮分析与答复，不要当成下一轮新问题。"
    )
