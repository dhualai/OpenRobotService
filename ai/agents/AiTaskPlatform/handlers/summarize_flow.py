"""讨论摘要流程 — 从 pipeline.py 拆分出的 Mixin

含 AiTaskAgent 的 summarize_batch / _summarize_one（保持 self.xxx 调用不变，仅拆分文件）。
summarize = 后端触发，扫描活跃工单，逐条判断是否生成摘要，写 metadata_info.ai_summary。
"""

import time
from datetime import datetime, timezone

from ai.core.logging import get_logger
from ai.agents.AiTaskPlatform.contexts import author_display_name
from ai.agents.AiTaskPlatform.contexts.comments import comments_after_summary
from ai.agents.AiTaskPlatform.prompts import (
    SUMMARIZE_FULL_TEMPLATE,
    SUMMARIZE_INCREMENTAL_TEMPLATE,
    select_system_prompt as _select_system_prompt,
)

logger = get_logger("TASK_AGENT")


async def enqueue_proactive_after_summary(task_id: str) -> bool:
    """摘要更新后把工单送入主动介入队列（失败只告警，不影响摘要主流程）。"""
    try:
        from ai.config import proactive_reply_enabled
        if not proactive_reply_enabled():
            return False
        from ai.agents.AiTaskPlatform.services.proactive_worker import (
            enqueue_proactive_review,
        )
        return await enqueue_proactive_review(task_id)
    except Exception as e:
        logger.warning(f"[summarize] 主动介入入队失败 task={task_id}: {e}")
        return False


def _task_is_platform(task, title: str, desc: str) -> bool:
    """判断任务是否属于摇人吧服务号（平台）场景，用于选 U老师 role。"""
    try:
        from ai.agents.AiTaskPlatform.schemas import TaskContext
        from ai.agents.AiTaskPlatform.contexts.contexts import is_platform_ticket
        t = task.title if (task is not None and getattr(task, "title", None)) else (title or "")
        d = task.description if (task is not None and getattr(task, "description", None)) else (desc or "")
        return is_platform_ticket(TaskContext(task_id="0", title=t or "", description=d or ""))
    except Exception:
        return False


def _comment_image_descs(c) -> list:
    """评论附件里的图片 VLM 描述（ORS-1035：上传链路打标后随 attachments JSON 落库）。

    只认 dict 形态且带 desc 的（历史纯 path 字符串无描述，跳过）；每条截 120 字，
    每条评论最多带 3 张，防止长描述挤占摘要 token。"""
    out = []
    for a in (getattr(c, "attachments", None) or []):
        if not isinstance(a, dict):
            continue
        d = str(a.get("desc") or "").strip()
        if not d:
            continue
        name = str(a.get("filename") or a.get("path") or "图")
        out.append(f"{name[:24]}：{d[:120]}")
        if len(out) >= 3:
            break
    return out


def _history_batches(comments, budget=6000):
    """逐批覆盖所有新增正文。超长评论切片，不截断末尾证据。"""
    lines = []
    used = 0
    for c in comments:
        prefix = f"[{author_display_name(c.created_by)}] "
        text = c.content or ""
        images = _comment_image_descs(c)
        if images:
            text += f"（附图：{'；'.join(images)}）"
        size = max(1, budget - len(prefix))
        for start in range(0, len(text), size):
            line = prefix + text[start:start + size]
            if lines and (len(lines) >= 20 or used + len(line) > budget):
                yield "\n".join(lines)
                lines, used = [], 0
            lines.append(line)
            used += len(line) + 1
    if lines:
        yield "\n".join(lines)


