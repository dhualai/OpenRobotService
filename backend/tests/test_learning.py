import importlib.util
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import String, event, func, inspect, select, text

from app.core.auth_routes import get_current_active_user_from_token
from app.core.database import get_async_db
from app.models.base import Base
from app.models.identity import Permission
from app.models.learning import LearningAnswer, LearningArticle, LearningArticleVersion, LearningAudit, LearningGeneration, LearningQuestion
from app.models.task import Task, TaskStatus, TaskType
from app.modules.admin.api.learning import (
    ConfirmArticle, CreateArticle, Generate, QuestionAction, SaveArticle, SaveQuestion, router,
)
from app.modules.admin.api.auth import get_current_active_user_from_token as admin_actor
from app.modules.admin.services import learning_service as service
from app.modules.admin.services.learning_content import ArticleContent, QuestionContent, redact
from app.modules.tasks.api.learning import router as learner_router
from app.modules.tasks.services import learning_learner_service as learner_service
from app.services.permission_service import PERM_LEARNING
from backend.tests.test_knowledge import actor, db, seed


def administrator():
    return {**actor("reviewer"), "permissions": [PERM_LEARNING]}


@pytest.fixture
def learning_db(db, monkeypatch):
    from app.services import learning_reviews

    monkeypatch.setattr(learning_reviews, "notify_review", AsyncMock())

    def task_id_for_sqlite(mapper, connection, target):
        if target.id is None:
            target.id = (connection.execute(select(func.max(Task.id))).scalar() or 0) + 1

    event.listen(Task, "before_insert", task_id_for_sqlite)
    for name in (
        "learning_articles", "learning_article_versions", "learning_questions", "learning_generations", "learning_audits",
        "learning_answers", "learning_wrongbook",
    ):
        Base.metadata.tables[name].create(db.session.get_bind(), checkfirst=True)
    try:
        yield db
    finally:
        event.remove(Task, "before_insert", task_id_for_sqlite)


def content():
    return ArticleContent(title="充电故障排查的基本顺序", category="设备维护", summary="检查供电后再检查充电触点。",
        applicability="仅适用于已断电且具备维护资质的人员。",
        key_points=[{"id": "KP1", "text": "检查供电后再检查充电触点。", "source_markers": ["S1"],
            "source_excerpt": "检查供电后再检查充电触点。"}], cautions="不得带电操作。")


def question():
    return {"question_type": "single_choice", "stem": "依据文章，首先检查什么？",
        "options": [{"key": "A", "text": "供电"}, {"key": "B", "text": "充电触点"}], "correct_answer": ["A"],
        "explanation": "文章要求先检查供电。", "point_ids": ["KP1"], "source_excerpt": "检查供电后再检查充电触点。", "difficulty": "medium"}


async def new_article(db):
    return await service.create(db, administrator(), CreateArticle(title="充电故障排查", sources={
        "materials": [{"name": "维护规范", "text": "检查供电后再检查充电触点。不得带电操作。", "provenance": "维护规范v1"}]}))


async def confirmed_article(db):
    article = await new_article(db)
    article = await service.save(db, administrator(), article["id"], SaveArticle(revision=article["revision"], content=content()))
    return await service.confirm(db, administrator(), article["id"], ConfirmArticle(revision=article["revision"], verified=True))


async def generated_question(db, monkeypatch, article):
    client = SimpleNamespace(complete=AsyncMock(return_value=json.dumps({"questions": [question()]})))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    await service.generate(db, administrator(), article["id"], Generate(request_id="question-request-1", revision=article["revision"], kind="questions"))
    return (await service.detail(db, administrator(), article["id"]))["questions"][0]


async def published_question(db, monkeypatch):
    article = await confirmed_article(db)
    item = await generated_question(db, monkeypatch, article)
    for action in ("submit", "approve", "enable"):
        item = await service.question_action(db, administrator(), item["id"], QuestionAction(
            revision=item["revision"], action=action, verified=True,
        ))
    return article["id"], item["id"]


@pytest.mark.asyncio
async def test_delete_article_hides_published_content_without_losing_history(learning_db, monkeypatch):
    article_id, question_id = await published_question(learning_db, monkeypatch)
    learner = actor("alice")
    await learner_service.submit_answer(learning_db, learner, article_id, question_id, ["B"])
    assert (await learner_service.list_wrongbook(learning_db, learner))["summary"]["total"] == 1
    other = await new_article(learning_db)
    app = FastAPI()
    app.include_router(router, prefix="/api/admin")
    app.dependency_overrides[get_current_active_user_from_token] = administrator
    app.dependency_overrides[admin_actor] = administrator
    app.dependency_overrides[get_async_db] = lambda: learning_db
    articles = "/api/admin/learning/articles"
    with TestClient(app) as client:
        summary = next(row for row in client.get(articles).json()["items"] if row["id"] == article_id)
        path = f"{articles}/{article_id}"
        assert summary["revision"] == client.get(path).json()["revision"]
        stale = client.request("DELETE", path, json={"revision": summary["revision"] - 1})
        assert stale.status_code == 409
        assert client.get(path).json()["questions"][0]["enabled"]
        response = client.request("DELETE", path, json={"revision": summary["revision"]})
        assert response.json() == {"id": article_id, "deleted": True}
        assert client.get(path).status_code == 404
        assert client.get(path + "/preview").status_code == 404
        assert [row["id"] for row in client.get(articles).json()["items"]] == [other["id"]]
        assert client.get("/api/admin/learning/questions").json()["total"] == 0
    assert (await learner_service.list_articles(learning_db, learner))["total"] == 0
    wrongbook = await learner_service.list_wrongbook(learning_db, learner)
    assert wrongbook["items"] == [] and wrongbook["summary"]["total"] == 0
    with pytest.raises(HTTPException) as missing:
        await learner_service.get_article(learning_db, learner, article_id)
    assert missing.value.status_code == 404
    assert learning_db.session.scalar(select(LearningAnswer).where(LearningAnswer.question_id == question_id))
    assert learning_db.session.scalar(select(LearningArticleVersion).where(LearningArticleVersion.article_id == article_id))
    assert learning_db.session.scalar(select(LearningAudit).where(
        LearningAudit.article_id == article_id, LearningAudit.action == "article.delete"))


