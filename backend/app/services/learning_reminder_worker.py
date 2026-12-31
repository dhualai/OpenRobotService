"""学习任务逾期提醒每日调度 Worker。

随 FastAPI startup 启动：每天在配置的本地时间点（LEARNING_REMINDER_HOUR）
扫描一次「创建超过 N 天仍未完成」的课程/题目，向有答题记录但未全部完成的用户
发送每日提醒。

调度实现：asyncio 后台任务，睡眠到下一个配置执行时间点后执行，循环往复。
进程重启后从下一个执行时间点继续，错过的时间点不补偿（与 user_info_snapshot 同风格）。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from app.core.config import settings
from app.services.learning_reminder_service import run_learning_reminder

logger = logging.getLogger(__name__)

_scheduler_task: Optional[asyncio.Task] = None


def _seconds_until_next_run() -> float:
    """距下一个 LEARNING_REMINDER_HOUR（本地时间）的秒数。"""
    now = datetime.now()
    target_hour = settings.LEARNING_REMINDER_HOUR
    next_run = now.replace(hour=target_hour, minute=0, second=0, microsecond=0)
    if next_run <= now:
        next_run += timedelta(days=1)
    return (next_run - now).total_seconds()


async def _worker_loop() -> None:
    logger.info(
        f"[LearningReminder] 每日提醒调度器已启动，"
        f"每日 {settings.LEARNING_REMINDER_HOUR}:00 执行"
    )
    while True:
        delay = _seconds_until_next_run()
        next_run = datetime.now() + timedelta(seconds=delay)
        logger.info(f"[LearningReminder] 下次执行时间: {next_run.strftime('%Y-%m-%d %H:%M:%S')}")
        await asyncio.sleep(delay)
        try:
            result = await asyncio.to_thread(run_learning_reminder)
            logger.info(f"[LearningReminder] 本轮执行完成: {result}")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("[LearningReminder] 执行异常，等待下个周期重试")


def start_learning_reminder_worker() -> None:
    """启动每日提醒 Worker（随 FastAPI startup 调用）。"""
    global _scheduler_task
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(_worker_loop())


def stop_learning_reminder_worker() -> None:
    """停止每日提醒 Worker（随 FastAPI shutdown 调用）。"""
    global _scheduler_task
    if _scheduler_task and not _scheduler_task.done():
        _scheduler_task.cancel()
    _scheduler_task = None
