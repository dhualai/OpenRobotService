from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.learning import LearningArticle, LearningAudit, LearningQuestion
from app.models.task import Task, TaskStatus
from app.modules.admin.api.learning import ConfirmArticle, QuestionAction, SaveArticle, SaveQuestion
from app.modules.admin.services import learning_service as service
from app.modules.admin.services.learning_content import ArticleContent, QuestionContent
from app.modules.tasks.api.learning import ReviewDecision, ReviewEdit
from app.services import learning_reviews as reviews
from backend.tests.test_knowledge import actor, db
from backend.tests.test_learning import administrator, confirmed_article, content, learning_db, question


async def add_question(db, article, stem="新增题目", status="draft"):
    row = LearningQuestion(article_id=article["id"], article_version=article["active_version"],
        payload={**question(), "stem": stem}, review_status=status, enabled=False,
        revision=1, created_at=reviews.utcnow(), updated_at=reviews.utcnow())
    db.add(row)
    await db.commit()
    return row


async def pending_article(db):
    article = await confirmed_article(db)
    first = await add_question(db, article, "第一题")
    second = await add_question(db, article, "第二题")
    submitted = await service.question_action(db, administrator(), first.id,
        QuestionAction(revision=first.revision, action="submit", reviewer_id="alice"))
    return article, first, second, submitted