@pytest.mark.asyncio
async def test_delete_draft_article_requires_management_permission(learning_db):
    draft = await new_article(learning_db)
    with pytest.raises(HTTPException) as forbidden:
        await service.delete_article(learning_db, actor("alice"), draft["id"], draft["revision"])
    assert forbidden.value.status_code == 403
    await service.delete_article(learning_db, administrator(), draft["id"], draft["revision"])
    assert (await service.listing(learning_db, administrator(), state="draft"))["total"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_answers", [False, True])
async def test_learner_submits_and_reopens_only_own_latest_progress(learning_db, monkeypatch, legacy_answers):
    if legacy_answers:
        learning_db.session.execute(text(
            "CREATE UNIQUE INDEX uq_learning_answer_once "
            "ON learning_answers (user_id, question_id, article_version)"
        ))
    article_id, question_id = await published_question(learning_db, monkeypatch)
    learner = actor("alice")
    app = FastAPI()
    app.include_router(learner_router, prefix="/tasks")
    app.dependency_overrides[get_current_active_user_from_token] = lambda: learner
    app.dependency_overrides[get_async_db] = lambda: learning_db
    article_path = f"/tasks/learning/articles/{article_id}"

    with TestClient(app) as client:
        assert client.get("/tasks/learning/question-count").json() == {"count": 1}
        before = client.get(article_path).json()
        assert before["answers"] == []
        assert "correct_answer" not in before["questions"][0]
        invalid = client.post(f"{article_path}/answer", json={"question_id": question_id, "answers": ["Z"]})
        assert invalid.status_code == 422
        assert client.get(article_path).json()["answers"] == []
        assert client.get("/tasks/learning/question-count").json() == {"count": 1}
        for option, correct in (("B", False), ("A", True)):
            result = client.post(f"{article_path}/answer", json={"question_id": question_id, "answers": [option]})
            assert result.status_code == 200, result.text
            assert result.json()["is_correct"] is correct
            assert result.json()["correct_answer"] == ["A"]
            assert client.get("/tasks/learning/question-count").json() == {"count": 0}
        reopened = client.get(article_path).json()
        assert reopened["questions"][0]["has_answer"] is True
        [answer] = reopened["answers"]
        assert (answer["question_id"], answer["answers"], answer["is_correct"]) == (question_id, ["A"], True)
        [course] = client.get("/tasks/learning/articles").json()["items"]
        assert (course["total_count"], course["answered_count"], course["correct_count"], course["completed"]) == (1, 1, 1, True)
        progress = client.get("/tasks/learning/progress").json()
        assert progress == {"total_articles": 1, "completed_articles": 1, "total_questions": 1,
                            "answered_questions": 1, "correct_questions": 1}
        [mistake] = client.get("/tasks/learning/wrongbook").json()["items"]
        assert (mistake["question_id"], mistake["status"], mistake["wrong_count"]) == (question_id, "mastered", 1)

        app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("bob")
        assert client.get(article_path).json()["answers"] == []
        assert client.get("/tasks/learning/progress").json()["answered_questions"] == 0
        assert client.get("/tasks/learning/question-count").json() == {"count": 1}

    with pytest.raises(HTTPException) as rejected:
        await service.preview_answer(learning_db, learner, article_id, question_id, ["A"])
    assert rejected.value.status_code == 403


@pytest.mark.asyncio
async def test_learning_leaderboard_orders_full_completion_and_keeps_retry_time(learning_db, monkeypatch):
    article_id, question_id = await published_question(learning_db, monkeypatch)
    learning_db.session.add_all([
        LearningQuestion(id="second", article_id=article_id, article_version=1, payload=question(),
            review_status="approved", enabled=True, revision=1, created_at=datetime(2026, 12, 1), updated_at=datetime(2026, 12, 1)),
        LearningQuestion(id="disabled", article_id=article_id, article_version=1, payload=question(),
            review_status="approved", enabled=False, revision=1, created_at=datetime(2026, 12, 1), updated_at=datetime(2026, 12, 1)),
    ])
    learning_db.session.commit()
    app = FastAPI()
    app.include_router(learner_router, prefix="/tasks")
    app.dependency_overrides[get_async_db] = lambda: learning_db
    path = "/tasks/learning/leaderboard"
    with TestClient(app) as client:
        assert client.get(path).status_code in (401, 403)
        active_user = "alice"
        app.dependency_overrides[get_current_active_user_from_token] = lambda: actor(active_user)

        def submit(user, target, minute, choice="A"):
            nonlocal active_user
            active_user = user
            monkeypatch.setattr(service, "utcnow", lambda: datetime(2026, 12, 29, 6, minute))
            response = client.post(f"/tasks/learning/articles/{article_id}/answer", json={"question_id": target, "answers": [choice]})
            assert response.status_code == 200, response.text

        assert client.get(path).json()["items"] == []
        submit("bob", question_id, 1)
        submit("alice", question_id, 2)
        submit("voter", question_id, 3)
        learning_db.session.add_all([
            LearningAnswer(user_id="voter", article_id=article_id, article_version=1, question_id=question_id,
                answers=["A"], is_correct=True, created_at=datetime(2026, 12, 29, 6, 4)),
            LearningAnswer(user_id="voter", article_id=article_id, article_version=0, question_id="second",
                answers=["A"], is_correct=True, created_at=datetime(2026, 12, 29, 6, 4)),
            LearningAnswer(user_id="alice", article_id=article_id, article_version=1, question_id="second",
                answers=["B"], is_correct=False, created_at=datetime(2026, 12, 29, 6, 5)),
        ])
        learning_db.session.commit()
        submit("bob", "second", 10, "B")
        expected = [
            {"rank": 1, "name": "提单甲", "completed_at": "2026-12-29T06:05:00Z"},
            {"rank": 2, "name": "接单乙", "completed_at": "2026-12-29T06:10:00Z"},
        ]
        assert client.get(path).json() == {"items": expected, "has_next": False}
        submit("alice", "second", 15)
        submit("alice", question_id, 16)
        assert client.get(path).json() == {"items": expected, "has_next": False}
        assert client.get(f"{path}?page=2").json() == {"items": [], "has_next": False}

        learning_db.session.execute(LearningArticle.__table__.update().values(enabled=False))
        learning_db.session.commit()
        assert client.get(path).json() == {"items": [], "has_next": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer_scope, expected", [
    ("current", 1), ("other_user", 2), ("old_version", 2), ("other_article", 2),
])
async def test_learner_badge_deduplicates_only_own_current_answers(learning_db, monkeypatch, answer_scope, expected):
    article_id, question_id = await published_question(learning_db, monkeypatch)
    created_at = learner_service.utcnow()
    learning_db.add(LearningQuestion(
        article_id=article_id, article_version=1, payload=question(), review_status="approved", enabled=True,
        created_at=created_at, updated_at=created_at,
    ))
    for is_correct in (False, True):
        learning_db.add(LearningAnswer(
            user_id="bob" if answer_scope == "other_user" else "alice",
            article_id="other-article" if answer_scope == "other_article" else article_id,
            article_version=0 if answer_scope == "old_version" else 1,
            question_id=question_id, answers=["A"] if is_correct else ["B"],
            is_correct=is_correct, created_at=created_at,
        ))
    await learning_db.commit()

    assert await learner_service.question_count(learning_db, actor("alice")) == {"count": expected}


