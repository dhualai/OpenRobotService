"""独立的服务间路由，使用同步密钥，不依赖用户 JWT。"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_db as get_db
from app.integrations.api import verify_sync_api_key
from app.models.task import TaskComment
from app.modules.tasks.api.ws import manager, ws_broadcast_comment
from app.modules.tasks.services import proactive

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/internal/proactive/due")
async def proactive_due(after: int = 0, _: str = Depends(verify_sync_api_key), db: AsyncSession = Depends(get_db)):
    return await db.run_sync(proactive.due_tasks, after)


@router.get("/{task_id}/internal/proactive")
async def proactive_snapshot(task_id: int, _: str = Depends(verify_sync_api_key), db: AsyncSession = Depends(get_db)):
    data = await db.run_sync(proactive.snapshot, task_id)
    if data is None:
        raise HTTPException(status_code=404, detail="工单不存在")
    return data


@router.post("/{task_id}/internal/proactive")
async def proactive_change(task_id: int, body: proactive.Change, _: str = Depends(verify_sync_api_key),
                           db: AsyncSession = Depends(get_db)):
    try:
        result = await db.run_sync(proactive.change, task_id, body)
        if result.get("reason") == "discussion_changed" and body.token:
            await db.run_sync(proactive.change, task_id, proactive.Change(operation="release", token=body.token))
        newer = None
        if result["ok"] and body.operation == "finish":
            # 兼容未保存待办的旧入口，先在同一事务中登记未处理评论，再唤醒消费者。
            from sqlalchemy import select
            newer = await db.scalar(select(TaskComment).where(
                TaskComment.task_id == task_id, TaskComment.id > body.anchor,
                TaskComment.is_public.is_(True), TaskComment.created_by.notin_(("system", "U老师")),
            ).order_by(TaskComment.id).limit(1))
            if newer is not None:
                await db.run_sync(proactive.record_change, newer)
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        # 不能将锁冲突当成业务拒绝，更不能带着主表锁返回连接池。
        if not exc.connection_invalidated and getattr(exc.orig, "args", ()) and exc.orig.args[0] in (1205, 1213, 3572):
            raise HTTPException(status_code=503, detail="主动回复事务繁忙", headers={"Retry-After": "2"}) from exc
        raise
    if newer is not None:
        await proactive.enqueue_comment(newer)
    if result.get("comment_id"):
        try:
            comment = await db.get(TaskComment, result["comment_id"])
            await ws_broadcast_comment("comment.created", task_id, comment)
        except Exception:
            logger.warning("主动回复广播失败 task=%s", task_id, exc_info=True)
    return result


@router.post("/{task_id}/internal/broadcast-ai-progress")
async def internal_broadcast_ai_progress(
    task_id: int,
    body: dict,
    _: str = Depends(verify_sync_api_key),
):
    """AI 服务跨进程回调：把 AI 执行过程（ai.progress）广播进该工单 WS 房间。

    AI 服务在 Supervisor 派发能力期间逐项推送进度（Claude Code 式动态执行过程），
    由后端转广播给在线客户端实时展示；最终 reply 只写纯答复（不含过程块）。
    鉴权走 X-API-Key，与广播评论一致。best-effort，失败不阻塞 AI 主流程。
    """
    run_id = body.get("run_id")
    phase = body.get("phase", "running")
    todos = body.get("todos") or []
    await manager.broadcast(task_id, {
        "type": "ai.progress",
        "run_id": run_id,
        "phase": phase,
        "todos": todos,
    })
    return {"code": 0, "message": "broadcasted"}
