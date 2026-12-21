import logging
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, or_, select, update

from app.models.identity import UserDB
from app.models.learning import LearningArticle, LearningArticleVersion, LearningAudit, LearningQuestion
from app.models.organization import Department
from app.models.task import OperationType, Task, TaskOperationLog, TaskPriority, TaskStatus, TaskType
from app.models.wxpay import RewardRecord
from app.modules.admin.services.knowledge_service import actor_id, actor_identities
from app.modules.admin.services.learning_content import ArticleContent, reading_article, sanitize, validate_article, validate_question


SOURCE = "learning_review"
ACTIVE_STATES = (TaskStatus.NEW, TaskStatus.IN_PROGRESS, TaskStatus.PENDING)
logger = logging.getLogger(__name__)


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def operator_username(actor):
    return str(actor.get("username") or actor.get("id") or "")


async def reviewers(db):
    rows = (await db.execute(select(UserDB, Department).outerjoin(
        Department, UserDB.department_id == Department.id
    ).where(UserDB.status == "active").order_by(UserDB.name, UserDB.username, UserDB.id))).all()
    return {"items": [{"id": user.id, "username": user.username, "name": user.name or user.username,
        "department_id": department.id if department else user.department_id,
        "department": department.name if department else user.department or ""} for user, department in rows]}


async def validate_reviewer(db, reviewer_id):
    if not reviewer_id:
        return None
    user = await db.get(UserDB, reviewer_id)
    if not user or user.status != "active":
        raise HTTPException(422, "审核人不存在或已停用，请重新选择")
    return user.id


def log_operation(db, task, actor, operation, description):
    db.add(TaskOperationLog(task_id=task.id, operation_type=operation,
        operator=str(actor.get("username") or actor.get("id")), operator_name=actor.get("name"),
        to_status=task.status.value, description=description, created_at=utcnow()))


def member_revisions(task):
    metadata = task.metadata_info or {}
    if "question_revisions" in metadata:
        return metadata["question_revisions"]
    return {metadata["question_id"]: metadata.get("question_revision")} if metadata.get("question_id") else {}


def review_revision(task):
    metadata = task.metadata_info or {}
    return metadata.get("review_revision", metadata.get("question_revision", 1))


def set_members(task, article, questions, revision):
    task.metadata_info = {**(task.metadata_info or {}), "kind": "learning_article_review", "schema_version": 2,
        "article_id": article.id, "article_version": article.active_version, "review_revision": revision,
        "question_ids": [row.id for row in questions], "question_revisions": {row.id: row.revision for row in questions},
        "question_id": questions[0].id if questions else None, "question_revision": revision}
    task.title = f"题目审核：{article.title}"[:255]
    task.description = f"请核对文章《{article.title}》及其全部 {len(questions)} 道待审题目，在系统任务 → 工单任务中整篇审核。"
    task.updated_at = utcnow()


def question_snapshot(row):
    return {"id": row.id, "revision": row.revision, "payload": deepcopy(row.payload),
        "article_version": row.article_version, "review_status": row.review_status, "enabled": row.enabled}


def audit(db, actor, article_id, action, value, question_id=None):
    db.add(LearningAudit(article_id=article_id, question_id=question_id,
        operator_id=operator_username(actor), action=action,
        snapshot=deepcopy(value), created_at=utcnow()))


def snapshot(db, actor, task, article, questions):
    db.add(LearningAudit(article_id=article.id, operator_id=operator_username(actor),
        action="article.review_snapshot", snapshot={"review_task_id": str(task.id),
            "review_revision": review_revision(task), "article_version": article.active_version,
            "questions": [question_snapshot(row) for row in questions]}, created_at=utcnow()))


async def active_review(db, article_id):
    tasks = (await db.execute(select(Task).where(Task.source == SOURCE, Task.status.in_(ACTIVE_STATES),
        Task.metadata_info["article_id"].as_string() == article_id).order_by(Task.created_at, Task.id)
        .with_for_update().execution_options(populate_existing=True))).scalars().all()
    if any((task.metadata_info or {}).get("schema_version") != 2 for task in tasks):
        raise HTTPException(409, "该文章仍有旧版待处理审核工单，请先统一驳回旧工单，再按文章重新提交审核")
    if len(tasks) > 1:
        raise HTTPException(409, "该文章存在重复活动审核工单，请先处理后重试")
    return tasks[0] if tasks else None