@pytest.mark.asyncio
async def test_learner_orders_questions_and_courses_easy_to_hard(learning_db, monkeypatch):
    article_id, question_id = await published_question(learning_db, monkeypatch)
    second = await confirmed_article(learning_db)
    now = learner_service.utcnow()
    for item in [
        LearningQuestion(
            article_id=article_id, article_version=1,
            payload={**question(), "stem": "简单题1", "difficulty": "easy"},
            review_status="approved", enabled=True, created_at=now, updated_at=now,
        ),
        LearningQuestion(
            article_id=article_id, article_version=1,
            payload={**question(), "stem": "简单题2", "difficulty": "easy"},
            review_status="approved", enabled=True, created_at=now, updated_at=now,
        ),
        LearningQuestion(
            article_id=second["id"], article_version=1,
            payload={**question(), "stem": "困难题", "difficulty": "hard"},
            review_status="approved", enabled=True, created_at=now, updated_at=now,
        ),
    ]:
        learning_db.add(item)
    await learning_db.commit()
    learner = actor("alice")

    detail = await learner_service.get_article(learning_db, learner, article_id)
    assert [item["stem"] for item in detail["questions"]][:2] == ["简单题1", "简单题2"]
    assert detail["questions"][-1]["id"] == question_id

    listed = await learner_service.list_articles(learning_db, learner)
    assert [item["id"] for item in listed["items"]][:2] == [article_id, second["id"]]


@pytest.mark.asyncio
async def test_learner_progress_ignores_disabled_questions_with_saved_answers(learning_db, monkeypatch):
    article_id, question_id = await published_question(learning_db, monkeypatch)
    learner = actor("alice")
    await learner_service.submit_answer(learning_db, learner, article_id, question_id, ["A"])
    learning_db.session.get(LearningQuestion, question_id).enabled = False
    learning_db.session.commit()

    details = await learner_service.get_article(learning_db, learner, article_id)
    assert details["questions"] == details["answers"] == []
    [course] = (await learner_service.list_articles(learning_db, learner))["items"]
    assert (course["total_count"], course["answered_count"], course["correct_count"], course["completed"]) == (0, 0, 0, False)
    assert (await learner_service.get_progress(learning_db, learner))["answered_questions"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", ["article", "unconfirmed", "unapproved", "question", "stale", "other_article"])
async def test_learner_cannot_submit_unavailable_questions(learning_db, monkeypatch, unavailable):
    article_id, question_id = await published_question(learning_db, monkeypatch)
    article = learning_db.session.get(LearningArticle, article_id)
    item = learning_db.session.get(LearningQuestion, question_id)
    if unavailable == "article":
        article.enabled = False
    elif unavailable == "unconfirmed":
        article.active_version = 0
    elif unavailable == "unapproved":
        item.review_status = "pending"
    elif unavailable == "question":
        item.enabled = False
    elif unavailable == "stale":
        item.article_version = 0
    else:
        item.article_id = (await confirmed_article(learning_db))["id"]
    learning_db.session.commit()

    with pytest.raises(HTTPException) as rejected:
        await learner_service.submit_answer(learning_db, actor("alice"), article_id, question_id, ["A"])
    assert rejected.value.status_code == 404
    assert learning_db.session.scalar(select(LearningAnswer)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [TaskStatus.CLOSED, TaskStatus.ARCHIVING, TaskStatus.ARCHIVED])
async def test_all_closed_and_later_states_are_allowed(learning_db, status):
    task, _ = seed(learning_db)
    task.status = status
    learning_db.session.commit()
    result = await service.create(learning_db, administrator(), CreateArticle(title="提炼知识", sources={"task_ids": [1]}))
    assert result["sources"][0]["type"] == "work_order"
    assert "秘密项目" not in json.dumps(result["sources"], ensure_ascii=False)


@pytest.mark.asyncio
async def test_source_ids_remain_exact_strings_for_browser_roundtrip(learning_db):
    task_id = 9007199254740993
    task, _ = seed(learning_db, task_id=task_id)
    task.description = f"工单 {task_id}：检查供电"
    learning_db.session.commit()
    article = await service.create(learning_db, administrator(), CreateArticle(title="充电故障", sources={
        "task_ids": [str(task_id)]}))
    assert article["sources"][0]["id"] == str(task_id)
    assert str(task_id) not in article["sources"][0]["content"]
    listed = await service.source_listing(learning_db, administrator(), str(task_id))
    assert listed["items"][0]["id"] == str(task_id)


@pytest.mark.asyncio
async def test_rejects_unclosed_tasks_and_anonymous_review_bypass(learning_db):
    task, report = seed(learning_db)
    task.status = TaskStatus.RESOLVED
    learning_db.session.commit()
    with pytest.raises(HTTPException) as error:
        await service.source_task(learning_db, administrator(), 1)
    assert error.value.status_code == 422
    task.status, report.submit_status = TaskStatus.ARCHIVING, "submitted"
    learning_db.session.commit()
    with pytest.raises(HTTPException) as error:
        await service.source_task(learning_db, administrator(), 1)
    assert error.value.status_code == 403
    assert (await service.source_listing(learning_db, administrator()))["items"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [TaskStatus.CLOSED, TaskStatus.ARCHIVING, TaskStatus.ARCHIVED])
@pytest.mark.parametrize("approval_type", ["new_company", "new_department", "new_project", "future_approval"])
async def test_source_listing_excludes_approval_tasks(learning_db, status, approval_type):
    task, _ = seed(learning_db, 1)
    task.title, task.task_type, task.status = "技术审核流程故障", TaskType.OTHER, status
    approval, _ = seed(learning_db, 2)
    approval.title, approval.task_type, approval.status = "新项目录入审核", TaskType.OTHER, status
    approval.metadata_info = {"approval_type": approval_type}
    learning_db.session.commit()
    for keyword in ("", "审核"):
        result = await service.source_listing(learning_db, administrator(), keyword)
        assert result["total"] == 1
        assert [item["id"] for item in result["items"]] == ["1"]
    for keyword in ("2", "录入审核"):
        assert await service.source_listing(learning_db, administrator(), keyword) == {"total": 0, "items": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [None, {}, {"approval_type": None}, {"approval_type": ""}, {"technical_review": True}])
async def test_source_listing_keeps_non_approval_other_tasks(learning_db, metadata):
    task, _ = seed(learning_db)
    task.task_type, task.metadata_info = TaskType.OTHER, metadata
    learning_db.session.commit()
    result = await service.source_listing(learning_db, administrator())
    assert result["total"] == 1
    assert result["items"][0]["id"] == "1"
    article = await service.create(learning_db, administrator(), CreateArticle(title="提炼知识", sources={"task_ids": [1]}))
    assert article["sources"][0]["id"] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["create", "save"])