@pytest.mark.asyncio
async def test_delete_article_cancels_pending_review_and_retires_its_questions(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    await service.delete_article(learning_db, administrator(), article["id"], article["revision"])
    task = await learning_db.get(Task, int(submitted["review_task_id"]))
    assert task.status == TaskStatus.CANCELED
    for row in (first, second):
        await learning_db.refresh(row)
        assert row.review_status == "deleted" and not row.enabled


@pytest.mark.asyncio
async def test_submitting_one_question_submits_entire_article_in_one_task(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    await learning_db.refresh(second)
    assert second.review_status == "pending_review"
    detail = await reviews.detail(learning_db, actor("alice"), int(submitted["review_task_id"]))
    assert {item["id"] for item in detail["questions"]} == {first.id, second.id}
    assert article["title"] in detail["title"]
    assert learning_db.session.scalar(select(func.count()).select_from(Task)) == 1
    task = await learning_db.get(Task, int(detail["id"]))
    assert "correct_answer" not in str(task.metadata_info)


@pytest.mark.asyncio
async def test_append_reuses_assignee_and_invalidates_old_group_revision(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    task_id = int(submitted["review_task_id"])
    before = await reviews.detail(learning_db, actor("alice"), task_id)
    third = await add_question(learning_db, article, "第三题")
    appended = await service.question_action(learning_db, administrator(), third.id,
        QuestionAction(revision=third.revision, action="submit", reviewer_id="bob"))
    assert appended["review_task_id"] == str(task_id)
    task = await learning_db.get(Task, task_id)
    assert task.assigned_to == "alice"
    assert len((await reviews.detail(learning_db, actor("alice"), task_id))["questions"]) == 3
    reviews.notify_review.assert_awaited_once()
    with pytest.raises(HTTPException) as conflict:
        await reviews.decide(learning_db, actor("alice"), task_id,
            ReviewDecision(revision=before["revision"], action="approve", verified=True))
    assert conflict.value.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_decision_updates_all_questions_without_auto_enable(learning_db, action):
    article, first, second, submitted = await pending_article(learning_db)
    task_id = int(submitted["review_task_id"])
    before = await reviews.detail(learning_db, actor("alice"), task_id)
    result = await reviews.decide(learning_db, actor("alice"), task_id,
        ReviewDecision(revision=before["revision"], action=action, verified=True, reason="统一核验"))
    assert result["status"] == "closed"
    for row in (first, second):
        await learning_db.refresh(row)
        assert row.review_status == ("approved" if action == "approve" else "rejected")
        assert not row.enabled
    assert len(result["questions"]) == 2


@pytest.mark.asyncio
async def test_review_collection_can_add_delete_and_preserve_history(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    task_id = int(submitted["review_task_id"])
    before = await reviews.detail(learning_db, actor("alice"), task_id)
    saved = await reviews.edit(learning_db, actor("alice"), task_id, ReviewEdit(
        revision=before["revision"], article_revision=before["article_revision"], questions=[
            {"id": first.id, "revision": first.revision, "content": {**question(), "stem": "更新第一题"}},
            {"content": {**question(), "stem": "手动添加第三题"}},
        ]))
    assert saved["can_review"]
    assert {item["payload"]["stem"] for item in saved["questions"]} == {"更新第一题", "手动添加第三题"}
    await learning_db.refresh(second)
    assert second.review_status == "deleted" and not second.enabled
    assert len((await service.detail(learning_db, administrator(), article["id"]))["questions"]) == 2
    audits = learning_db.session.scalars(select(LearningAudit).where(LearningAudit.question_id == second.id)).all()
    assert any(row.action == "question.delete" for row in audits)
    assert any(row.action == "question.submit" for row in audits)


@pytest.mark.asyncio
async def test_article_review_can_add_optional_evidence_point_and_keep_all_members(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    task_id = int(submitted["review_task_id"])
    before = await reviews.detail(learning_db, actor("alice"), task_id)
    saved = await reviews.edit(learning_db, actor("alice"), task_id, ReviewEdit(
        revision=before["revision"], article_revision=before["article_revision"],
        article={**before["article"], "key_points": [*before["article"]["key_points"], {"id": "KP2", "text": "先检查供电。"}]}))
    assert len(saved["article"]["key_points"]) == 2
    assert saved["can_review"] and len(saved["questions"]) == 2
    for row in (first, second):
        await learning_db.refresh(row)
        assert row.article_version == 2 and row.review_status == "pending_review"


@pytest.mark.asyncio
async def test_admin_create_update_delete_syncs_active_review(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    task_id = int(submitted["review_task_id"])
    created = await service.create_question(learning_db, administrator(), article["id"],
        SimpleNamespace(revision=article["revision"], content=QuestionContent(**{**question(), "stem": "后台手动题"})))
    assert created["review_status"] == "pending_review"
    await service.save_question(learning_db, administrator(), first.id,
        SaveQuestion(revision=first.revision, content={**question(), "stem": "后台修改题目"}))
    await service.delete_question(learning_db, administrator(), created["id"], created["revision"])
    detail = await reviews.detail(learning_db, actor("alice"), task_id)
    assert detail["can_review"] and len(detail["questions"]) == 2
    assert any(item["payload"]["stem"] == "后台修改题目" for item in detail["questions"])


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["title", "category", "summary", "applicability", "key_points"])
async def test_review_article_edit_still_requires_complete_content(learning_db, missing):
    article, first, second, submitted = await pending_article(learning_db)
    task_id = int(submitted["review_task_id"])
    before = await reviews.detail(learning_db, actor("alice"), task_id)
    proposed = {**before["article"], missing: [{"id": "KP1", "text": "  "}] if missing == "key_points" else "  "}
    with pytest.raises(HTTPException) as rejected:
        await reviews.edit(learning_db, actor("alice"), task_id, ReviewEdit(
            revision=before["revision"], article_revision=before["article_revision"], article=proposed))
    assert rejected.value.status_code == 422
    unchanged = await reviews.detail(learning_db, actor("alice"), task_id)
    assert unchanged["article"] == before["article"] and unchanged["revision"] == before["revision"]
    assert unchanged["can_review"] and len(unchanged["questions"]) == 2


@pytest.mark.asyncio
async def test_article_only_five_required_fields_optional_evidence_and_blank_extra_point(learning_db):
    article = await confirmed_article(learning_db)
    draft = await service.fork(learning_db, administrator(), article["id"], article["revision"])
    edited = content().model_dump()
    edited["key_points"] = [{"id": "KP1", "text": "检查供电后再检查充电触点。"}, {"id": "KP2", "text": ""}]
    saved = await service.save(learning_db, administrator(), article["id"],
        SaveArticle(revision=draft["revision"], content=ArticleContent(**edited)))
    assert len(saved["draft"]["key_points"]) == 1
    partial = await service.save(learning_db, administrator(), article["id"],
        SaveArticle(revision=saved["revision"], content=ArticleContent(**{**edited, "summary": "  "})))
    with pytest.raises(HTTPException) as missing:
        await service.confirm(learning_db, administrator(), article["id"],
            ConfirmArticle(revision=partial["revision"], verified=True))
    assert missing.value.status_code == 422


async def legacy_task(db, article, assignee=None, stem="存量题目"):
    row = await add_question(db, article, stem, "pending_review")
    task = Task(title=f"题目审核：{stem}", description="存量单题审核", source=reviews.SOURCE, external_id=f"{row.id}:1",
        created_by="reviewer", assigned_to=assignee, status=TaskStatus.IN_PROGRESS if assignee else TaskStatus.NEW,
        metadata_info={"kind": "learning_question_review", "question_id": row.id, "article_id": article["id"],
            "question_revision": row.revision, "article_version": article["active_version"]},
        created_at=reviews.utcnow(), updated_at=reviews.utcnow())
    db.add(task)
    await db.flush()
    db.add(LearningAudit(article_id=article["id"], question_id=row.id, operator_id="reviewer", action="question.submit",
        snapshot={"payload": row.payload, "review_task_id": str(task.id)}, created_at=reviews.utcnow()))
    await db.commit()
    return row, task


@pytest.mark.asyncio
@pytest.mark.parametrize("assigned", [False, True])
async def test_legacy_migration_preview_apply_and_idempotency(learning_db, assigned):
    from app.services.learning_review_migration import migrate_reviews

    article = await confirmed_article(learning_db)
    first, first_task = await legacy_task(learning_db, article, "alice" if assigned else None, "存量一")
    second, second_task = await legacy_task(learning_db, article, None, "存量二")
    preview = await migrate_reviews(learning_db, administrator())
    assert preview["articles"][0]["action"] == "reject"
    assert "primary_task_id" not in preview["articles"][0]
    assert first_task.status in reviews.ACTIVE_STATES and second_task.status in reviews.ACTIVE_STATES
    await migrate_reviews(learning_db, administrator(), apply=True)
    for row in (first, second):
        await learning_db.refresh(row)
        assert row.review_status == "rejected" and not row.enabled
    for task, row in ((first_task, first), (second_task, second)):
        await learning_db.refresh(task)
        assert task.status == TaskStatus.CLOSED and task.metadata_info["outcome"] == "rejected"
        assert task.metadata_info["migration_processed"]
        assert "存量待处理题目统一驳回" in task.metadata_info["reason"]
        assert "merged_into" not in task.metadata_info and "merged_task_ids" not in task.metadata_info
        assert task.metadata_info.get("schema_version") != 2
        detail = await reviews.detail(learning_db, administrator(), task.id)
        assert not detail["can_review"] and detail["questions"][0]["id"] == row.id
    assert first_task.assigned_to == ("alice" if assigned else None)
    assert learning_db.session.scalar(select(func.count()).select_from(Task)) == 2
    assert learning_db.session.scalar(select(func.count()).select_from(LearningAudit).where(
        LearningAudit.action == "article.review_snapshot")) == 0
    count = learning_db.session.scalar(select(func.count()).select_from(LearningAudit))
    assert (await migrate_reviews(learning_db, administrator(), apply=True))["articles"] == []
    assert learning_db.session.scalar(select(func.count()).select_from(LearningAudit)) == count


@pytest.mark.asyncio
async def test_admin_whole_review_requires_group_revision(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    with pytest.raises(HTTPException) as missing:
        await service.question_action(learning_db, administrator(), first.id,
            QuestionAction(revision=first.revision, action="approve", verified=True))
    assert missing.value.status_code == 409
    await service.question_action(learning_db, administrator(), first.id, QuestionAction(
        revision=first.revision, review_revision=submitted["review_revision"], action="approve", verified=True))
    await learning_db.refresh(second)
    assert second.review_status == "approved" and not second.enabled


@pytest.mark.asyncio
async def test_delete_all_review_questions_cancels_instead_of_approves(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    before = await reviews.detail(learning_db, actor("alice"), int(submitted["review_task_id"]))
    result = await reviews.edit(learning_db, actor("alice"), int(before["id"]), ReviewEdit(
        revision=before["revision"], article_revision=before["article_revision"], questions=[]))
    assert result["questions"] == [] and result["status"] == "canceled" and not result["can_review"]


@pytest.mark.asyncio
async def test_point_deletion_rejects_dangling_question_references_without_writes(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    before = await reviews.detail(learning_db, actor("alice"), int(submitted["review_task_id"]))
    with pytest.raises(HTTPException) as invalid:
        await reviews.edit(learning_db, actor("alice"), int(before["id"]), ReviewEdit(
            revision=before["revision"], article_revision=before["article_revision"],
            article={**before["article"], "key_points": [{"id": "KP2", "text": "替换知识点"}]}))
    assert invalid.value.status_code == 422 and "第1题" in invalid.value.detail
    assert (await learning_db.get(LearningArticle, article["id"])).active_version == 1


@pytest.mark.asyncio
async def test_admin_sync_with_autoflush_disabled_matches_production(learning_db):
    learning_db.session.autoflush = False
    article, first, second, submitted = await pending_article(learning_db)
    await service.save_question(learning_db, administrator(), first.id,
        SaveQuestion(revision=first.revision, content={**question(), "stem": "不依赖自动flush"}))
    result = await reviews.detail(learning_db, actor("alice"), int(submitted["review_task_id"]))
    assert result["can_review"] and result["questions"][0]["payload"]["stem"] == "不依赖自动flush"


@pytest.mark.asyncio
async def test_migration_preserves_completed_and_other_articles_and_new_workflow(learning_db):
    from app.services.learning_review_migration import migrate_reviews

    article = await confirmed_article(learning_db)
    completed, completed_task = await legacy_task(learning_db, article, "alice", "已完成题")
    completed.review_status = "approved"
    completed_task.status = TaskStatus.CLOSED
    await learning_db.commit()
    pending, pending_task = await legacy_task(learning_db, article, None)
    new_article, first, second, submitted = await pending_article(learning_db)
    result = await migrate_reviews(learning_db, administrator(), apply=True)
    assert result["articles"][0]["action"] == "reject"
    await learning_db.refresh(completed)
    assert completed.review_status == "approved"
    assert (await reviews.detail(learning_db, actor("alice"), int(submitted["review_task_id"])))["can_review"]


@pytest.mark.asyncio
@pytest.mark.parametrize("assigned", [False, True])
async def test_migration_rolls_back_entire_article_on_log_failure(learning_db, monkeypatch, assigned):
    from app.services.learning_review_migration import migrate_reviews

    article = await confirmed_article(learning_db)
    first, first_task = await legacy_task(learning_db, article, "alice" if assigned else None)
    second, second_task = await legacy_task(learning_db, article)
    identifiers = [first.id, second.id]
    task_ids = [first_task.id, second_task.id]
    def fail_log(*args):
        raise RuntimeError("迁移日志写入失败")
    monkeypatch.setattr(reviews, "log_operation", fail_log)
    with pytest.raises(RuntimeError):
        await migrate_reviews(learning_db, administrator(), apply=True)
    for identifier in identifiers:
        assert (await learning_db.get(LearningQuestion, identifier)).review_status == "pending_review"
    for identifier in task_ids:
        assert (await learning_db.get(Task, identifier)).status in reviews.ACTIVE_STATES


@pytest.mark.asyncio
@pytest.mark.parametrize("assigned", [False, True])
async def test_legacy_article_rejects_all_pending_questions_even_without_task(learning_db, assigned):
    from app.services.learning_review_migration import migrate_reviews

    article = await confirmed_article(learning_db)
    original, task = await legacy_task(learning_db, article, "alice" if assigned else None)
    orphan = await add_question(learning_db, article, "无活动工单的旧待审题目", "pending_review")
    preview = await migrate_reviews(learning_db, administrator())
    assert orphan.id in preview["articles"][0]["question_ids"]
    await learning_db.refresh(orphan)
    assert orphan.review_status == "pending_review"
    await migrate_reviews(learning_db, administrator(), apply=True)
    await learning_db.refresh(orphan)
    await learning_db.refresh(original)
    assert orphan.review_status == original.review_status == "rejected"


@pytest.mark.asyncio
async def test_legacy_rejection_includes_stale_versions_but_preserves_drafts(learning_db):
    from app.services.learning_review_migration import migrate_reviews

    article = await confirmed_article(learning_db)
    pending, task = await legacy_task(learning_db, article)
    stale = await add_question(learning_db, article, "旧版本待审", "pending_review")
    stale.article_version = 0
    draft = await add_question(learning_db, article, "不参与清理的草稿")
    await migrate_reviews(learning_db, administrator(), apply=True)
    await learning_db.refresh(stale)
    await learning_db.refresh(draft)
    assert stale.review_status == "rejected" and stale.revision == 2
    assert draft.review_status == "draft" and draft.revision == 1


@pytest.mark.asyncio
async def test_resubmitting_after_legacy_rejection_creates_new_article_task(learning_db):
    from app.services.learning_review_migration import migrate_reviews

    article = await confirmed_article(learning_db)
    first, first_task = await legacy_task(learning_db, article)
    second, second_task = await legacy_task(learning_db, article)
    await migrate_reviews(learning_db, administrator(), apply=True)
    await learning_db.refresh(first)
    submitted = await service.question_action(learning_db, administrator(), first.id,
        QuestionAction(revision=first.revision, action="submit", reviewer_id="alice"))
    assert submitted["review_task_id"] not in {str(first_task.id), str(second_task.id)}
    detail = await reviews.detail(learning_db, actor("alice"), int(submitted["review_task_id"]))
    assert detail["can_review"] and {item["id"] for item in detail["questions"]} == {first.id, second.id}
    assert (await learning_db.get(Task, first_task.id)).status == TaskStatus.CLOSED
    assert (await learning_db.get(Task, second_task.id)).status == TaskStatus.CLOSED


@pytest.mark.asyncio
async def test_detail_selects_snapshot_by_revision_when_timestamps_tie(learning_db):
    article, first, second, submitted = await pending_article(learning_db)
    task_id = int(submitted["review_task_id"])
    before = await reviews.detail(learning_db, actor("alice"), task_id)
    original = learning_db.session.scalar(select(LearningAudit).where(
        LearningAudit.action == "article.review_snapshot"))
    original.id = "z" * 32
    await learning_db.commit()
    await reviews.edit(learning_db, actor("alice"), task_id, ReviewEdit(
        revision=before["revision"], article_revision=before["article_revision"], questions=[
            {"id": item["id"], "revision": item["revision"], "content": {
                **item["payload"], "stem": "同秒内的最新题目" if item["id"] == first.id else item["payload"]["stem"]}}
            for item in before["questions"]]))
    records = learning_db.session.scalars(select(LearningAudit).where(
        LearningAudit.action == "article.review_snapshot")).all()
    for record in records:
        record.created_at = datetime(2026, 12, 2, 1)
        if record.id != original.id:
            record.id = "a" * 32
    await learning_db.commit()
    result = await reviews.detail(learning_db, actor("alice"), task_id)
    assert result["questions"][0]["payload"]["stem"] == "同秒内的最新题目"