async def create_review(db, actor, article, question, revision, reviewer_id):
    now = utcnow()
    task = Task(title=f"题目审核：{article.title}"[:255], description="请按文章审核全部待审题目。", source=SOURCE,
        external_id=f"article:{uuid4().hex}", task_type=TaskType.OTHER,
        status=TaskStatus.IN_PROGRESS if reviewer_id else TaskStatus.NEW, priority=TaskPriority.MEDIUM,
        created_by=await actor_id(db, actor), assigned_to=reviewer_id,
        tags=["学习审核", "题目审核"], deadline_at=now + timedelta(days=7),
        metadata_info={"schema_version": 2}, created_at=now, updated_at=now)
    db.add(task)
    await db.flush()
    log_operation(db, task, actor, OperationType.CREATE, "提交整篇题目审核，指定审核人" if reviewer_id else "提交整篇题目审核，等待自动派单")
    return task


async def notify_review(task):
    from app.modules.tasks.services.ticket_service import _publish_new_ticket_to_assigner

    if not task.assigned_to:
        await _publish_new_ticket_to_assigner(task.id)
        return
    try:
        from app.utils.notification_utils import NotificationUtils

        await NotificationUtils.send_ticket_create_notification(ticket_id=task.id, title=task.title,
            project_name="工单任务", operator=task.created_by, deadline_at=task.deadline_at,
            user_names=[task.assigned_to])
    except Exception:
        logger.exception("题目审核通知发送失败 task_id=%s", task.id)


async def submit_article(db, actor, article, body, question=None):
    from app.modules.admin.services import learning_service

    if question is not None and body.revision != question.revision:
        raise HTTPException(409, "题目已被修改，请刷新后重试")
    if question is None and body.revision != article.revision:
        raise HTTPException(409, "文章已被修改，请刷新后重试")
    if not article.enabled or not article.active_version:
        raise HTTPException(422, "请先确认并启用文章")
    if question is not None and (question.article_version != article.active_version or
            question.review_status not in ("draft", "rejected", "pending_review")):
        raise HTTPException(409, "仅当前版本的草稿或已驳回题目可以提交审核")
    task = await active_review(db, article.id)
    reviewer_id = await validate_reviewer(db, body.reviewer_id) if task is None else task.assigned_to
    version = await learning_service.current_version(db, article, lock=True)
    rows = (await db.execute(select(LearningQuestion).where(LearningQuestion.article_id == article.id,
        LearningQuestion.article_version == article.active_version,
        LearningQuestion.review_status.in_(("draft", "rejected", "pending_review")))
        .order_by(LearningQuestion.created_at, LearningQuestion.id).with_for_update()
        .execution_options(populate_existing=True))).scalars().all()
    if not rows:
        raise HTTPException(422, "当前文章没有可提交审核的题目")
    if task and (task.metadata_info or {}).get("article_version") != article.active_version:
        raise HTTPException(409, "文章版本已变化，请先处理旧审核工单")
    terms = await learning_service.known_terms(db, version.snapshot["sources"])
    payloads = [validate_question(sanitize(row.payload, terms), version.snapshot["content"]) for row in rows]
    existing = member_revisions(task) if task else {}
    if task and any(row.id in existing and row.revision != existing[row.id] for row in rows):
        raise HTTPException(409, "待审内容已变化，请刷新后重试")
    created = task is None
    if created:
        first = question or rows[0]
        task = await create_review(db, actor, article, first, first.revision + 1, reviewer_id)
        task.metadata_info = {**task.metadata_info, "reward_amount": body.reward_amount}
    changed = created or any(row.id not in existing for row in rows)
    for row, payload in zip(rows, payloads):
        if row.id in existing:
            continue
        row.payload = payload
        row.review_status = "pending_review"
        row.enabled = False
        row.revision += 1
        row.updated_at = utcnow()
        audit(db, actor, article.id, "question.submit", {"payload": payload,
            "article_version": article.active_version, "review_task_id": str(task.id), "reviewer_id": reviewer_id}, row.id)
    if changed:
        revision = rows[0].revision if created else review_revision(task) + 1
        set_members(task, article, rows, revision)
        snapshot(db, actor, task, article, rows)
        if not created:
            log_operation(db, task, actor, OperationType.UPDATE, "追加本篇待审题目，保留当前审核人")
    await db.commit()
    if created:
        try:
            await notify_review(task)
        except Exception:
            logger.exception("审核工单已创建，派单或通知暂不可用 task_id=%s", task.id)
    if question is not None:
        await db.refresh(question)
        return {**learning_service.question_data(question), "review_task_id": str(task.id), "review_revision": review_revision(task)}
    return {"review_task_id": str(task.id), "review_revision": review_revision(task), "question_count": len(rows)}


