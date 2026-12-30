"""独立的服务间路由，使用同步密钥，不依赖用户 JWT。"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_db as get_db
from app.integrations.api import verify_sync_api_key
from app.models.task import TaskComment
from app.modules.tasks.api.ws import ws_broadcast_comment
from app.modules.tasks.services import proactive

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/{task_id}/internal/proactive")
async def proactive_snapshot(task_id: int, _: str = Depends(verify_sync_api_key), db: AsyncSession = Depends(get_db)):
    data = await db.run_sync(proactive.snapshot, task_id)
    if data is None:
        raise HTTPException(status_code=404, detail="工单不存在")
    return data


@router.post("/{task_id}/internal/proactive")
async def proactive_change(task_id: int, body: proactive.Change, _: str = Depends(verify_sync_api_key),
                           db: AsyncSession = Depends(get_db)):
    result = await db.run_sync(proactive.change, task_id, body)
    await db.commit()
    if result["ok"] and body.operation == "finish":
        # 判断期间的事件可能已被另一消费者取走并因锁跳过。释放锁后补投最早未处理的公开发言。
        from sqlalchemy import select
        newer = await db.scalar(select(TaskComment).where(
            TaskComment.task_id == task_id, TaskComment.id > body.anchor,
            TaskComment.is_public.is_(True), TaskComment.created_by.notin_(("system", "U老师")),
        ).order_by(TaskComment.id).limit(1))
        if newer is not None:
            await proactive.enqueue_comment(newer)
    if result.get("comment_id"):
        try:
            comment = await db.get(TaskComment, result["comment_id"])
            await ws_broadcast_comment("comment.created", task_id, comment)
        except Exception:
            logger.warning("主动回复广播失败 task=%s", task_id, exc_info=True)
    return result