async def test_direct_source_selection_rejects_approval_tasks(learning_db, operation):
    task, _ = seed(learning_db)
    task.metadata_info = {"approval_type": "new_project"}
    learning_db.session.commit()
    article = await new_article(learning_db) if operation == "save" else None
    with pytest.raises(HTTPException) as error:
        if operation == "create":
            await service.create(learning_db, administrator(), CreateArticle(title="提炼知识", sources={"task_ids": [1]}))
        else:
            await service.save(learning_db, administrator(), article["id"], SaveArticle(
                revision=article["revision"], content=content(), sources={"task_ids": [1]}))
    assert error.value.status_code == 422
    assert "审核类工单" in error.value.detail
    if article:
        assert (await service.detail(learning_db, administrator(), article["id"]))["sources"] == article["sources"]


@pytest.mark.asyncio
async def test_similar_sources_exclude_approval_tasks_before_limiting(learning_db, monkeypatch):
    approval_types = {2: "new_company", 3: "new_department", 4: "new_project"}
    for task_id in range(1, 7):
        task, _ = seed(learning_db, task_id)
        if task_id in approval_types:
            task.metadata_info = {"approval_type": approval_types[task_id]}
    learning_db.session.commit()
    fetch = AsyncMock(return_value=([{"task_id": task_id, "score": 0.9} for task_id in (2, 5, 3, 4, 6)], "ok"))
    monkeypatch.setattr(service.similar_tickets, "fetch_similar_ticket_hits", fetch)
    result = await service.similar_source_tasks(learning_db, administrator(), 1, limit=2)
    assert [item["id"] for item in result["items"]] == ["5", "6"]


@pytest.mark.asyncio
async def test_similar_sources_reject_approval_anchor_without_retrieval(learning_db, monkeypatch):
    task, _ = seed(learning_db)
    task.metadata_info = {"approval_type": "new_company"}
    learning_db.session.commit()
    fetch = AsyncMock(return_value=([], "ok"))
    monkeypatch.setattr(service.similar_tickets, "fetch_similar_ticket_hits", fetch)
    with pytest.raises(HTTPException) as error:
        await service.similar_source_tasks(learning_db, administrator(), 1)
    assert error.value.status_code == 422
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_generation_rechecks_approval_marker_on_saved_sources(learning_db, monkeypatch):
    task, _ = seed(learning_db)
    article = await service.create(learning_db, administrator(), CreateArticle(title="提炼知识", sources={"task_ids": [1]}))
    task.metadata_info = {"approval_type": "new_project"}
    learning_db.session.commit()
    client = SimpleNamespace(complete=AsyncMock())
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    with pytest.raises(HTTPException) as error:
        await service.generate(learning_db, administrator(), article["id"], Generate(
            request_id="approval-source-check", revision=article["revision"], kind="article"))
    assert error.value.status_code == 422
    client.complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_source_previews_are_brief_and_redacted(learning_db):
    task, _ = seed(learning_db)
    task.title = "秘密项目充电桩故障"
    task.description = "秘密项目 提单甲 alice-account 13800138000 secret@example.com token=private-value\n" + "检查充电桩供电。" * 100
    learning_db.session.commit()
    result = await service.source_listing(learning_db, administrator())
    preview = result["items"][0]
    assert preview["id"] == "1"
    assert "充电桩" in preview["summary"]
    assert len(preview["summary"]) <= 241
    assert "\n" not in preview["summary"]
    assert preview["summary"].endswith("…")
    for sensitive in ("秘密项目", "提单甲", "alice-account", "13800138000", "secret@example.com", "private-value"):
        assert sensitive not in json.dumps(preview, ensure_ascii=False)
    assert set(preview) == {"id", "title", "status", "summary"}


@pytest.mark.asyncio
async def test_similar_sources_reuse_vector_order_and_filter_ineligible_tasks(learning_db, monkeypatch):
    for task_id in range(1, 9):
        task, report = seed(learning_db, task_id)
        task.title = "充电桩无法启动"
        task.description = "充电桩断电导致供电中断。秘密项目 secret@example.com"
        if task_id == 2:
            task.title, task.description = "补能模块接触不良", "供电端子松动，重新连接后恢复。"
        elif task_id == 3:
            task.title = "充电桩接触不良"
            task.description = "充电桩供电时触点接触不良"
        elif task_id == 4:
            task.title = "交换机端口丢包"
            task.description = "交换机网络通信中断"
        elif task_id == 5:
            task.status = TaskStatus.RESOLVED
        elif task_id == 6:
            report.submit_status = "submitted"
        elif task_id == 7:
            task.status = TaskStatus.CLOSED
            task.title, task.description = "充电桩供电中断", "充电桩断电"
            learning_db.session.delete(report)
    learning_db.session.commit()
    hits = [
        {"task_id": 5, "score": 0.99}, {"task_id": 6, "score": 0.99}, {"task_id": 999, "score": 0.99},
        {"task_id": 3, "score": 0.55, "summary": "秘密项目 secret@example.com", "reviewer": "private-reviewer"},
        {"task_id": "2", "score": 0.94}, {"task_id": 3, "score": 0.99},
        {"task_id": 1, "score": 0.99}, {"task_id": 8, "score": 0.54},
    ]
    fetch = AsyncMock(return_value=(hits, "ok"))
    monkeypatch.setattr(service.similar_tickets, "fetch_similar_ticket_hits", fetch)
    result = await service.similar_source_tasks(learning_db, administrator(), 1)
    ids = [item["id"] for item in result["items"]]
    assert ids == ["3", "2"]
    fetch.assert_awaited_once_with(1, 30)
    assert result["source"]["id"] == "1"
    assert result["matching_method"] == "vector"
    assert result["retrieval_status"] == "ok"
    assert all(item["summary"] for item in result["items"])
    assert "秘密项目" not in json.dumps(result, ensure_ascii=False)
    assert "secret@example.com" not in json.dumps(result, ensure_ascii=False)
    assert "private-reviewer" not in json.dumps(result, ensure_ascii=False)
    assert all(set(item) == {"id", "title", "status", "summary"} for item in result["items"])
    assert (await service.similar_source_tasks(learning_db, administrator(), 1, limit=1))["items"][0]["id"] == "3"


