import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app.core.auth_routes import get_current_active_user_from_token
from app.core.database import get_async_db
from app.models.identity import UserDB
from app.models.learning import LearningQuestion
from app.models.task import Task, TaskStatus
from app.models.wxpay import RewardConfig, RewardRecord, RewardStatus, TransferBill
from app.modules.admin.api.learning import QuestionAction, SubmitArticle
from app.modules.admin.services import learning_service as service
from app.modules.tasks.api.learning import ReviewDecision, router
from app.modules.tasks.schemas.ticket import TicketUpdate
from app.modules.tasks.services.ticket_service import TicketService
from app.modules.wxpay.service import RewardService, WithdrawService, wxpay_client
from app.services import learning_reviews as reviews
from backend.tests.test_knowledge import actor, db
from backend.tests.test_learning import administrator, confirmed_article, learning_db
from backend.tests.test_learning_article_review import add_question


@pytest.fixture(autouse=True)
def isolated_reminders(monkeypatch):
    monkeypatch.setattr("app.modules.tasks.services.ticket_service._cancel_reminders_safely", lambda task_id: None)


async def submit_bonus(db, amount=1250, reviewer_id="alice"):
    article = await confirmed_article(db)
    question = await add_question(db, article)
    submitted = await service.question_action(db, administrator(), question.id,
        QuestionAction(revision=question.revision, action="submit", reviewer_id=reviewer_id, reward_amount=amount))
    return article, question, await db.get(Task, int(submitted["review_task_id"]))


def rewards(db):
    return db.session.scalars(select(RewardRecord).where(RewardRecord.source_type == reviews.SOURCE)).all()


@pytest.mark.parametrize("schema", [QuestionAction, SubmitArticle])
@pytest.mark.parametrize("amount", [-1, 1.5, "100", True, 2147483648])
def test_bonus_rejects_invalid_integer_cents(schema, amount):
    with pytest.raises(ValidationError):
        schema(revision=1, action="submit", reward_amount=amount)


@pytest.mark.asyncio
async def test_article_submit_stores_bonus_and_append_preserves_it(learning_db):
    article = await confirmed_article(learning_db)
    first = await add_question(learning_db, article)
    submitted = await service.submit_article_review(learning_db, administrator(), article["id"],
        SubmitArticle(revision=article["revision"], reviewer_id="alice", reward_amount=1234))
    task_id = int(submitted["review_task_id"])
    assert (await reviews.detail(learning_db, actor("alice"), task_id))["reward_amount"] == 1234
    second = await add_question(learning_db, article, "追加题目")
    await service.question_action(learning_db, administrator(), second.id,
        QuestionAction(revision=second.revision, action="submit", reviewer_id="bob", reward_amount=9999))
    detail = await reviews.detail(learning_db, actor("alice"), task_id)
    assert detail["reward_amount"] == 1234 and detail["assigned_to"] == "alice"
    assert {entry["id"] for entry in detail["questions"]} == {first.id, second.id}
    assert rewards(learning_db) == []