async def finish_reviews(db, actor, *, question_id=None, article_id=None, outcome="canceled", reason="", exclude_task_id=None):
    if question_id:
        row = await db.get(LearningQuestion, question_id)
        article_id = row.article_id if row else None
    if not article_id:
        raise ValueError("必须指定题目或文章")
    tasks = (await db.execute(select(Task).where(Task.source == SOURCE, Task.status.in_(ACTIVE_STATES),
        Task.metadata_info["article_id"].as_string() == article_id).with_for_update()
        .execution_options(populate_existing=True))).scalars().all()
    for task in tasks:
        if task.id == exclude_task_id or (question_id and question_id not in member_revisions(task)):
            continue
        task.status = TaskStatus.CLOSED if outcome in ("approved", "rejected") else TaskStatus.CANCELED
        task.updated_at = utcnow()
        if task.status == TaskStatus.CLOSED:
            task.closed_at = task.updated_at
        else:
            task.canceled_at = task.updated_at
        task.metadata_info = {**task.metadata_info, "outcome": outcome, "reason": reason}
        log_operation(db, task, actor, OperationType.STATUS_CHANGE,
            {"approved": "题目审核通过", "rejected": "题目审核驳回"}.get(outcome, "题目或文章已变更，本次审核失效"))


def summary(task, identities):
    return {"id": str(task.id), "title": task.title, "status": task.status.value,
        "assigned_to": task.assigned_to, "created_at": task.created_at.isoformat(),
        "outcome": (task.metadata_info or {}).get("outcome"), "reason": (task.metadata_info or {}).get("reason", ""),
        "merged_into": (task.metadata_info or {}).get("merged_into"),
        "reward_amount": (task.metadata_info or {}).get("reward_amount", 0),
        "can_review": task.assigned_to in identities and task.status in ACTIVE_STATES}


async def listing(db, actor, page=1):
    identities = await actor_identities(db, actor)
    query = select(Task).where(Task.source == SOURCE, Task.assigned_to.in_(identities))
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    tasks = (await db.execute(query.order_by(Task.created_at.desc(), Task.id.desc())
        .offset((page - 1) * 20).limit(20))).scalars().all()
    return {"items": [summary(task, identities) for task in tasks], "total": total}


async def visible_task(db, actor, task_id):
    identities = await actor_identities(db, actor)
    task = (await db.execute(select(Task).where(Task.id == task_id, Task.source == SOURCE,
        or_(Task.assigned_to.in_(identities), Task.created_by.in_(identities))))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, "未找到与你相关的题目审核工单")
    return task, identities


async def task_questions(db, task, *, lock=False):
    identifiers = list(member_revisions(task))
    query = select(LearningQuestion).where(LearningQuestion.id.in_(identifiers))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    rows = (await db.execute(query)).scalars().all()
    mapping = {row.id: row for row in rows}
    return [mapping[identifier] for identifier in identifiers if identifier in mapping]


def current_content(task, article, rows):
    metadata = task.metadata_info or {}
    expected = member_revisions(task)
    return bool(metadata.get("schema_version") == 2 and article and article.enabled and expected and
        metadata.get("article_version") == article.active_version and len(rows) == len(expected) and all(
            row.article_id == article.id and row.article_version == article.active_version and
            row.revision == expected[row.id] and row.review_status == "pending_review" for row in rows))


