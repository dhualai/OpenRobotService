"""解决方式总结 Worker — 结束工单 AI 确认弹窗的后台总结服务

设计（模式 B：即时 + 异步回写 + 并行）：
  - 后端先保存生成请求，Redis 通知与数据库扫描共用领取逻辑
  - Worker 起 N（resolution_worker_concurrency，默认 10）个并行消费者协程
  - 每个消费者用 BRPOP 阻塞取一个任务，取到后独立并行处理，互不影响
  - 每个任务只做一轮 LLM 对话（快速简短），取材：ai_summary + 其后新评论 + description/diagnosis.solution
  - 结果写 metadata_info.resolution_draft（草案），前端轮询读取回填
  - 无内容 → 不调 LLM，写空串（占位提示由前端 placeholder 控制）

进程模型：
  - 与 backend 为独立进程；不直接推 WS（ConnectionManager 在 backend 进程内存），
    前端通过 POST /api/tasks/{id}/resolution-summary 轮询状态。
"""

import asyncio
import re
import time
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import uuid4

from ai.config import get_ai_config
from ai.core.logging import get_logger
from ai.core.llm import get_llm_client
from ai.agents.AiTaskPlatform.contexts import author_display_name
from ai.agents.AiTaskPlatform.prompts import (
    RESOLUTION_FULL_TEMPLATE,
    RESOLUTION_INCREMENTAL_TEMPLATE,
    RESOLUTION_SYSTEM_PROMPT,
)

logger = get_logger("TASK_AGENT")

# 与弹窗的 30 秒等待窗口保持一致。领取后每 4 秒续期，进程退出后可在窗口内接管。
REQUEST_SECONDS = 30
CLAIM_SECONDS = 12


def _utcnow():
    return datetime.now(timezone.utc)


def _owns_claim(meta, request_id, token, now):
    return (_can_save(meta, request_id) and bool(token)
            and meta.get("resolution_claim_token") == token
            and (meta.get("resolution_claim_until") or "") > now.isoformat())


async def _summarize_resolution(task_id: int, llm, request_id: str | None = None) -> tuple[str, bool]:
    """对单个工单生成"问题解决方式"总结（只一轮 LLM，快速简短）。

    Returns:
        (summary_text, has_ai)
          summary_text: 总结文本；无内容时为 ""（前端 placeholder 兜底）
          has_ai:       是否有可用内容/是否成功生成
    """
    from app.models.task import Task, TaskComment
    from app.core.db import SessionLocal
    from ai.agents.AiTaskPlatform.contexts.comments import comments_after_summary

    db = SessionLocal()
    task = None
    try:
        comments = db.query(TaskComment).filter(
            TaskComment.task_id == task_id, TaskComment.is_public.is_(True)
        ).order_by(TaskComment.created_at.asc()).all()

        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            logger.warning(f"Resolution #{task_id}: 工单不存在，跳过")
            return "", False

        task_title = task.title or ""
        task_desc = task.description or ""
        meta = dict(task.metadata_info or {})
        if not _can_save(meta, request_id):
            return "", False
        diag = meta.get("diagnosis", {}) or {}
        diag_summary = diag.get("problem_summary", "") or ""
        diag_solution = diag.get("solution", "") or ""

        # ai_summary 是历史讨论的浓缩结论；解决方式在其基础上 + 摘要之后的新评论提炼（含 AI/U老师）
        from ai.core.task_adapter import public_summary_meta
        last_summary_text = public_summary_meta(db, task_id, meta).get("ai_summary", "") or ""
        rows = comments_after_summary(comments, meta) if last_summary_text else comments
        new_comments = [c for c in rows if (c.content or "").strip()]
    finally:
        db.close()

    # 组装历史对话行（ORS-1214：剔除图片/附件占位行与纯 Markdown 图片行，
    # 避免占位符 [图片] 被 LLM 原样抄进总结；全是占位内容的评论直接跳过）
    placeholder_only = re.compile(r"^\[(?:图片|文件|视频|语音|附件)\]$")
    md_image_only = re.compile(r"^!\[[^\]]*\]\([^)]+\)\s*$")
    history_lines = []
    for c in new_comments[-20:]:
        raw = (c.content or "").strip()
        if not raw or placeholder_only.match(raw) or md_image_only.match(raw):
            continue
        author = author_display_name(c.created_by)
        history_lines.append(f"[{author}] {raw[:200]}")
    history_text = "\n".join(history_lines) if history_lines else ""

    # 判断是否有可总结内容：ai_summary / 讨论评论 / diagnosis 方案 / 问题描述 任一存在即尝试总结
    has_material = bool(last_summary_text.strip()) or bool(history_text.strip()) or bool(diag_solution)

    if not has_material:
        # 无任何内容 → 不调 LLM，返回空串（前端 placeholder【请补充解决方法】）
        logger.info(f"Resolution #{task_id}: 无可用材料(无摘要/无讨论/无诊断方案)，不调 LLM")
        return "", False

    try:
        if last_summary_text:
            prompt = RESOLUTION_INCREMENTAL_TEMPLATE.format(
                previous_summary=last_summary_text,
                discussion_history=history_text or "（无新增讨论）",
            )
        else:
            prompt = RESOLUTION_FULL_TEMPLATE.format(
                title=task_title or f"工单 #{task_id}",
                description=task_desc or "",
                diagnosis_summary=(diag_summary or diag_solution or "无"),
                discussion_history=history_text or "（无）",
            )
        # 任务级超时：避免单个卡住拖慢（只在个人消费者内超时，不影响其他）
        summary = await asyncio.wait_for(
            llm.complete(
                prompt=prompt,
                system_prompt=RESOLUTION_SYSTEM_PROMPT,
                max_tokens=300,
                temperature=0.3,
            ),
            timeout=get_ai_config().resolution_worker_wait_timeout,
        )
        summary_text = summary.strip()
        # LLM 判定"无真正解决方案"（只输出 NO_SOLUTION）→ 视为无方案，返回空
        if summary_text.upper() in ("NO_SOLUTION", "__NO_SOLUTION__"):
            logger.info(f"Resolution #{task_id}: LLM 判定无真正解决方案 (NO_SOLUTION)")
            return "", False
        return summary_text, True
    except Exception:
        logger.exception("Resolution #%s: LLM 总结失败", task_id)
        raise