@pytest.mark.asyncio
async def test_transfer_then_approval_rewards_final_assignee_once(learning_db):
    article, question, task = await submit_bonus(learning_db)
    before = await reviews.detail(learning_db, actor("alice"), task.id)
    moved = await reviews.reassign(learning_db, actor("alice"), task.id,
        SimpleNamespace(revision=before["revision"], reviewer_id="bob"))
    assert moved["assigned_to"] == "bob" and moved["reward_amount"] == 1250
    assert not moved["can_review"]
    with pytest.raises(HTTPException) as hidden:
        await reviews.detail(learning_db, actor("alice"), task.id)
    assert hidden.value.status_code == 404
    detail = await reviews.detail(learning_db, actor("bob"), task.id)
    assert detail["revision"] > before["revision"]
    assert detail["question"] == before["question"]
    assert rewards(learning_db) == []
    result = await reviews.decide(learning_db, actor("bob"), task.id,
        ReviewDecision(revision=detail["revision"], action="approve", verified=True))
    reward, = rewards(learning_db)
    assert (reward.user_id, reward.amount, reward.source_id, reward.role) == ("bob", 1250, str(task.id), "assignee")
    assert reward.status == RewardStatus.PENDING_AUDIT
    assert reward.expire_at is not None
    assert result["reward"]["id"] == reward.id
    assert result["reward"]["status"] == RewardStatus.PENDING_AUDIT
    reward.status = RewardStatus.SUCCESS
    await learning_db.commit()
    assert (await reviews.detail(learning_db, actor("bob"), task.id))["reward"]["status"] == RewardStatus.SUCCESS
    with pytest.raises(HTTPException) as duplicate:
        await reviews.decide(learning_db, actor("bob"), task.id,
            ReviewDecision(revision=detail["revision"], action="approve", verified=True))
    assert duplicate.value.status_code == 409 and len(rewards(learning_db)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("threshold,status", [(2000, RewardStatus.PENDING), (1000, RewardStatus.PENDING_AUDIT)])
async def test_admin_approval_uses_current_assignee_and_global_audit_policy(learning_db, threshold, status):
    learning_db.add(RewardConfig(config_key="audit_policy", enabled=True, config=json.dumps({"auto_pass_max_fen": threshold})))
    await learning_db.commit()
    article, question, task = await submit_bonus(learning_db)
    await service.question_action(learning_db, administrator(), question.id,
        QuestionAction(revision=question.revision, action="approve", verified=True,
            review_revision=reviews.review_revision(task)))
    reward, = rewards(learning_db)
    assert reward.user_id == "alice" and reward.status == status
    assert reward.expire_at is not None
    if status == RewardStatus.PENDING:
        assert reward.audit_by == "AUTO"
    else:
        assert reward.audit_by is None and reward.audit_remark


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["reject", "cancel", "zero", "legacy"])
async def test_non_earning_outcomes_never_create_reward(learning_db, action):
    article, question, task = await submit_bonus(learning_db, amount=0 if action in ("zero", "legacy") else 1250)
    if action == "legacy":
        task.metadata_info = {key: value for key, value in task.metadata_info.items() if key != "reward_amount"}
        await learning_db.commit()
    if action == "cancel":
        await reviews.finish_reviews(learning_db, administrator(), article_id=article["id"])
        await learning_db.commit()
        assert task.status == TaskStatus.CANCELED
    else:
        await reviews.decide(learning_db, actor("alice"), task.id, ReviewDecision(
            revision=reviews.review_revision(task), action="reject" if action == "reject" else "approve",
            verified=True, reason="需要修改"))
    assert rewards(learning_db) == []
    assert (await reviews.detail(learning_db, administrator(), task.id))["reward_amount"] == (1250 if action in ("reject", "cancel") else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("assignee", [None, "inactive", "missing"])
async def test_bonus_approval_requires_valid_final_assignee(learning_db, assignee):
    article, question, task = await submit_bonus(learning_db, reviewer_id=None if assignee is None else "alice")
    task_id, question_id = task.id, question.id
    if assignee == "inactive":
        (await learning_db.get(UserDB, "alice")).status = "inactive"
    elif assignee == "missing":
        task.assigned_to = "missing"
    await learning_db.commit()
    with pytest.raises(HTTPException) as invalid:
        await reviews.decide(learning_db, administrator(), task.id,
            ReviewDecision(revision=reviews.review_revision(task), action="approve", verified=True), administrative=True)
    assert invalid.value.status_code == 422
    assert (await learning_db.get(Task, task_id)).status in reviews.ACTIVE_STATES
    assert (await learning_db.get(LearningQuestion, question_id)).review_status == "pending_review"
    assert rewards(learning_db) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("person,revision,target,status", [
    ("reviewer", None, "bob", 403), ("bob", None, "alice", 404),
    ("alice", 1, "bob", 409), ("alice", None, "missing", 422),
])
async def test_transfer_rejects_unauthorized_stale_or_invalid_requests(learning_db, person, revision, target, status):
    article, question, task = await submit_bonus(learning_db)
    with pytest.raises(HTTPException) as rejected:
        await reviews.reassign(learning_db, actor(person), task.id,
            SimpleNamespace(revision=revision or reviews.review_revision(task), reviewer_id=target))
    assert rejected.value.status_code == status
    assert task.assigned_to == "alice" and rewards(learning_db) == []


@pytest.mark.asyncio
async def test_reward_failure_rolls_back_approval(learning_db, monkeypatch):
    article, question, task = await submit_bonus(learning_db)
    task_id, question_id = task.id, question.id
    grant_batch = RewardService.grant_batch
    async def fail_after_flush(*args, **kwargs):
        await grant_batch(*args, **kwargs)
        raise RuntimeError("奖励记账失败")
    monkeypatch.setattr(RewardService, "grant_batch", AsyncMock(side_effect=fail_after_flush))
    with pytest.raises(RuntimeError, match="奖励记账失败"):
        await reviews.decide(learning_db, actor("alice"), task_id,
            ReviewDecision(revision=reviews.review_revision(task), action="approve", verified=True))
    await learning_db.commit()
    assert (await learning_db.get(Task, task_id)).status in reviews.ACTIVE_STATES
    assert (await learning_db.get(LearningQuestion, question_id)).review_status == "pending_review"
    assert rewards(learning_db) == []


@pytest.mark.asyncio
async def test_generic_ticket_updates_cannot_bypass_review_transfer(learning_db, monkeypatch):
    article, question, task = await submit_bonus(learning_db)
    monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=task))
    monkeypatch.setattr("app.modules.tasks.services.ticket_service.to_user_id", lambda identity: identity)
    monkeypatch.setattr(learning_db, "execute", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(learning_db, "commit", AsyncMock())
    monkeypatch.setattr("app.modules.tasks.services.ticket_service._cancel_reminders_safely", lambda task_id: None)
    for change in (
        lambda: TicketService.assign_ticket(learning_db, task.id, "bob"),
        lambda: TicketService.update_ticket(learning_db, task.id, TicketUpdate(assigned_to="bob")),
    ):
        with pytest.raises(HTTPException) as blocked:
            await change()
        assert blocked.value.status_code == 422
    assert task.assigned_to == "alice" and rewards(learning_db) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("openid,username,expected", [
    ("bound-openid", "alice-account", "bound-openid"), (None, "wechat_alice", "alice"), (None, "alice-account", ""),
])
async def test_reward_uses_assignee_payment_identity_not_business_account_id(learning_db, openid, username, expected):
    user = await learning_db.get(UserDB, "alice")
    user.username, user.wechat_openid = username, openid
    await learning_db.commit()
    article, question, task = await submit_bonus(learning_db)
    await reviews.decide(learning_db, administrator(), task.id,
        ReviewDecision(revision=reviews.review_revision(task), action="approve", verified=True), administrative=True)
    reward, = rewards(learning_db)
    assert reward.openid == expected


def test_transfer_routes_authorize_current_assignee_without_admin_permission(learning_db):
    article, question, task = asyncio.run(submit_bonus(learning_db))
    app = FastAPI()
    app.include_router(router, prefix="/tasks")
    app.dependency_overrides[get_async_db] = lambda: learning_db
    app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("alice")
    path = f"/tasks/learning/reviews/{task.id}"
    with TestClient(app) as client:
        assert client.get(f"{path}/reviewers").status_code == 200
        assert client.post(f"{path}/reassign", json={"revision": reviews.review_revision(task)}).status_code == 422
        response = client.post(f"{path}/reassign", json={"revision": reviews.review_revision(task), "reviewer_id": "bob"})
        assert response.status_code == 200 and response.json()["assigned_to"] == "bob"
        assert client.get(path).status_code == 404
        assert client.get(f"{path}/reviewers").status_code == 404
        app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("bob")
        assert client.get(path).json()["reward_amount"] == 1250


@pytest.mark.asyncio
async def test_preexisting_reward_cannot_create_second_payout_or_approve(learning_db):
    article, question, task = await submit_bonus(learning_db)
    task_id, question_id = task.id, question.id
    learning_db.add(RewardRecord(id="existing", user_id="alice", openid="", amount=1250,
        scene_name="题目审核奖励", reward_desc="已有奖励",
        source_type=reviews.SOURCE, source_id=str(task_id), role="assignee", status=RewardStatus.PENDING_AUDIT))
    await learning_db.commit()
    with pytest.raises(HTTPException) as duplicate:
        await reviews.decide(learning_db, actor("alice"), task_id,
            ReviewDecision(revision=reviews.review_revision(task), action="approve", verified=True))
    assert duplicate.value.status_code == 409 and len(rewards(learning_db)) == 1
    assert (await learning_db.get(Task, task_id)).status in reviews.ACTIVE_STATES
    assert (await learning_db.get(LearningQuestion, question_id)).review_status == "pending_review"


@pytest.mark.asyncio
async def test_generic_assign_api_preserves_review_guard_status(learning_db, monkeypatch):
    from app.modules.tasks.api.task import assign_task

    monkeypatch.setattr(TicketService, "assign_ticket", AsyncMock(side_effect=HTTPException(422, "请在审核详情中转派")))
    with pytest.raises(HTTPException) as rejected:
        await assign_task(1, "bob", db=learning_db, current_user=actor("alice"))
    assert rejected.value.status_code == 422


@pytest.mark.asyncio
async def test_finished_review_cannot_be_transferred(learning_db):
    article, question, task = await submit_bonus(learning_db)
    await reviews.decide(learning_db, actor("alice"), task.id,
        ReviewDecision(revision=reviews.review_revision(task), action="reject", reason="需要修改"))
    with pytest.raises(HTTPException) as rejected:
        await reviews.reassign(learning_db, actor("alice"), task.id,
            SimpleNamespace(revision=reviews.review_revision(task), reviewer_id="bob"))
    assert rejected.value.status_code == 409
    assert task.assigned_to == "alice" and rewards(learning_db) == []


@pytest.mark.asyncio
async def test_unbound_assignee_can_withdraw_after_binding_without_regrant(learning_db, monkeypatch):
    monkeypatch.setattr("app.modules.wxpay.service.settings.WXPAY_ENABLED", True)
    article, question, task = await submit_bonus(learning_db)
    await reviews.decide(learning_db, actor("alice"), task.id,
        ReviewDecision(revision=reviews.review_revision(task), action="approve", verified=True))
    reward, = rewards(learning_db)
    reward.status = RewardStatus.PENDING
    await learning_db.commit()
    transfer = AsyncMock(return_value={"state": "WAIT_USER_CONFIRM", "package_info": "test-package"})
    monkeypatch.setattr(wxpay_client, "create_transfer", transfer)
    unbound = await WithdrawService.withdraw(learning_db, reward.id, "alice")
    assert unbound.action == "rejected" and "绑定微信" in unbound.message
    transfer.assert_not_awaited()
    assert learning_db.session.scalars(select(TransferBill)).all() == []
    (await learning_db.get(UserDB, "alice")).wechat_openid = "new-bound-openid"
    await learning_db.commit()
    bound = await WithdrawService.withdraw(learning_db, reward.id, "alice")
    assert bound.action == "confirm"
    assert transfer.await_args.kwargs["openid"] == "new-bound-openid"
    assert len(rewards(learning_db)) == 1
    reused = await WithdrawService.withdraw(learning_db, reward.id, "alice")
    assert reused.action == "confirm" and transfer.await_count == 1


@pytest.mark.asyncio
async def test_review_reward_scheduler_retries_binding_but_preserves_other_sources(learning_db, monkeypatch):
    from app.modules.wxpay import tasks

    monkeypatch.setattr("app.modules.wxpay.service.settings.WXPAY_ENABLED", True)
    article, question, task = await submit_bonus(learning_db)
    await reviews.decide(learning_db, actor("alice"), task.id,
        ReviewDecision(revision=reviews.review_revision(task), action="approve", verified=True))
    reward, = rewards(learning_db)
    reward.status = RewardStatus.PENDING
    learning_db.add(RewardRecord(id="other-empty", user_id="bob", openid="", amount=1250,
        scene_name="其他奖励", reward_desc="不改变旧来源", source_type="task", source_id="other", role="assignee", status=RewardStatus.PENDING))
    await learning_db.commit()
    @asynccontextmanager
    async def isolated_session():
        yield learning_db
    withdraw = AsyncMock(return_value=SimpleNamespace(action="processing"))
    monkeypatch.setattr(tasks, "AsyncSessionLocal", isolated_session)
    monkeypatch.setattr(WithdrawService, "withdraw", withdraw)
    result = await tasks._flush_pending_rewards_to_withdraw()
    withdraw.assert_awaited_once_with(learning_db, reward.id, "alice")
    assert result["skipped_no_openid"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("include_normal", [False, True])
async def test_duplicate_status_sync_does_not_close_review_without_decision(learning_db, monkeypatch, include_normal):
    from app.modules.tasks.api import task as task_api

    article, question, review_task = await submit_bonus(learning_db)
    normal = Task(id=9999, source="manual", title="普通工单", status=TaskStatus.IN_PROGRESS)
    result = MagicMock()
    result.unique.return_value.all.return_value = [(None, review_task)] + ([(None, normal)] if include_normal else [])
    monkeypatch.setattr(learning_db, "execute", AsyncMock(return_value=result))
    monkeypatch.setattr(learning_db, "commit", AsyncMock())
    log = AsyncMock()
    monkeypatch.setattr(task_api.OperationLogService, "log", log)
    monkeypatch.setattr(task_api, "_add_system_comment", AsyncMock())
    monkeypatch.setattr(task_api, "ws_broadcast_task_updated", AsyncMock())
    monkeypatch.setattr(task_api.NotificationOutboxService, "cancel_task_notifications", MagicMock())
    count = await task_api._sync_duplicate_status(learning_db, 9998, TaskStatus.CLOSED, "alice",
        {"duplicate_status_sync_enabled": True})
    assert review_task.status == TaskStatus.IN_PROGRESS and question.review_status == "pending_review"
    assert count == int(include_normal) and log.await_count == int(include_normal)
    assert rewards(learning_db) == []
    if include_normal:
        assert normal.status == TaskStatus.CLOSED
