"""需求评审结算服务。

随 FastAPI startup 启动：周期性扫描「评审」阶段的需求单，在截止前 24H 自动结算。

结算规则：
  - 汇总 ``metadata_info.review_feedbacks`` 中的打分，计算平均分
  - 平均分 ≤ 3 分 → 在 ``metadata_info.review_phase`` 标记为 ``supplementing``
    （工单 status 仍为 in_progress，前端据此显示「补充需求」按钮）
  - 平均分 > 3 分 → 工单可推进到下一阶段（排期），无需干预

幂等：
  - 已结算（metadata_info.review_settled=True）的工单不再重复结算
  - 已标记 review_phase=supplementing 的工单不在本服务管辖范围
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.models.task import Ticket, TaskStatus

logger = logging.getLogger(__name__)

# 轮询间隔（秒）：结算不要求秒级，5 分钟足够
POLL_SECONDS = 300
# 结算提前量：截止前 24 小时
SETTLE_BEFORE_HOURS = 24
# 平均分阈值：≤ 此值触发补充需求
PASS_SCORE = 3

_scheduler_task: Optional[asyncio.Task] = None


def _compute_avg_score(feedbacks: dict) -> float:
    """从 review_feedbacks 计算平均分；无有效打分返回 0。"""
    if not feedbacks:
        return 0.0
    scores = []
    for _uname, fb in feedbacks.items():
        try:
            s = int((fb or {}).get("score", 0))
            if 1 <= s <= 5:
                scores.append(s)
        except (TypeError, ValueError):
            continue
    if not scores:
        return 0.0
    return sum(scores) / len(scores)


async def _settle_due_reviews(db: AsyncSession) -> int:
    """扫描到期的评审需求单并结算，返回结算条数。"""
    # curr_step_endtime 约定用 naive UTC 存库，查询窗口也必须用 UTC
    now = datetime.utcnow()
    # 截止前 24H 的时间窗口：endtime 在 (now, now + 24H] 之间
    window_end = now + timedelta(hours=SETTLE_BEFORE_HOURS)

    rows = (await db.execute(
        select(Ticket).where(
            Ticket.task_type == "requirement",
            Ticket.curr_step_name == "评审",
            Ticket.status == TaskStatus.IN_PROGRESS.value,
            Ticket.curr_step_endtime.is_not(None),
            Ticket.curr_step_endtime > now,
            Ticket.curr_step_endtime <= window_end,
        )
    )).scalars().all()

    settled = 0
    for ticket in rows:
        meta = dict(ticket.metadata_info or {})
        # 幂等：已结算过的不再处理
        if meta.get("review_settled"):
            continue
        feedbacks = dict(meta.get("review_feedbacks") or {})
        # 无人打分也不结算（等截止）
        if not feedbacks:
            continue

        avg = _compute_avg_score(feedbacks)
        meta["review_avg_score"] = round(avg, 2)
        meta["review_settled"] = True
        meta["review_settled_at"] = int(time.time())

        if avg <= PASS_SCORE:
            # 均分 ≤ 3：标记为补充需求状态（status 不变，用 meta 标记）
            meta["review_phase"] = "supplementing"
            meta["review_need_supplement"] = True
            logger.info(
                f"[ReviewSettle] 需求单 #{ticket.id} 均分={avg}≤{PASS_SCORE}，标记为补充需求"
            )
        else:
            meta["review_phase"] = "approved"
            meta["review_need_supplement"] = False
            logger.info(
                f"[ReviewSettle] 需求单 #{ticket.id} 均分={avg}>{PASS_SCORE}，评审通过"
            )

        ticket.metadata_info = meta
        settled += 1

    if settled:
        await db.commit()
    return settled


async def _worker_loop() -> None:
    """结算 Worker 主循环。"""
    while True:
        await asyncio.sleep(POLL_SECONDS)
        try:
            async with AsyncSessionLocal() as db:
                settled = await _settle_due_reviews(db)
            if settled:
                logger.info(f"[ReviewSettle] 本轮结算 {settled} 条需求单")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("[ReviewSettle] 结算循环异常，等待下轮重试")


def start_requirement_review_worker() -> None:
    """启动评审结算 Worker（随 FastAPI startup 调用）。"""
    global _scheduler_task
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(_worker_loop())
        logger.info("[ReviewSettle] 需求评审结算 Worker 已启动")


def stop_requirement_review_worker() -> None:
    """停止结算 Worker（随 FastAPI shutdown 调用）。"""
    global _scheduler_task
    if _scheduler_task and not _scheduler_task.done():
        _scheduler_task.cancel()
    _scheduler_task = None