def _can_save(meta: dict, request_id: str | None) -> bool:
    # 兼容旧队列中的纯数字 ID，但不允许旧任务覆盖新一轮或已确认的内容。
    if meta.get("resolution_draft") or meta.get("resolution_summary") or meta.get("resolution_gen_state") == "confirmed":
        return False
    if request_id is None:
        return not meta.get("resolution_request_id")
    return meta.get("resolution_gen_state") == "pending" and meta.get("resolution_request_id") == request_id


def _save_resolution_draft(task_id: int, summary_text: str | None, request_id: str | None,
                           token: str | None = None) -> None:
    from app.models.task import Task
    from app.core.db import SessionLocal

    with SessionLocal() as db:
        task = db.query(Task).filter(Task.id == task_id).with_for_update().first()
        if not task:
            return
        meta = dict(task.metadata_info or {})
        if not request_id or not _owns_claim(meta, request_id, token, _utcnow()):
            logger.info("Resolution #%s: 跳过已取消、过期或已有结果的任务", task_id)
            return
        if summary_text is None:
            state = "failed"
        elif summary_text.strip():
            state = "done"
            meta["resolution_draft"] = summary_text
        else:
            state = "empty"
            meta["resolution_empty_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        meta["resolution_gen_state"] = state
        for key in ("resolution_claimed", "resolution_claim_token", "resolution_claim_until"):
            meta.pop(key, None)
        task.metadata_info = meta
        db.commit()
        logger.info("Resolution #%s: 已保存状态 %s", task_id, state)


def _pending_requests(limit: int) -> list[tuple[int, str]]:
    """仅扫描新协议且仍在等待窗口内的请求，避免恢复时重放过期积压。"""
    from app.core.db import SessionLocal
    from app.models.task import Task
    from sqlalchemy import and_, or_

    now = _utcnow()
    cutoff = (now - timedelta(seconds=REQUEST_SECONDS)).isoformat()
    legacy_cutoff = (now - timedelta(seconds=CLAIM_SECONDS)).isoformat()
    meta = Task.metadata_info
    requested = meta["resolution_requested_at"].as_string()
    token = meta["resolution_request_id"].as_string()
    until = meta["resolution_claim_until"].as_string()
    with SessionLocal() as db:
        return db.query(Task.id, token).filter(
            meta["resolution_gen_state"].as_string() == "pending",
            requested >= cutoff,
            token.isnot(None),
            or_(until <= now.isoformat(),
                and_(until.is_(None), or_(meta["resolution_claimed"].as_boolean().is_(None),
                                          requested <= legacy_cutoff))),
        ).order_by(requested).limit(limit).all()


def _claim_request(task_id: int, request_id: str) -> str | None:
    """Redis 和扫描用同一把行锁。每次接管换令牌，旧消费者不能覆盖新结果。"""
    from app.core.db import SessionLocal
    from app.models.task import Task

    with SessionLocal() as db:
        task = db.query(Task).filter(Task.id == task_id).with_for_update().first()
        meta = dict(task.metadata_info or {}) if task else {}
        now = _utcnow()
        requested = meta.get("resolution_requested_at") or ""
        if not _can_save(meta, request_id) or requested < (now - timedelta(seconds=REQUEST_SECONDS)).isoformat():
            return None
        until = meta.get("resolution_claim_until")
        if until and until > now.isoformat():
            return None
        # 旧版只有布尔标记，按发起时间留出一次领取期。
        legacy_cutoff = (now - timedelta(seconds=CLAIM_SECONDS)).isoformat()
        if not until and meta.get("resolution_claimed") and requested > legacy_cutoff:
            return None
        token = uuid4().hex
        task.metadata_info = {**meta, "resolution_claimed": True, "resolution_claim_token": token,
                              "resolution_claim_until": (now + timedelta(seconds=CLAIM_SECONDS)).isoformat()}
        db.commit()
        return token


def _renew_claim(task_id, request_id, token):
    from app.core.db import SessionLocal
    from app.models.task import Task

    with SessionLocal() as db:
        task = db.query(Task).filter(Task.id == task_id).with_for_update().first()
        now = _utcnow()
        meta = (task.metadata_info or {}) if task else {}
        if not _owns_claim(meta, request_id, token, now):
            return False
        task.metadata_info = {**meta, "resolution_claim_until": (now + timedelta(seconds=CLAIM_SECONDS)).isoformat()}
        db.commit()
        return True


async def _keep_claim(task_id, request_id, token):
    while True:
        await asyncio.sleep(CLAIM_SECONDS / 3)
        try:
            if not await asyncio.to_thread(_renew_claim, task_id, request_id, token):
                return
        except Exception:
            logger.exception("Resolution #%s: 续期失败，稍后重试", task_id)


def _upgrade_legacy_request(task_id):
    """旧队列只有工单号。先补请求 ID，使生成期间的撤销和评论变更同样有效。"""
    from app.core.db import SessionLocal
    from app.models.task import Task

    with SessionLocal() as db:
        task = db.query(Task).filter(Task.id == task_id).with_for_update().first()
        if not task or not _can_save(task.metadata_info or {}, None):
            return None
        request_id = uuid4().hex
        task.metadata_info = {**(task.metadata_info or {}), "resolution_request_id": request_id,
                              "resolution_gen_state": "pending", "resolution_requested_at": _utcnow().isoformat()}
        db.commit()
        return request_id


async def _process_one(task_id: int, llm, request_id: str | None = None) -> None:
    try:
        if not request_id:
            request_id = await asyncio.to_thread(_upgrade_legacy_request, task_id)
            if not request_id:
                return
        token = await asyncio.to_thread(_claim_request, task_id, request_id)
        if not token:
            return
    except Exception:
        logger.exception("Resolution #%s: 领取失败，等待数据库扫描", task_id)
        return
    heartbeat = asyncio.create_task(_keep_claim(task_id, request_id, token))
    try:
        try:
            summary_text, _ = await _summarize_resolution(task_id, llm, request_id)
        except Exception:
            logger.exception("Resolution #%s: 生成失败", task_id)
            summary_text = None
        try:
            await asyncio.to_thread(_save_resolution_draft, task_id, summary_text, request_id, token)
        except Exception:
            logger.exception("Resolution #%s: 保存失败", task_id)
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)