async def detail(db, actor, task_id):
    task, identities = await visible_task(db, actor, task_id)
    metadata = task.metadata_info or {}
    article = await db.get(LearningArticle, metadata.get("article_id"))
    version = (await db.execute(select(LearningArticleVersion).where(
        LearningArticleVersion.article_id == metadata.get("article_id"),
        LearningArticleVersion.version == metadata.get("article_version")))).scalar_one_or_none()
    rows = await task_questions(db, task)
    current = current_content(task, article, rows)
    snapshot_query = select(LearningAudit).where(LearningAudit.article_id == metadata.get("article_id"),
        LearningAudit.action == "article.review_snapshot", LearningAudit.snapshot["review_task_id"].as_string() == str(task.id))
    if metadata.get("schema_version") == 2:
        snapshot_query = snapshot_query.where(LearningAudit.snapshot["review_revision"].as_integer() == review_revision(task))
    record = (await db.execute(snapshot_query
        .order_by(LearningAudit.created_at.desc(), LearningAudit.id.desc()).limit(1))).scalar_one_or_none()
    if record:
        questions = record.snapshot["questions"]
    else:
        submitted = (await db.execute(select(LearningAudit).where(LearningAudit.question_id == metadata.get("question_id"),
            LearningAudit.action.in_(("question.submit", "question.review_edit")),
            LearningAudit.snapshot["review_task_id"].as_string() == str(task.id))
            .order_by(LearningAudit.created_at.desc()).limit(1))).scalar_one_or_none()
        questions = [{"id": metadata.get("question_id"), "revision": metadata.get("question_revision"),
            "payload": submitted.snapshot["payload"]}] if submitted else []
    reward = (await db.execute(select(RewardRecord).where(RewardRecord.source_type == SOURCE,
        RewardRecord.source_id == str(task.id), RewardRecord.role == "assignee"))).scalar_one_or_none()
    return {**summary(task, identities), "article_id": metadata.get("article_id"), "can_review": task.assigned_to in identities and task.status in ACTIVE_STATES and current,
        "reward": {"id": reward.id, "user_id": reward.user_id, "amount": reward.amount, "status": reward.status} if reward else None,
        "stale": task.status in ACTIVE_STATES and not current, "revision": review_revision(task),
        "article_revision": article.revision if article else None, "questions": questions,
        "question": questions[0]["payload"] if questions else None,
        "article": {**reading_article(version.snapshot["content"]), "key_points": [
            {"id": point["id"], "text": point["text"]} for point in version.snapshot["content"]["key_points"]
        ]} if version else None}