@pytest.mark.asyncio
async def test_similar_sources_enforce_anchor_access_and_handle_empty_text(learning_db, monkeypatch):
    fetch = AsyncMock(return_value=([], "ok"))
    monkeypatch.setattr(service.similar_tickets, "fetch_similar_ticket_hits", fetch)
    task, report = seed(learning_db)
    with pytest.raises(HTTPException) as error:
        await service.similar_source_tasks(learning_db, actor("voter"), 1)
    assert error.value.status_code == 403
    task.status = TaskStatus.IN_PROGRESS
    learning_db.session.commit()
    with pytest.raises(HTTPException) as error:
        await service.similar_source_tasks(learning_db, administrator(), 1)
    assert error.value.status_code == 422
    task.status, report.submit_status = TaskStatus.ARCHIVING, "submitted"
    learning_db.session.commit()
    with pytest.raises(HTTPException) as error:
        await service.similar_source_tasks(learning_db, administrator(), 1)
    assert error.value.status_code == 403
    fetch.assert_not_awaited()
    task.status, report.submit_status = TaskStatus.ARCHIVED, "approved"
    task.title, task.description = "", ""
    learning_db.session.commit()
    result = await service.similar_source_tasks(learning_db, administrator(), 1)
    assert result["items"] == []
    assert result["source"]["summary"] == ""
    fetch.assert_awaited_once_with(1, 30)


@pytest.mark.asyncio
@pytest.mark.parametrize("retrieval_status", ["ok", "unavailable"])
async def test_similar_sources_do_not_fall_back_to_text_search(learning_db, monkeypatch, retrieval_status):
    seed(learning_db, 1)
    seed(learning_db, 2)
    fetch = AsyncMock(return_value=([], retrieval_status))
    monkeypatch.setattr(service.similar_tickets, "fetch_similar_ticket_hits", fetch)
    result = await service.similar_source_tasks(learning_db, administrator(), 1)
    assert result["items"] == []
    assert result["retrieval_status"] == retrieval_status
    assert result["matching_method"] == "vector"
    assert (await service.source_listing(learning_db, administrator()))["total"] == 2


@pytest.mark.asyncio
async def test_multiple_tasks_and_manual_only_sources_are_supported(learning_db):
    seed(learning_db, 1)
    seed(learning_db, 2)
    article = await service.create(learning_db, administrator(), CreateArticle(title="共同知识", sources={"task_ids": [1, 2, 1]}))
    assert len(article["sources"]) == 2
    manual = await new_article(learning_db)
    assert manual["sources"][0]["type"] == "manual"
    assert "id" not in manual["sources"][0]


@pytest.mark.asyncio
async def test_redacts_before_model_and_preserves_candidate_until_adopted(learning_db, monkeypatch):
    task, _ = seed(learning_db)
    task.description = "秘密项目 提单甲 alice-account 13800138000 secret@example.com http://192.168.1.1 token=private-value"
    learning_db.session.commit()
    article = await service.create(learning_db, administrator(), CreateArticle(title="秘密项目知识", sources={"task_ids": [1]}))
    client = SimpleNamespace(complete=AsyncMock(return_value=content().model_dump_json()))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    body = Generate(request_id="article-request-1", revision=article["revision"], kind="article")
    job = await service.generate(learning_db, administrator(), article["id"], body)
    assert job["state"] == "succeeded"
    sent = client.complete.call_args.args[0]
    for sensitive in ("秘密项目", "提单甲", "alice-account", "13800138000", "secret@example.com", "192.168.1.1", "private-value"):
        assert sensitive not in sent
    assert "\"id\"" not in sent
    assert (await service.detail(learning_db, administrator(), article["id"]))["draft"]["summary"] == ""
    assert (await service.generate(learning_db, administrator(), article["id"], body))["id"] == job["id"]
    assert client.complete.await_count == 1
    adopted = await service.adopt(learning_db, administrator(), article["id"], job["id"], article["revision"])
    assert adopted["draft"]["summary"] == content().summary


@pytest.mark.asyncio
async def test_incomplete_draft_can_be_saved_before_article_generation(learning_db, monkeypatch):
    article = await new_article(learning_db)
    partial = ArticleContent(title="先保存的新主题")
    saved = await service.save(learning_db, administrator(), article["id"],
        SaveArticle(revision=article["revision"], content=partial))
    assert saved["draft"] == partial.model_dump()
    assert saved["active_version"] == 0 and not saved["enabled"]
    client = SimpleNamespace(complete=AsyncMock(return_value=content().model_dump_json()))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    job = await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="partial-draft-article", revision=saved["revision"], kind="article"))
    assert job["state"] == "succeeded"
    assert json.loads(client.complete.call_args.args[0])["topic"] == partial.title
    assert (await service.detail(learning_db, administrator(), article["id"]))["draft"] == partial.model_dump()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["title", "category", "summary", "applicability", "key_points"])
async def test_partial_draft_is_saved_but_cannot_be_confirmed(learning_db, missing):
    article = await new_article(learning_db)
    partial = content().model_dump()
    partial[missing] = [] if missing == "key_points" else "  "
    saved = await service.save(learning_db, administrator(), article["id"],
        SaveArticle(revision=article["revision"], content=ArticleContent(**partial)))
    assert saved["draft"][missing] == partial[missing]
    with pytest.raises(HTTPException) as rejected:
        await service.confirm(learning_db, administrator(), article["id"],
            ConfirmArticle(revision=saved["revision"], verified=True))
    assert rejected.value.status_code == 422 and "请补齐" in rejected.value.detail
    unchanged = await service.detail(learning_db, administrator(), article["id"])
    assert unchanged["draft"] == saved["draft"] and unchanged["revision"] == saved["revision"]
    assert unchanged["active_version"] == 0 and not unchanged["enabled"]


@pytest.mark.asyncio
@pytest.mark.parametrize("points", [
    [{"id": "KP1", "text": "重复知识点"}, {"id": "KP1", "text": "同一标识"}],
    [{"id": "KP1", "text": "来源无效", "source_markers": ["S999"]}],
    [{"id": "KP1", "text": "依据无效", "source_excerpt": "材料中不存在的结论"}],
])
async def test_partial_draft_still_validates_point_structure_and_evidence(learning_db, points):
    article = await new_article(learning_db)
    with pytest.raises(HTTPException) as rejected:
        await service.save(learning_db, administrator(), article["id"], SaveArticle(
            revision=article["revision"], content=ArticleContent(title="待完善主题", key_points=points)))
    assert rejected.value.status_code == 422
    unchanged = await service.detail(learning_db, administrator(), article["id"])
    assert unchanged["draft"] == article["draft"] and unchanged["revision"] == article["revision"]


