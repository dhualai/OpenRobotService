"""学习任务逾期提醒服务。

扫描「创建超过 N 天仍未完成」的课程/题目，按用户聚合后发送每日提醒。

触发口径：
- 课程（LearningArticle）满足 enabled + active_version>0 + deleted_at IS NULL
  + created_at < now - LEARNING_REMINDER_OVERDUE_DAYS
- 用户对该课程当前版本的所有 approved + enabled 题目均已作答 = 已完成；
  否则计入未完成数量
- 仅对「至少有过答题记录」的用户发送（避免打扰从未进入学习中心的人）

调用方式：由 learning_reminder_worker 每日定时调用 run_learning_reminder()。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from sqlalchemy import select

from app.core.config import settings
from app.core.database import db_manager
from app.models.learning import (
    LearningAnswer,
    LearningArticle,
    LearningQuestion,
)

logger = logging.getLogger(__name__)


def _utcnow_naive() -> datetime:
    """与项目其余时间列一致的 naive UTC（learning_articles.created_at 为 naive）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _overdue_cutoff() -> datetime:
    return _utcnow_naive() - timedelta(days=settings.LEARNING_REMINDER_OVERDUE_DAYS)


def _fetch_overdue_articles(db) -> List[Any]:
    """已发布且创建超过阈值天数的课程（按创建时间升序）。"""
    return list((db.execute(
        select(LearningArticle)
        .where(
            LearningArticle.deleted_at.is_(None),
            LearningArticle.enabled.is_(True),
            LearningArticle.active_version > 0,
            LearningArticle.created_at < _overdue_cutoff(),
        )
        .order_by(LearningArticle.created_at.asc())
    )).scalars().all())


def _fetch_active_questions(db, article_ids: List[str]) -> List[Any]:
    """课程下 approved + enabled 的题目（不过滤版本，由调用方按 active_version 过滤）。"""
    if not article_ids:
        return []
    return list((db.execute(
        select(LearningQuestion).where(
            LearningQuestion.article_id.in_(article_ids),
            LearningQuestion.review_status == "approved",
            LearningQuestion.enabled.is_(True),
        )
    )).scalars().all())


def _batch_user_answers(db, user_ids: List[str], question_ids: List[str]) -> Dict[str, set]:
    """一次性查所有用户在指定题目上的已答题集合，避免 N+1 查询。"""
    if not user_ids or not question_ids:
        return {}
    rows = (db.execute(
        select(LearningAnswer.user_id, LearningAnswer.question_id).where(
            LearningAnswer.user_id.in_(user_ids),
            LearningAnswer.question_id.in_(question_ids),
        )
    )).all()
    answer_map: Dict[str, set] = {}
    for user_id, qid in rows:
        answer_map.setdefault(user_id, set()).add(qid)
    return answer_map


def run_learning_reminder() -> Dict[str, Any]:
    """执行一轮学习逾期提醒扫描，返回统计结果。"""
    if not settings.LEARNING_REMINDER_ENABLED:
        logger.info("[LearningReminder] 开关已关闭，跳过")
        return {"sent": 0, "skipped": "disabled"}

    db = db_manager.get_db()
    try:
        articles = _fetch_overdue_articles(db)
        if not articles:
            logger.info("[LearningReminder] 无逾期课程，跳过")
            return {"sent": 0, "articles": 0}

        article_ids = [a.id for a in articles]
        article_version_map = {a.id: a.active_version for a in articles}

        questions = _fetch_active_questions(db, article_ids)
        # 只统计与 active_version 匹配的题目
        active_questions = [
            q for q in questions
            if article_version_map.get(q.article_id) == q.article_version
        ]
        if not active_questions:
            logger.info("[LearningReminder] 逾期课程无当前版本题目，跳过")
            return {"sent": 0, "articles": len(articles)}

        question_ids = [q.id for q in active_questions]
        # 课程 → 题目集合映射（预计算一次，避免每用户重复查）
        article_question_map: Dict[str, set] = {}
        for q in active_questions:
            article_question_map.setdefault(q.article_id, set()).add(q.id)

        total_questions = len(question_ids)
        total_overdue_articles = len(articles)

        # 找出所有至少有过答题记录的用户（避免打扰从未进入学习中心的人）
        interacting_user_ids = list(
            (db.execute(
                select(LearningAnswer.user_id).distinct()
            )).scalars().all()
        )
        if not interacting_user_ids:
            logger.info("[LearningReminder] 无答题用户，跳过")
            return {"sent": 0, "articles": total_overdue_articles}

        # 批量查询所有用户的答题情况
        answer_map = _batch_user_answers(db, interacting_user_ids, question_ids)

        # 最旧的逾期课程标题作为通知标题
        oldest_article_title = articles[0].title or "学习课程"
        overdue_days = settings.LEARNING_REMINDER_OVERDUE_DAYS

        sent = 0
        skipped = 0
        for user_id in interacting_user_ids:
            answered_qids = answer_map.get(user_id, set()) & set(question_ids)
            uncompleted_questions = total_questions - len(answered_qids)
            if uncompleted_questions <= 0:
                skipped += 1
                continue

            # 计算该用户已完成的逾期课程数
            completed_articles = 0
            for _article_id, qids in article_question_map.items():
                if qids and qids.issubset(answered_qids):
                    completed_articles += 1
            uncompleted_articles = total_overdue_articles - completed_articles

            try:
                from app.utils.notification_utils import NotificationUtils
                import asyncio

                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    result = loop.run_until_complete(
                        NotificationUtils.send_learning_reminder_notification(
                            course_title=oldest_article_title,
                            overdue_days=overdue_days,
                            uncompleted_courses=uncompleted_articles,
                            uncompleted_questions=uncompleted_questions,
                            user_names=[user_id],
                            token=None,
                        )
                    )
                finally:
                    loop.close()

                if result and result.get("code") == 200:
                    sent += 1
                    logger.info(
                        f"[LearningReminder] 已通知 user={user_id} "
                        f"未完成课程={uncompleted_articles} 未完成题目={uncompleted_questions}"
                    )
                else:
                    logger.warning(f"[LearningReminder] 通知返回异常 user={user_id}: {result}")
            except Exception as e:
                logger.error(f"[LearningReminder] 发送通知失败 user={user_id}: {e}")

        logger.info(
            f"[LearningReminder] 本轮完成：发送 {sent} 条，已完成跳过 {skipped} 条，"
            f"逾期课程 {total_overdue_articles} 门"
        )
        return {"sent": sent, "skipped_completed": skipped, "articles": total_overdue_articles}
    except Exception as e:
        logger.error(f"[LearningReminder] 扫描异常: {e}")
        return {"sent": 0, "error": str(e)}
    finally:
        db.close()