class SummarizeFlow:
    _SUMMARY_MIN_NEW_COMMENTS = 2
    _SUMMARY_ACTIVE_STATUSES = ("new", "pending", "in_progress")

    # ============================================================
    # summarize — 讨论摘要（后端触发 → 扫描所有活跃工单 → 逐条判断生成）
    # ============================================================

    async def summarize_batch(self) -> dict:
        """后端触发入口：扫描处理中工单，按新增讨论更新摘要并补偿主动判断"""
        from app.models.task import Task, TaskStatus
        from app.core.database import SessionLocal

        t0 = time.perf_counter()
        self._pop_trace()
        await self._ensure_clients()

        db = SessionLocal()
        try:
            tasks = db.query(Task.id).filter(
                Task.status == TaskStatus.IN_PROGRESS
            ).all()
        finally:
            db.close()

        results = []
        for task in tasks:
            try:
                r = await self._summarize_one(str(task.id))
                results.append(r)
            except Exception as e:
                logger.error(f"Summarize #{task.id} failed: {e}")
                results.append({"task_id": str(task.id), "error": str(e)[:100]})

        generated = sum(1 for r in results if not r.get("skipped") and not r.get("error"))
        skipped = sum(1 for r in results if r.get("skipped"))
        failed = sum(1 for r in results if r.get("error"))

        total_ms = round((time.perf_counter() - t0) * 1000)
        logger.info(f"Summarize batch done: {len(tasks)}工单, {generated}生成/{skipped}跳过/{failed}失败, {total_ms}ms")
        return {
            "total": len(tasks),
            "generated": generated,
            "skipped": skipped,
            "failed": failed,
            "items": results,
            "_total_ms": total_ms,
        }

    async def _summarize_one(self, task_id: str) -> dict:
        """单条工单摘要：读DB→判断→生成→写DB"""
        from app.models.task import Task, TaskComment
        from app.core.database import SessionLocal

        t0 = time.perf_counter()
        tid_int = int(task_id)

        from ai.core.task_adapter import public_summary_meta

        with SessionLocal() as db:
            task = db.get(Task, tid_int)
            if task is None:
                return {"task_id": task_id, "skipped": True, "reason": "task_not_found"}
            task_title, task_desc = task.title, task.description
            original = task.metadata_info or {}
            original_cursor = original.get("ai_summary_last_comment_id")
            meta = public_summary_meta(db, tid_int, original)
            query = db.query(TaskComment).filter(
                TaskComment.task_id == tid_int, TaskComment.is_public.is_(True)
            )
            cursor = meta.get("ai_summary_last_comment_id")
            if isinstance(cursor, int) and cursor > 0:
                query = query.filter(TaskComment.id > cursor)
            comments = query.order_by(TaskComment.id).all()
            diag = meta.get("diagnosis", {})
            diag_summary = diag.get("problem_summary", "") or ""

            # 取工单处理人/创建人作为"当前用户"注入画像（摘要按处理人身份调整侧重点）
            task_username = (task.assigned_to or task.created_by or "").strip()

            last_summary_text = meta.get("ai_summary", "") or ""
            summary_comments = [
                c for c in comments_after_summary(comments, meta) if (c.content or "").strip()
            ]
            # U老师的回复参与摘要，但不计入触发门槛。
            new_comments = [c for c in summary_comments if c.created_by != "U老师"]

        if len(new_comments) < self._SUMMARY_MIN_NEW_COMMENTS:
            # 上次已保存摘要但 Redis 入队或消费失败，复用摘要，不重复调用模型。
            pending = int(meta.get("ai_proactive_pending_id") or 0)
            checked = int(meta.get("ai_proactive_checked_comment_id") or 0)
            queued = bool(last_summary_text and pending > checked and await enqueue_proactive_after_summary(task_id))
            return {
                "proactive_queued": queued,
                "task_id": task_id,
                "skipped": True,
                "reason": f"新评论不足({len(new_comments)}/{self._SUMMARY_MIN_NEW_COMMENTS})",
                "new_comments": len(new_comments),
                "_total_ms": round((time.perf_counter() - t0) * 1000),
            }

        # 用户画像注入（按工单处理人身份调整摘要侧重点）
        system_prompt = _select_system_prompt(_task_is_platform(task, task_title, task_desc), "summarize")
        system_prompt += (
            "\n区分已证实事实、个人推测和计划。计划只能标为拟尝试，不能改写为必需步骤、"
            "已完成操作或验证结论。不得补写讨论中没有依据的生效方式或操作。"
        )
        if task_username:
            try:
                from ai.core.user_profile import resolve_user_profile, format_user_profile_block
                profile = await resolve_user_profile(task_username)
                profile_block = format_user_profile_block(profile)
                if profile_block:
                    system_prompt = f"{system_prompt}\n\n{profile_block}"
            except Exception as e:
                logger.warning(f"[summarize] 用户画像解析失败(降级无画像): task={task_id}, user={task_username}, err={e}")

        summary_text = last_summary_text
        for history_text in _history_batches(summary_comments):
            if summary_text:
                prompt = SUMMARIZE_INCREMENTAL_TEMPLATE.format(
                    previous_summary=summary_text, discussion_history=history_text,
                )
            else:
                prompt = SUMMARIZE_FULL_TEMPLATE.format(
                    title=task_title or f"工单 #{task_id}", description=task_desc or "",
                    diagnosis_summary=diag_summary or "无", discussion_history=history_text,
                )
            summary_text = (await self._llm_client.complete(
                prompt=prompt, system_prompt=system_prompt, max_tokens=300, temperature=0.3,
            ) or "").strip()
            if not summary_text:
                return {"task_id": task_id, "skipped": True, "reason": "empty_summary"}

        # 全部批次成功才推进游标。锁只覆盖写入，避免并行摘要覆盖新进度和主动介入锁。
        from ai.config import proactive_reply_enabled
        with SessionLocal() as db:
            task = db.query(Task).filter(Task.id == tid_int).with_for_update().first()
            if task is None or (task.metadata_info or {}).get("ai_summary_last_comment_id") != original_cursor:
                return {"task_id": task_id, "skipped": True, "reason": "stale_summary"}
            meta = dict(task.metadata_info or {})
            meta["ai_summary"] = summary_text
            meta["ai_summary_public_only"] = True
            meta["ai_summary_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            meta["ai_summary_last_comment_id"] = summary_comments[-1].id
            if proactive_reply_enabled():
                meta["ai_proactive_pending_id"] = summary_comments[-1].id
            task.metadata_info = meta
            db.commit()

        proactive_queued = await enqueue_proactive_after_summary(task_id)
        logger.info(
            f"Summarize #{task_id}: 生成完成, new_comments={len(new_comments)}, "
            f"proactive_queued={proactive_queued}"
        )
        return {
            "task_id": task_id,
            "summary": summary_text,
            "new_comments": len(new_comments),
            "skipped": False,
            "stored_in": "metadata_info.ai_summary",
            "proactive_queued": proactive_queued,
            "_total_ms": round((time.perf_counter() - t0) * 1000),
        }