@pytest.mark.asyncio
async def test_article_generation_sends_exact_output_schema(learning_db, monkeypatch):
    article = await new_article(learning_db)
    client = SimpleNamespace(complete=AsyncMock(return_value=content().model_dump_json()))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    job = await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="article-schema-request", revision=article["revision"], kind="article"))
    assert job["state"] == "succeeded"
    instruction = client.complete.call_args.kwargs["system_prompt"]
    schema = json.loads(instruction.split("\n输出JSON Schema：\n", 1)[1])
    assert schema == ArticleContent.model_json_schema()
    assert schema["properties"]["method"]["type"] == "string"
    assert schema["$defs"]["KnowledgePoint"]["properties"]["source_markers"]["type"] == "array"
    assert "不要返回null" in instruction


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_field, invalid_value, expected_path, expected_reason", [
    ("method", ["检查供电", "password=private-ai-value"], "method", "应为文本"),
    ("warnings", None, "warnings", "应为数组"),
    ("summary", "排查" * 2001, "summary", "超过长度上限"),
    ("key_points", [{"id": "KP0", "text": "检查供电", "source_markers": ["S1"],
        "source_excerpt": "检查供电"}], "key_points.0.id", "格式不符合要求"),
    ("key_points", [{"id": "KP1", "text": "检查供电", "source_markers": "S1",
        "source_excerpt": "检查供电"}], "key_points.0.source_markers", "应为数组"),
], ids=["text-array", "null-array", "too-long", "point-id", "source-marker-type"])
async def test_article_validation_reports_safe_field_details_and_preserves_draft(
        learning_db, monkeypatch, caplog, invalid_field, invalid_value, expected_path, expected_reason):
    article = await new_article(learning_db)
    payload = {**content().model_dump(), invalid_field: invalid_value}
    client = SimpleNamespace(complete=AsyncMock(return_value=json.dumps(payload, ensure_ascii=False)))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    job = await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="invalid-fields-request", revision=article["revision"], kind="article"))
    assert job["state"] == "failed"
    assert expected_path in job["error"]
    assert expected_reason in job["error"]
    assert len(job["error"]) <= 255
    assert "private-ai-value" not in json.dumps(job) + caplog.text
    assert "检查供电" not in caplog.text
    assert expected_path in caplog.text
    assert client.complete.await_count == 1
    assert (await service.detail(learning_db, administrator(), article["id"]))["draft"] == article["draft"]
    client.complete.return_value = content().model_dump_json()
    recovered = await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="valid-fields-request", revision=article["revision"], kind="article"))
    assert recovered["state"] == "succeeded"
    assert (await service.detail(learning_db, administrator(), article["id"]))["draft"] == article["draft"]


@pytest.mark.asyncio
@pytest.mark.parametrize("payload, expected_path, expected_reason", [
    ({"content": content().model_dump()}, "title", "缺少必填字段"),
    ([content().model_dump()], "整体结构", "应为JSON对象"),
], ids=["wrapped-object", "root-array"])
async def test_article_validation_explains_missing_fields_and_wrong_root(
        learning_db, monkeypatch, payload, expected_path, expected_reason):
    article = await new_article(learning_db)
    client = SimpleNamespace(complete=AsyncMock(return_value=json.dumps(payload, ensure_ascii=False)))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    job = await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="invalid-root-request", revision=article["revision"], kind="article"))
    assert job["state"] == "failed"
    assert expected_path in job["error"]
    assert expected_reason in job["error"]
    assert (await service.detail(learning_db, administrator(), article["id"]))["draft"] == article["draft"]


@pytest.mark.asyncio
async def test_generation_failure_preserves_draft_and_hides_upstream_error(learning_db, monkeypatch):
    article = await new_article(learning_db)
    client = SimpleNamespace(complete=AsyncMock(side_effect=RuntimeError("token=super-secret 192.168.1.1")))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    job = await service.generate(learning_db, administrator(), article["id"], Generate(request_id="failed-request-1", revision=article["revision"], kind="article"))
    assert job["state"] == "failed"
    assert "super-secret" not in json.dumps(job)
    assert (await service.detail(learning_db, administrator(), article["id"]))["draft"] == article["draft"]


@pytest.mark.asyncio
async def test_generation_rechecks_new_identity_terms_before_sending_saved_sources(learning_db, monkeypatch):
    article = await service.create(learning_db, administrator(), CreateArticle(title="充电故障", sources={
        "materials": [{"name": "维护规范", "provenance": "v1", "text": "新识别身份：检查供电后再检查充电触点。"}]}))
    assert "新识别身份" in article["sources"][0]["content"]
    monkeypatch.setattr(service, "known_terms", AsyncMock(return_value=["新识别身份", "S1"]))
    client = SimpleNamespace(complete=AsyncMock(return_value=content().model_dump_json()))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="redact-saved-source-1", revision=article["revision"], kind="article"))
    inputs = json.loads(client.complete.call_args.args[0])
    assert "新识别身份" not in json.dumps(inputs, ensure_ascii=False)
    assert inputs["materials"][0]["marker"] == "S1"


