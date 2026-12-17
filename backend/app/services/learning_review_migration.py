from sqlalchemy import or_, select

from app.models.learning import LearningArticle, LearningQuestion
from app.models.task import OperationType, Task, TaskStatus
from app.modules.admin.services import learning_service
from app.services import learning_reviews as reviews


REJECTION_REASON = "审核流程调整为按文章审核，存量待处理题目统一驳回，请修改后按文章重新提交审核。"


def is_legacy(task):
    metadata = task.metadata_info or {}
    return metadata.get("schema_version") != 2 and not metadata.get("migration_processed")


async def migrate_reviews(db, actor, apply=False):
    learning_service.manager(actor)
    candidates = (await db.execute(select(Task).where(Task.source == reviews.SOURCE,
        Task.status.in_(reviews.ACTIVE_STATES)).order_by(Task.created_at, Task.id))).scalars().all()
    article_ids = sorted({task.metadata_info["article_id"] for task in candidates
        if is_legacy(task) and (task.metadata_info or {}).get("article_id")})
    report = {"dry_run": not apply, "articles": []}
    for article_id in article_ids:
        try:
            article_query = select(LearningArticle).where(LearningArticle.id == article_id)
            task_query = select(Task).where(Task.source == reviews.SOURCE, Task.status.in_(reviews.ACTIVE_STATES),
                Task.metadata_info["article_id"].as_string() == article_id).order_by(Task.created_at, Task.id)
            if apply:
                article_query = article_query.with_for_update().execution_options(populate_existing=True)
                task_query = task_query.with_for_update().execution_options(populate_existing=True)
            article = (await db.execute(article_query)).scalar_one_or_none()
            all_tasks = (await db.execute(task_query)).scalars().all()
            tasks = [task for task in all_tasks if is_legacy(task)]
            if not tasks:
                continue
            if any((task.metadata_info or {}).get("schema_version") == 2 for task in all_tasks):
                raise ValueError(f"文章 {article_id} 同时存在新旧活动审核，请先处理冲突")
            identifiers = {identifier for task in tasks for identifier in reviews.member_revisions(task)}
            question_query = select(LearningQuestion).where(or_(LearningQuestion.id.in_(identifiers),
                LearningQuestion.review_status == "pending_review"),
                LearningQuestion.article_id == article_id)
            if apply:
                question_query = question_query.with_for_update().execution_options(populate_existing=True)
            rows = (await db.execute(question_query)).scalars().all()
            identifiers.update(row.id for row in rows)
            entry = {"article_id": article_id, "article_title": article.title if article else "文章已不存在",
                "action": "reject",
                "task_ids": [str(task.id) for task in tasks], "question_ids": sorted(identifiers),
                "assigned_to": sorted({task.assigned_to for task in tasks if task.assigned_to})}
            report["articles"].append(entry)
            if not apply:
                continue
            now = reviews.utcnow()
            for row in rows:
                if row.review_status != "pending_review":
                    continue
                row.review_status = "rejected"
                row.enabled = False
                row.revision += 1
                row.updated_at = now
                learning_service.audit(db, actor, article_id, "question.reject", {"payload": row.payload,
                    "reason": REJECTION_REASON, "migration": True, "article_version": row.article_version}, row.id)
            for task in tasks:
                task.status = TaskStatus.CLOSED
                task.closed_at = task.updated_at = now
                task.metadata_info = {**task.metadata_info, "migration_processed": True,
                    "outcome": "rejected", "reason": REJECTION_REASON}
                reviews.log_operation(db, task, actor, OperationType.STATUS_CHANGE, REJECTION_REASON)
            await db.commit()
        except Exception:
            if apply:
                await db.rollback()
            raise
    return report