async def _consumer(queue_key: str, llm, stop_event: asyncio.Event) -> None:
    """Redis 暂时不可用时重新建连，连续失败按 1～30 秒退避。"""
    import redis.asyncio as aioredis

    delay = 1
    while not stop_event.is_set():
        r = None
        try:
            r = aioredis.from_url(get_ai_config().redis_url or "redis://localhost:6379/0")
            while not stop_event.is_set():
                result = await asyncio.wait_for(r.brpop(queue_key, timeout=1), timeout=3)
                delay = 1
                if not result:
                    continue
                _, raw = result
                try:
                    payload = raw.decode() if isinstance(raw, bytes) else str(raw)
                    number, _, token = payload.partition(":")
                    task_id = int(number)
                except ValueError:
                    logger.warning("Resolution: 非法任务载荷，忽略")
                    continue
                logger.info("Resolution[consume] 消费到任务 #%s (队列=%s)", task_id, queue_key)
                await _process_one(task_id, llm, token or None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Resolution consumer 异常，%ss 后重连: %s", delay, exc)
        finally:
            if r is not None:
                try:
                    await r.aclose()
                except Exception:
                    logger.warning("Resolution Redis 连接关闭失败", exc_info=True)
        if not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                delay = min(delay * 2, 30)


async def _scan_pending(llm, stop_event: asyncio.Event, limit: int) -> None:
    """即使 Redis 无法写入或消费者暂时断开，也能处理已落库的请求。"""
    while not stop_event.is_set():
        try:
            rows = await asyncio.to_thread(_pending_requests, limit)
            if rows:
                logger.info("Resolution[scan] 数据库待领取 %s 条", len(rows))
                await asyncio.gather(*(_process_one(tid, llm, token) for tid, token in rows))
        except Exception:
            logger.exception("Resolution[scan] 数据库扫描失败，稍后重试")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass


class ResolutionSummaryWorker:
    """解决方式总结 Worker — Redis 队列 + N 个并行消费者。

    使用方式:
        worker = ResolutionSummaryWorker()
        task = asyncio.create_task(worker.run())
        # ... 运行中 ...
        await worker.stop()

    对外入队接口（后端调）：
        await worker.enqueue(task_id)   # LPUSH 到队列
    """

    def __init__(self, concurrency: Optional[int] = None):
        cfg = get_ai_config()
        self.concurrency = concurrency or cfg.resolution_worker_concurrency
        self.queue_key = cfg.resolution_worker_queue
        self._stop = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._consumers: list[asyncio.Task] = []
        self._llm = None

    async def enqueue(self, task_id: int) -> None:
        """把任务推入解决方式总结队列（即时 + 异步处理）。"""
        import redis.asyncio as aioredis
        from ai.config import get_ai_config as _cfg
        try:
            r = aioredis.from_url(_cfg().redis_url or "redis://localhost:6379/0")
            try:
                await r.lpush(self.queue_key, str(int(task_id)))
            finally:
                await r.aclose()
        except Exception as e:
            logger.warning(f"Resolution enqueue #{task_id} 失败: {e}")

    async def run(self) -> None:
        """启动 N 个并行消费者。"""
        logger.info(f"解决方式总结 Worker 启动，并行数={self.concurrency}, 队列={self.queue_key}")
        try:
            self._llm = await get_llm_client()
        except Exception as e:
            logger.warning(f"解决方式总结 Worker 获取 LLM 客户端失败: {e}")
            self._llm = None

        for i in range(self.concurrency):
            c = asyncio.create_task(_consumer(self.queue_key, self._llm, self._stop))
            self._consumers.append(c)
        self._consumers.append(asyncio.create_task(
            _scan_pending(self._llm, self._stop, self.concurrency)
        ))
        if self._consumers:
            await asyncio.gather(*self._consumers, return_exceptions=True)

    async def stop(self) -> None:
        """优雅关闭：置停止事件，等待消费者退出。"""
        if not self._stop.is_set():
            self._stop.set()
        for c in self._consumers:
            c.cancel()
        if self._consumers:
            try:
                await asyncio.wait_for(asyncio.gather(*self._consumers, return_exceptions=True), timeout=5)
            except asyncio.TimeoutError:
                pass
        logger.info("解决方式总结 Worker 已停止")


# 模块级单例（供 lifespan 使用）
def resolution_worker_start() -> tuple[ResolutionSummaryWorker, asyncio.Task]:
    """启动 resolver worker（供 ai/run.py lifespan 调用）。

    Returns:
        (worker, task)
    """
    worker = ResolutionSummaryWorker()
    task = asyncio.create_task(worker.run())
    worker._task = task
    return worker, task