@pytest.mark.asyncio
async def test_immutable_versions_invalidate_old_questions(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    item = await generated_question(learning_db, monkeypatch, article)
    for action in ("submit", "approve", "enable"):
        item = await service.question_action(learning_db, administrator(), item["id"], QuestionAction(revision=item["revision"], action=action, verified=True))
    assert item["enabled"]
    forked = await service.fork(learning_db, administrator(), article["id"], article["revision"])
    changed = content().model_copy(update={"title": "充电排查新版"})
    saved = await service.save(learning_db, administrator(), article["id"], SaveArticle(revision=forked["revision"], content=changed))
    updated = await service.confirm(learning_db, administrator(), article["id"], ConfirmArticle(revision=saved["revision"], verified=True))
    assert updated["active_version"] == 2
    assert updated["questions"][0]["review_status"] == "draft"
    assert not updated["questions"][0]["enabled"]
    assert updated["versions"][1]["content"]["title"] == content().title
    assert updated["questions"][0]["article_version"] == 1
    with pytest.raises(HTTPException):
        await service.question_action(learning_db, administrator(), item["id"], QuestionAction(revision=updated["questions"][0]["revision"], action="submit"))


@pytest.mark.asyncio
async def test_review_editing_and_preview_use_correct_bound_content(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    item = await generated_question(learning_db, monkeypatch, article)
    with pytest.raises(HTTPException):
        await service.question_action(learning_db, administrator(), item["id"], QuestionAction(revision=1, action="enable"))
    item = await service.question_action(learning_db, administrator(), item["id"], QuestionAction(revision=item["revision"], action="submit"))
    with pytest.raises(HTTPException):
        await service.question_action(learning_db, administrator(), item["id"], QuestionAction(revision=item["revision"], action="reject"))
    item = await service.question_action(learning_db, administrator(), item["id"], QuestionAction(revision=item["revision"], action="approve", verified=True))
    preview = await service.preview(learning_db, administrator(), article["id"])
    rendered = json.dumps(preview, ensure_ascii=False)
    for private in ("correct_answer", "explanation", "source_markers", "source_excerpt", "sources", "confirmed_by"):
        assert private not in rendered
    answer = await service.preview_answer(learning_db, administrator(), article["id"], item["id"], ["A"])
    assert answer["is_correct"]
    assert answer["correct_answer"] == ["A"]
    edited = QuestionContent.model_validate({**question(), "stem": "根据文章，哪项需要先检查？"})
    changed = await service.save_question(learning_db, administrator(), item["id"], SaveQuestion(revision=item["revision"], content=edited))
    assert changed["review_status"] == "draft" and not changed["enabled"]
    record = learning_db.session.scalar(select(LearningAudit).where(LearningAudit.action == "question.approve"))
    assert record.snapshot["payload"]["stem"] == question()["stem"]


@pytest.mark.asyncio
async def test_confirmation_rejects_missing_basis_warnings_and_stale_revisions(learning_db):
    article = await new_article(learning_db)
    with pytest.raises(HTTPException):
        await service.confirm(learning_db, administrator(), article["id"], ConfirmArticle(revision=article["revision"], verified=True))
    saved = await service.save(learning_db, administrator(), article["id"], SaveArticle(revision=article["revision"], content=content()))
    with pytest.raises(HTTPException) as error:
        await service.save(learning_db, administrator(), article["id"], SaveArticle(revision=article["revision"], content=content()))
    assert error.value.status_code == 409
    await learning_db.rollback()
    bad = content().model_copy(update={"warnings": ["原因尚待核验"]})
    saved = await service.save(learning_db, administrator(), article["id"], SaveArticle(revision=saved["revision"], content=bad))
    with pytest.raises(HTTPException):
        await service.confirm(learning_db, administrator(), article["id"], ConfirmArticle(revision=saved["revision"], verified=True))


def test_question_schema_rejects_ambiguous_and_invalid_answers():
    for update in ({"correct_answer": ["Z"]}, {"correct_answer": ["A", "B"]},
                   {"question_type": "multiple_choice", "correct_answer": ["A"]},
                   {"options": [{"key": "A", "text": "相同"}, {"key": "B", "text": " 相同 "}]}):
        with pytest.raises(ValidationError):
            QuestionContent.model_validate({**question(), **update})
    assert "private-value" not in redact("password=private-value")


@pytest.mark.asyncio
async def test_partial_generation_keeps_valid_drafts_and_reports_rejected_items(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    client = SimpleNamespace(complete=AsyncMock(return_value=json.dumps({"questions": [question(),
        {**question(), "correct_answer": ["Z"]}], "reason": "只有一道题有明确依据"})))
    monkeypatch.setattr(service, "get_llm_client", lambda: client)
    job = await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="partial-questions-1", revision=article["revision"], kind="questions", count=2))
    assert job["state"] == "succeeded" and job["result"]["saved_count"] == 1
    assert "第2题" in job["result"]["errors"][0]
    items = (await service.detail(learning_db, administrator(), article["id"]))["questions"]
    assert len(items) == 1 and items[0]["review_status"] == "draft" and not items[0]["enabled"]


@pytest.mark.asyncio
async def test_available_filter_requires_review_enabled_article_and_current_version(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    item = await generated_question(learning_db, monkeypatch, article)
    assert (await service.question_listing(learning_db, administrator(), state="enabled"))["total"] == 0
    for action in ("submit", "approve", "enable"):
        item = await service.question_action(learning_db, administrator(), item["id"], QuestionAction(
            revision=item["revision"], action=action, verified=True))
    assert (await service.question_listing(learning_db, administrator(), state="enabled"))["total"] == 1
    assert len((await service.preview(learning_db, administrator(), article["id"], True))["questions"]) == 1
    await service.toggle_article(learning_db, administrator(), article["id"], article["revision"], False)
    assert (await service.question_listing(learning_db, administrator(), state="enabled"))["total"] == 0
    with pytest.raises(HTTPException):
        await service.preview(learning_db, administrator(), article["id"], True)


@pytest.mark.asyncio
async def test_multiple_choice_requires_exact_answer_set_and_does_not_store_submissions(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    payload = {**question(), "question_type": "multiple_choice", "correct_answer": ["A", "B"]}
    monkeypatch.setattr(service, "get_llm_client", lambda: SimpleNamespace(complete=AsyncMock(
        return_value=json.dumps({"questions": [payload]}))))
    await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="multiple-choice-1", revision=article["revision"], kind="questions"))
    item = (await service.detail(learning_db, administrator(), article["id"]))["questions"][0]
    assert not (await service.preview_answer(learning_db, administrator(), article["id"], item["id"], ["A"]))["is_correct"]
    assert (await service.preview_answer(learning_db, administrator(), article["id"], item["id"], ["B", "A"]))["is_correct"]
    with pytest.raises(HTTPException):
        await service.preview_answer(learning_db, administrator(), article["id"], item["id"], ["A", "A"])
    assert not learning_db.session.scalar(select(LearningAudit).where(LearningAudit.action == "preview.answer"))


@pytest.mark.asyncio
async def test_stale_candidate_never_overwrites_saved_changes(learning_db, monkeypatch):
    article = await new_article(learning_db)
    monkeypatch.setattr(service, "get_llm_client", lambda: SimpleNamespace(complete=AsyncMock(return_value=content().model_dump_json())))
    job = await service.generate(learning_db, administrator(), article["id"], Generate(
        request_id="stale-candidate-1", revision=article["revision"], kind="article"))
    changed = content().model_copy(update={"title": "人工保存的修改"})
    saved = await service.save(learning_db, administrator(), article["id"], SaveArticle(revision=article["revision"], content=changed))
    with pytest.raises(HTTPException) as error:
        await service.adopt(learning_db, administrator(), article["id"], job["id"], saved["revision"])
    assert error.value.status_code == 409
    assert (await service.detail(learning_db, administrator(), article["id"]))["draft"]["title"] == "人工保存的修改"


def test_api_denies_unprivileged_direct_requests(learning_db):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("voter")
    app.dependency_overrides[admin_actor] = lambda: actor("voter")
    async def dependency():
        yield learning_db
    app.dependency_overrides[get_async_db] = dependency
    with TestClient(app) as client:
        assert client.get("/learning/articles").status_code == 403
        assert client.get("/learning/sources").status_code == 403
        assert client.get("/learning/sources/1/similar").status_code == 403
    app.dependency_overrides.clear()


def test_source_recommendation_http_contract_and_limits(learning_db, monkeypatch):
    task_id = 9007199254740993
    seed(learning_db, task_id)
    seed(learning_db, 2)
    fetch = AsyncMock(return_value=([{"task_id": 2, "score": 0.72}], "ok"))
    monkeypatch.setattr(service.similar_tickets, "fetch_similar_ticket_hits", fetch)
    app = FastAPI()
    app.include_router(router, prefix="/api/admin")
    app.dependency_overrides[get_current_active_user_from_token] = administrator
    app.dependency_overrides[admin_actor] = administrator
    async def dependency():
        yield learning_db
    app.dependency_overrides[get_async_db] = dependency
    with TestClient(app) as client:
        response = client.get(f"/api/admin/learning/sources/{task_id}/similar")
        assert response.status_code == 200
        assert response.json()["source"]["id"] == str(task_id)
        assert response.json()["items"][0]["id"] == "2"
        assert "summary" in response.json()["items"][0]
        assert response.json()["matching_method"] == "vector"
        assert response.json()["retrieval_status"] == "ok"
        fetch.assert_awaited_once_with(task_id, 30)
        assert client.get(f"/api/admin/learning/sources/{task_id}/similar?limit=11").status_code == 422
        assert client.get(f"/api/admin/learning/sources/{task_id}/similar?limit=0").status_code == 422
    app.dependency_overrides.clear()


def test_admin_http_flow_creates_confirms_generates_and_previews(learning_db, monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api/admin")
    app.dependency_overrides[get_current_active_user_from_token] = administrator
    app.dependency_overrides[admin_actor] = administrator
    async def dependency():
        yield learning_db
    app.dependency_overrides[get_async_db] = dependency
    model = SimpleNamespace(complete=AsyncMock(return_value=json.dumps({"questions": [question()]})))
    monkeypatch.setattr(service, "get_llm_client", lambda: model)
    sources = {"materials": [{"name": "维护规范", "provenance": "维护规范v1", "text": "检查供电后再检查充电触点。"}]}
    with TestClient(app) as client:
        response = client.post("/api/admin/learning/articles", json={"title": "充电故障排查", "sources": sources})
        assert response.status_code == 201
        article = response.json()
        base = f'/api/admin/learning/articles/{article["id"]}'
        saved = client.put(base, json={"revision": article["revision"], "content": content().model_dump(), "sources": sources})
        assert saved.status_code == 200
        assert client.post(base + "/confirm", json={"revision": saved.json()["revision"]}).status_code == 422
        confirmed = client.post(base + "/confirm", json={"revision": saved.json()["revision"], "verified": True})
        assert confirmed.status_code == 200 and confirmed.json()["active_version"] == 1
        job = client.post(base + "/generate", json={"revision": confirmed.json()["revision"],
            "request_id": "http-question-1", "kind": "questions"})
        assert job.status_code == 200 and job.json()["result"]["saved_count"] == 1
        listing = client.get("/api/admin/learning/questions?state=draft")
        assert listing.status_code == 200 and listing.json()["total"] == 1
        available = client.get("/api/admin/learning/questions?state=enabled")
        assert available.status_code == 200 and available.json()["total"] == 0
        preview = client.get(base + "/preview").json()
        assert len(preview["questions"]) == 1
        assert "correct_answer" not in preview["questions"][0]
        assert "sources" not in preview["article"]
        assert model.complete.await_count == 1
    app.dependency_overrides.clear()


def test_article_deletion_migration_preserves_existing_articles(learning_db):
    path = Path(__file__).parents[1] / "alembic/versions/d84a23be91fc_learning_article_soft_delete.py"
    spec = importlib.util.spec_from_file_location("article_delete_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with learning_db.session.get_bind().begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert "deleted_at" not in {col["name"] for col in inspect(connection).get_columns("learning_articles")}
            connection.execute(LearningArticle.__table__.insert().values(id="legacy", title="现有知识点", sources=[],
                created_by="admin", created_at=service.utcnow(), updated_at=service.utcnow()))
            migration.upgrade()
            migration.upgrade()
            assert connection.execute(select(LearningArticle.id, LearningArticle.deleted_at)).one() == ("legacy", None)


def test_leaderboard_migration_preserves_existing_answers(learning_db):
    path = Path(__file__).parents[1] / "alembic/versions/f2b613e4a95c_learning_first_answer_time.py"
    spec = importlib.util.spec_from_file_location("first_answer_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    answered_at = datetime(2026, 12, 1, 10)
    table = LearningAnswer.__table__
    with learning_db.session.get_bind().begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            connection.execute(table.insert().values(id="legacy", user_id="alice", article_id="article",
                article_version=1, question_id="question", answers=["B"], is_correct=False, created_at=answered_at))
            migration.upgrade()
            migration.upgrade()
            assert connection.execute(select(table.c.answers, table.c.created_at, table.c.first_answered_at)).one() == (
                ["B"], answered_at, None,
            )


def test_migration_creates_five_tables_and_permission_idempotently(learning_db):
    path = Path(__file__).parents[1] / "alembic/versions/b5d9f307ca12_learning_content.py"
    spec = importlib.util.spec_from_file_location("learning_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    bind = learning_db.session.get_bind()
    Base.metadata.tables["permissions"].create(bind)
    for name in ("learning_audits", "learning_generations", "learning_questions", "learning_article_versions", "learning_articles"):
        Base.metadata.tables[name].drop(bind)
    with bind.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            assert "learning_articles" in inspect(connection).get_table_names()
            status = LearningQuestion.__table__.c.review_status
            assert type(status.type) is String and status.type.length == 24
            columns = inspect(connection).get_columns("learning_questions")
            migrated_status = next(column for column in columns if column["name"] == "review_status")
            assert isinstance(migrated_status["type"], String) and migrated_status["type"].length == 24
            assert not any("review_status" in constraint["sqltext"].lower()
                for constraint in inspect(connection).get_check_constraints("learning_questions"))
            connection.execute(LearningQuestion.__table__.insert().values(id="deleted-schema-check",
                article_id="schema-article", article_version=1, payload=question(), review_status="deleted",
                enabled=False, revision=1, created_at=service.utcnow(), updated_at=service.utcnow()))
            assert connection.execute(select(LearningQuestion.id).where(
                LearningQuestion.review_status == "deleted")).scalars().all() == ["deleted-schema-check"]
            assert not connection.execute(select(LearningQuestion.id).where(
                LearningQuestion.review_status != "deleted")).first()
            permissions = connection.execute(select(Permission.code).where(Permission.code == PERM_LEARNING)).scalars().all()
            assert permissions == [PERM_LEARNING]
            migration.downgrade()
            assert "learning_articles" not in inspect(connection).get_table_names()
            assert not connection.execute(select(Permission.code).where(Permission.code == PERM_LEARNING)).first()