async def locked_review(db, actor, task_id, revision, *, administrative=False):
    if administrative:
        from app.modules.admin.services.learning_service import manager

        manager(actor)
        task = await db.get(Task, task_id)
        if not task or task.source != SOURCE:
            raise HTTPException(404, "审核工单不存在")
        identities = set()
    else:
        task, identities = await visible_task(db, actor, task_id)
    article = (await db.execute(select(LearningArticle).where(LearningArticle.id == (task.metadata_info or {}).get("article_id"))
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    task = (await db.execute(select(Task).where(Task.id == task_id).with_for_update()
        .execution_options(populate_existing=True))).scalar_one()
    if not administrative and task.assigned_to not in identities:
        raise HTTPException(403, "只有当前工单的审核人可以审核")
    rows = await task_questions(db, task, lock=True)
    if task.status not in ACTIVE_STATES or revision != review_revision(task) or not current_content(task, article, rows):
        raise HTTPException(409, "审核工单已完成或内容已变更，请刷新后重试")
    return task, article, rows


async def decide(db, actor, task_id, body, *, administrative=False):
    from app.modules.admin.services import learning_service

    task, article, rows = await locked_review(db, actor, task_id, body.revision, administrative=administrative)
    if body.action == "approve" and not body.verified:
        raise HTTPException(422, "请确认全部题目的答案、依据、开卷可答性及脱敏结果")
    if body.action == "reject" and not body.reason.strip():
        raise HTTPException(422, "驳回必须填写原因")
    version = await learning_service.current_version(db, article, lock=True)
    reason = sanitize(body.reason, await learning_service.known_terms(db, article.sources))
    for row in rows:
        if body.action == "approve":
            validate_question(row.payload, version.snapshot["content"])
    for row in rows:
        previous = row.revision
        row.review_status = "approved" if body.action == "approve" else "rejected"
        row.enabled = False
        row.revision += 1
        row.updated_at = utcnow()
        audit(db, actor, article.id, f"question.{body.action}", {"payload": row.payload,
            "article_version": row.article_version, "reviewed_revision": previous, "reason": reason,
            "review_task_id": str(task.id)}, row.id)
    task.status = TaskStatus.CLOSED
    task.closed_at = task.updated_at = utcnow()
    task.metadata_info = {**task.metadata_info, "outcome": "approved" if body.action == "approve" else "rejected", "reason": reason}
    log_operation(db, task, actor, OperationType.STATUS_CHANGE, "整篇题目审核通过" if body.action == "approve" else "整篇题目审核驳回")
    try:
        if body.action == "approve":
            await grant_review_reward(db, task)
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    if administrative:
        return task
    return await detail(db, actor, task_id)


async def grant_review_reward(db, task):
    from app.modules.wxpay.newcomer_bonus import resolve_openid
    from app.modules.wxpay.schemas import GrantRewardIn
    from app.modules.wxpay.service import RewardService

    amount = (task.metadata_info or {}).get("reward_amount", 0)
    if not amount:
        return
    if not isinstance(amount, int) or isinstance(amount, bool) or not 0 < amount <= 2147483647:
        raise HTTPException(422, "审核奖金金额无效，请联系管理员")
    if not task.assigned_to:
        raise HTTPException(422, "有奖金的审核工单必须先指定有效接单人")
    user_id = await validate_reviewer(db, task.assigned_to)
    openid = resolve_openid(await db.get(UserDB, user_id))
    policy = await RewardService.resolve_config(db, "audit_policy")
    count, records = await RewardService.grant_batch(db, [GrantRewardIn(user_id=user_id, openid=openid, amount=amount,
        scene_name="题目审核奖励", reward_desc=task.title[:128], source_type=SOURCE, source_id=str(task.id))],
        role="assignee", audit_policy=policy, auto_commit=False)
    if count != 1:
        raise HTTPException(409, "该审核工单已有奖励记录，请勿重复发奖")
    for reward in records:
        reward.openid = openid


async def reassign(db, actor, task_id, body):
    task, article, rows = await locked_review(db, actor, task_id, body.revision)
    reviewer_id = await validate_reviewer(db, body.reviewer_id)
    if reviewer_id == task.assigned_to:
        raise HTTPException(422, "请选择其他接单人")
    previous = task.assigned_to
    task.assigned_to = reviewer_id
    task.status = TaskStatus.IN_PROGRESS
    set_members(task, article, rows, review_revision(task) + 1)
    snapshot(db, actor, task, article, rows)
    log_operation(db, task, actor, OperationType.REASSIGN, f"题目审核工单从 {previous} 转派给 {reviewer_id}，保留原审核奖金")
    await db.commit()
    from app.modules.tasks.services.ticket_service import _cancel_reminders_safely

    _cancel_reminders_safely(task.id)
    try:
        await notify_review(task)
    except Exception:
        logger.exception("题目审核转派通知失败 task_id=%s", task.id)
    return summary(task, await actor_identities(db, actor))


async def refresh_review(db, actor, article, task, *, include=None):
    rows = await task_questions(db, task, lock=True)
    rows = [row for row in rows if row.review_status != "deleted"]
    if include is not None and include.id not in {row.id for row in rows}:
        rows.append(include)
    set_members(task, article, rows, review_revision(task) + 1)
    if not rows:
        task.status = TaskStatus.CANCELED
        task.canceled_at = utcnow()
        task.metadata_info = {**task.metadata_info, "outcome": "canceled", "reason": "全部待审题目已删除，无待审题目"}
    snapshot(db, actor, task, article, rows)
    log_operation(db, task, actor, OperationType.UPDATE, "更新本篇待审题目集合")


async def edit(db, actor, task_id, body):
    from app.modules.admin.services import learning_service

    task, article, rows = await locked_review(db, actor, task_id, body.revision)
    if body.article_revision != article.revision:
        raise HTTPException(409, "文章已被修改，请刷新工单后重试；当前输入尚未覆盖")
    version = await learning_service.current_version(db, article, lock=True)
    terms = await learning_service.known_terms(db, version.snapshot["sources"])
    content = deepcopy(version.snapshot["content"])
    if body.article is not None:
        proposed = body.article.model_dump()
        if proposed.get("media") is None:
            proposed.pop("media", None)
        points = {point["id"]: point for point in content["key_points"]}
        proposed["key_points"] = [{**points.get(point["id"], {}), **point} for point in proposed["key_points"]]
        try:
            content = ArticleContent.model_validate(sanitize({**content, **proposed}, terms)).model_dump()
        except ValidationError:
            raise HTTPException(422, "文章内容不完整，请检查标题、分类和核心知识点") from None
        validate_article(content, version.snapshot["sources"])
        from app.modules.admin.services.learning_media import validate_media

        await validate_media(article.id, content.get("media", []))
    article_changed = content != version.snapshot["content"]
    if article_changed and article.draft is not None:
        raise HTTPException(409, "后台已有文章修改草稿，请先由维护人处理草稿后再编辑文章")
    mapping = {row.id: row for row in rows}
    if body.question is not None and len(rows) != 1:
        raise HTTPException(422, "当前工单包含多道题目，请按题目集合编辑")
    entries = body.questions
    if entries is None:
        proposals = [(row, body.question.model_dump() if body.question is not None else row.payload) for row in rows]
    else:
        identifiers = [entry.id for entry in entries if entry.id is not None]
        if len(set(identifiers)) != len(identifiers) or any(identifier not in mapping for identifier in identifiers):
            raise HTTPException(422, "题目重复或不属于本次审核工单")
        if any(entry.id and entry.revision != mapping[entry.id].revision for entry in entries):
            raise HTTPException(409, "题目已被修改，请刷新后重试")
        proposals = [(mapping.get(entry.id), entry.content.model_dump()) for entry in entries]
    validated = []
    for index, (row, payload) in enumerate(proposals):
        try:
            validated.append((row, validate_question(sanitize(payload, terms), content)))
        except HTTPException as cause:
            raise HTTPException(422, f"第{index + 1}题：{cause.detail}；请检查知识点关联和文章依据") from None
    retained = {row.id for row, payload in validated if row is not None}
    deleted = [row for row in rows if row.id not in retained]
    if not article_changed and not deleted and len(validated) == len(rows) and all(
            row is not None and row.payload == payload for row, payload in validated):
        return await detail(db, actor, task_id)
    next_version = article.active_version + int(article_changed)
    now = utcnow()
    if article_changed:
        article.active_version = next_version
        article.revision += 1
        article.title = content["title"]
        article.category = content["category"]
        article.updated_at = now
        db.add(LearningArticleVersion(article_id=article.id, version=next_version,
            snapshot={"content": content, "sources": deepcopy(version.snapshot["sources"])},
            confirmed_by=operator_username(actor), created_at=now))
        await db.execute(update(LearningQuestion).where(LearningQuestion.article_id == article.id,
            LearningQuestion.id.not_in(list(mapping)), LearningQuestion.review_status != "deleted").values(
                review_status="draft", enabled=False, revision=LearningQuestion.revision + 1, updated_at=now)
            .execution_options(synchronize_session=False))
        await finish_reviews(db, actor, article_id=article.id, exclude_task_id=task.id)
        audit(db, actor, article.id, "article.review_edit", {"version": next_version, "review_task_id": str(task.id)})
    for row in deleted:
        row.review_status = "deleted"
        row.enabled = False
        row.revision += 1
        row.updated_at = now
        audit(db, actor, article.id, "question.delete", {"payload": row.payload, "review_task_id": str(task.id)}, row.id)
    saved = []
    for row, payload in validated:
        if row is None:
            row = LearningQuestion(article_id=article.id, article_version=next_version, payload=payload,
                review_status="pending_review", enabled=False, revision=1, created_at=now, updated_at=now)
            db.add(row)
            await db.flush()
        elif article_changed or row.payload != payload:
            row.payload = payload
            row.article_version = next_version
            row.revision += 1
            row.updated_at = now
        audit(db, actor, article.id, "question.review_edit", {"payload": payload,
            "article_version": next_version, "review_task_id": str(task.id), "revision": row.revision}, row.id)
        saved.append(row)
    set_members(task, article, saved, body.revision + 1)
    if not saved:
        task.status = TaskStatus.CANCELED
        task.canceled_at = now
        task.metadata_info = {**task.metadata_info, "outcome": "canceled", "reason": "全部待审题目已删除，无待审题目"}
    snapshot(db, actor, task, article, saved)
    log_operation(db, task, actor, OperationType.UPDATE, "审核人编辑文章和题目集合" if article_changed else "审核人编辑题目集合")
    await db.commit()
    return await detail(db, actor, task_id)
