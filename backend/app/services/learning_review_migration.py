from sqlalchemy import or_, select

from app.models.learning import LearningArticle, LearningQuestion
from app.models.task import OperationType, Task, TaskStatus
from app.modules.admin.services import learning_service
from app.services import learning_reviews as reviews


REJECTION_REASON = "审核流程调整为按文章审核，存量已派单题目统一驳回，请按文章重新提交审核。"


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
            assigned = any(task.assigned_to for task in tasks)
            question_filter = LearningQuestion.id.in_(identifiers)
            if assigned:
                question_filter = or_(question_filter, LearningQuestion.review_status == "pending_review")
            question_query = select(LearningQuestion).where(question_filter,
                LearningQuestion.article_id == article_id)
            if apply:
                question_query = question_query.with_for_update().execution_options(populate_existing=True)
            rows = (await db.execute(question_query)).scalars().all()
            mapping = {row.id: row for row in rows}
            identifiers.update(mapping)
            valid = [task for task in tasks if article and article.enabled and
                task.metadata_info.get("article_version") == article.active_version and any(
                    identifier in mapping and mapping[identifier].review_status == "pending_review" and
                    mapping[identifier].article_version == article.active_version and
                    mapping[identifier].revision == revision for identifier, revision in reviews.member_revisions(task).items())]
            primary = valid[0] if valid and not assigned else None
            entry = {"article_id": article_id, "article_title": article.title if article else "文章已不存在",
                "action": "reject" if assigned else "merge" if primary else "cancel",
                "task_ids": [str(task.id) for task in tasks], "question_ids": sorted(identifiers),
                "primary_task_id": str(primary.id) if primary else None,
                "assigned_to": sorted({task.assigned_to for task in tasks if task.assigned_to})}
            report["articles"].append(entry)
            if not apply:
                continue
            now = reviews.utcnow()
            if assigned:
                for row in rows:
                    if row.review_status != "pending_review":
                        continue
                    row.review_status = "rejected"
                    row.enabled = False
                    row.revision += 1
                    row.updated_at = now
                    learning_service.audit(db, actor, article_id, "question.reject", {"payload": row.payload,
                        "reason": REJECTION_REASON, "migration": True, "article_version": row.article_version}, row.id)
            if primary:
                merged = []
                seen = set()
                for task in valid:
                    for identifier in reviews.member_revisions(task):
                        if identifier in mapping and identifier not in seen:
                            row = mapping[identifier]
                            if row.review_status == "pending_review" and row.article_version == article.active_version:
                                merged.append(row)
                                seen.add(identifier)
                reviews.set_members(primary, article, merged, max([row.revision for row in merged] + [1]))
                primary.metadata_info = {**primary.metadata_info, "migration_processed": True,
                    "merged_task_ids": [str(task.id) for task in tasks if task.id != primary.id]}
                reviews.snapshot(db, actor, primary, article, merged)
                reviews.log_operation(db, primary, actor, OperationType.UPDATE, "存量未派单题目按文章合并")
            for task in tasks:
                if primary and task.id == primary.id:
                    continue
                task.status = TaskStatus.CLOSED if assigned else TaskStatus.CANCELED
                task.updated_at = now
                if assigned:
                    task.closed_at = now
                else:
                    task.canceled_at = now
                merged_into = str(primary.id) if primary and task in valid else None
                reason = REJECTION_REASON if assigned else f"已合并至文章审核工单 {merged_into}" if merged_into else "文章版本或待审题目已失效"
                task.metadata_info = {**task.metadata_info, "migration_processed": True,
                    "outcome": "rejected" if assigned else "canceled", "reason": reason,
                    **({"merged_into": merged_into} if merged_into else {})}
                reviews.log_operation(db, task, actor, OperationType.STATUS_CHANGE, reason)
            await db.commit()
        except Exception:
            if apply:
                await db.rollback()
            raise
    return report
