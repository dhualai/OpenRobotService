"""运行登记的统一入口：discuss / diagnose 共用的去重、取消和收尾。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict

from ai.agents.AiTaskPlatform.runtime import run_registry

logger = logging.getLogger(__name__)


async def run_guarded(
    *,
    ticket_id: str,
    question: str,
    kind: str,
    duplicate: Callable[[Any], Dict[str, Any]],
    runner: Callable[[Any], Awaitable[Dict[str, Any]]],
) -> Dict[str, Any]:
    """登记运行并执行 runner；重复请求直接返回 duplicate 的提示。

    取消、失败和正常结束都走同一套状态收尾，避免两个入口各写一份。
    """
    run, dup = run_registry.begin(ticket_id=ticket_id, question=question, kind=kind)
    if dup is not None:
        logger.info(f"[{kind}] 重复提交，复用在跑运行 task={ticket_id} run={dup.run_id}")
        return duplicate(dup)

    previous = run_registry.current_run()
    run_registry.set_current(run)
    try:
        result = await runner(run)
    except asyncio.CancelledError:
        run_registry.finish(run.run_id, run_registry.STATUS_CANCELLED)
        raise
    except Exception:
        run_registry.finish(run.run_id, run_registry.STATUS_FAILED)
        raise
    finally:
        run_registry.set_current(previous)
    run_registry.finish(run.run_id, run_registry.STATUS_DONE)
    return result
