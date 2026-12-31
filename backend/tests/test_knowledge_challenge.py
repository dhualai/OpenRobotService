import importlib.util
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select

from app.core.auth_routes import get_current_active_user_from_token
from app.core.database import get_async_db
from app.models.identity import UserDB
from app.models.knowledge_challenge import (
    KnowledgeChallenge, KnowledgeChallengeAnswer, KnowledgeChallengeAudit, KnowledgeChallengeLike,
)
from app.models.task import Task
from app.models.wxpay import RewardRecord
from app.modules.admin.api.knowledge_challenge import AnswerBody, CreateChallenge, OverrideBody, StateBody, router
from app.modules.admin.services import knowledge_challenge as service
from app.modules.admin.services import knowledge_service as knowledge
from backend.tests.test_knowledge import actor, db, seed


def admin(user_id="reviewer"):
    return {**actor(user_id), "permissions": ["backend:knowledge-challenge:manage"]}


async def published(db, key="first", task_id=None, bounty_fen=10000):
    body = CreateChallenge(request_key=key, task_id=task_id, title="复杂定位问题",
        content="请协助排查长期定位漂移", bounty_fen=bounty_fen,
        ends_at=(service.utcnow() + timedelta(days=1)).replace(tzinfo=timezone.utc))
    draft = await service.create(db, admin(), body)
    return await service.publish(db, admin(), draft["id"], draft["version"])


async def submitted(db, challenge_id, user_id="alice", content="先检测电源再检查定位参数"):
    await service.write_answer(db, actor(user_id), challenge_id, content, 0, submit=True)
    return db.session.scalar(select(KnowledgeChallengeAnswer).where(
        KnowledgeChallengeAnswer.challenge_id == challenge_id,
        KnowledgeChallengeAnswer.author_id == user_id))


def after_deadline(monkeypatch):
    monkeypatch.setattr(knowledge, "utcnow", lambda: datetime(2026, 11, 22))


async def approve(db, challenge_id, answer_id):
    challenge = db.session.get(KnowledgeChallenge, challenge_id)
    return await service.override(db, admin(), challenge_id, OverrideBody(
        action="approve", answer_id=answer_id, reason="经复核，方案可行", version=challenge.version))


IMAGE = "/api/tasks/files/helpdesk-comment/spec-doc/images/" + "a" * 32 + ".png"
OTHER_IMAGE = "/api/tasks/files/helpdesk-comment/spec-doc/images/" + "b" * 32 + ".jpg"


@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", [None, 1])
async def test_inline_answer_images_keep_positions_through_draft_publication_and_settlement(db, monkeypatch, task_id):
    if task_id:
        seed(db, task_id)
    db.session.get(UserDB, "alice").name = "helpdesk"
    db.session.commit()
    challenge = await published(db, task_id=task_id)
    figure = f"![helpdesk]({IMAGE})"
    reference = "[排查手册](https://docs.example.com/robot-manual)"
    content = f"第一步\n\n{figure}\n\n第二步\n{reference}\nhelpdesk 13800138000 secret@example.com http://192.168.1.1/task/1"
    draft = await service.write_answer(db, actor("alice"), challenge["id"], content, 0, images=[])
    assert draft["content"] == content
    assert (await service.detail(db, actor("voter"), challenge["id"]))["answers"] == []

    await service.write_answer(db, actor("alice"), challenge["id"], content, draft["version"], submit=True, images=[])
    answer = (await service.detail(db, actor("voter"), challenge["id"]))["answers"][0]
    public_content = answer["content"]
    assert IMAGE in public_content
    assert reference in public_content
    assert public_content.index("第一步") < public_content.index(IMAGE) < public_content.index("第二步")
    assert "![helpdesk]" not in public_content
    assert "13800138000" not in public_content
    assert "secret@example.com" not in public_content
    assert "192.168.1.1" not in public_content
    assert answer["images"] == []
    assert (await service.my_answer(db, actor("alice"), challenge["id"]))["content"] == public_content

    after_deadline(monkeypatch)
    await service.settle(db, challenge["id"])
    await approve(db, challenge["id"], answer["id"])
    result = await service.detail(db, actor("voter"), challenge["id"])
    assert result["best_answer"]["content"] == public_content
    assert db.session.get(KnowledgeChallenge, challenge["id"]).snapshot["answers"][0]["content"] == public_content


@pytest.mark.asyncio
async def test_task_answer_preserves_uploaded_images_and_external_references_not_private_links(db):
    task, _ = seed(db, 1)
    challenge = await published(db, task_id=1)
    content = (f"开始\n\n![截图]({IMAGE})\n\n结束\n"
        "![外部图](https://external.example.com/a.png)\n"
        "[内部附件](/api/tasks/1/private-file)\n"
        f"![非法图]({IMAGE.replace('.png', '.svg')})")
    await service.write_answer(db, actor("alice"), challenge["id"], content, 0, submit=True)
    answer = (await service.detail(db, actor("voter"), challenge["id"]))["answers"][0]
    assert f"![截图]({IMAGE})" in answer["content"]
    assert "[外部图](https://external.example.com/a.png)" in answer["content"]
    assert "![外部图]" not in answer["content"]
    assert "/api/tasks/1/private-file" not in answer["content"]
    assert ".svg" not in answer["content"]
    assert IMAGE not in await knowledge.anonymous_text(db, task, content)


@pytest.mark.asyncio
async def test_answer_images_follow_private_draft_published_edit_and_snapshot(db, monkeypatch):
    seed(db, 1)
    challenge = await published(db, task_id=1)
    draft = await service.write_answer(db, actor("alice"), challenge["id"], "排查截图", 0, images=[IMAGE])
    assert draft["images"] == [IMAGE]
    assert (await service.detail(db, actor("voter"), challenge["id"]))["answers"] == []
    assert (await service.my_answer(db, actor("bob"), challenge["id"]))["images"] == []

    published_answer = await service.write_answer(db, actor("alice"), challenge["id"], "排查截图", draft["version"], submit=True)
    public = await service.detail(db, actor("voter"), challenge["id"])
    assert published_answer["images"] == [IMAGE]
    assert public["answers"][0]["images"] == [IMAGE]

    edited = await service.write_answer(db, actor("alice"), challenge["id"], "替换截图", published_answer["version"], images=[OTHER_IMAGE])
    assert edited["images"] == [OTHER_IMAGE]
    assert (await service.detail(db, actor("voter"), challenge["id"]))["answers"][0]["images"] == [IMAGE]
    assert edited["remaining_edits"] == 1
    edited = await service.write_answer(db, actor("alice"), challenge["id"], "替换截图", edited["version"], submit=True, images=[OTHER_IMAGE])
    assert edited["images"] == [OTHER_IMAGE]
    assert edited["remaining_edits"] == 0
    answer = db.session.scalar(select(KnowledgeChallengeAnswer))
    assert answer.history[0]["images"] == [IMAGE]
    assert answer.draft_images is None
    with pytest.raises(HTTPException) as error:
        await service.write_answer(db, actor("alice"), challenge["id"], "继续修改", edited["version"], images=[])
    assert error.value.status_code == 409

    after_deadline(monkeypatch)
    await service.settle(db, challenge["id"])
    await approve(db, challenge["id"], answer.id)
    result = await service.detail(db, actor("voter"), challenge["id"])
    assert result["best_answer"]["images"] == [OTHER_IMAGE]
    assert db.session.get(KnowledgeChallenge, challenge["id"]).snapshot["answers"][0]["images"] == [OTHER_IMAGE]


@pytest.mark.asyncio
async def test_answer_images_can_be_removed_without_changing_public_draft_early(db):
    challenge = await published(db)
    answer = await service.write_answer(db, actor("alice"), challenge["id"], "文字答案", 0, submit=True, images=[IMAGE])
    draft = await service.write_answer(db, actor("alice"), challenge["id"], "文字答案", answer["version"], images=[])
    assert draft["images"] == []
    assert (await service.detail(db, actor("voter"), challenge["id"]))["answers"][0]["images"] == [IMAGE]
    saved = await service.write_answer(db, actor("alice"), challenge["id"], "文字答案", draft["version"], submit=True, images=[])
    assert saved["images"] == []
    assert (await service.detail(db, actor("voter"), challenge["id"]))["answers"][0]["images"] == []


@pytest.mark.parametrize("images", [
    ["https://example.com/a.png"], ["javascript:alert(1)"], [IMAGE.replace(".png", ".svg")],
    [IMAGE.replace("a" * 32, "../secret")],
])
def test_answer_image_payload_rejects_untrusted_paths(images):
    with pytest.raises(ValueError):
        AnswerBody(content="答案", version=0, images=images)


def test_answer_image_payload_accepts_uploaded_images_and_deduplicates():
    assert AnswerBody(content="答案", version=0, images=[IMAGE, IMAGE]).images == [IMAGE]


def test_answer_image_payload_accepts_more_than_nine_images():
    images = [IMAGE.replace("a" * 32, f"{index:032x}") for index in range(20)]
    assert AnswerBody(content="答案", version=0, images=images).images == images


@pytest.mark.asyncio
async def test_standalone_full_lifecycle_without_creating_tasks(db, monkeypatch):
    challenge = await published(db)
    assert challenge["source"] == "standalone"
    assert challenge["questioner"] == "平台发布"
    assert not db.session.scalars(select(Task)).all()
    answer = await submitted(db, challenge["id"])
    await service.set_like(db, actor("voter"), challenge["id"], True, answer.id)
    after_deadline(monkeypatch)
    assert await service.settle(db, challenge["id"]) is True
    assert await service.settle(db, challenge["id"]) is False
    pending = await service.detail(db, actor("voter"), challenge["id"])
    assert pending["state"] == "pending_review"
    assert pending["best_answer"] is None and not pending["answers"][0]["is_best"]
    assert not pending["can_like"] and not pending["can_answer"]
    assert not db.session.scalars(select(RewardRecord)).all()
    with pytest.raises(HTTPException) as error:
        await service.community_result(db, actor("voter"), challenge["id"])
    assert error.value.status_code == 404
    await approve(db, challenge["id"], answer.id)
    result = await service.detail(db, actor("voter"), challenge["id"])
    assert result["best_answer"]["id"] == answer.id
    assert result["professionally_verified"] is False
    assert "task_id" not in result
    reward = db.session.scalar(select(RewardRecord))
    assert (reward.source_type, reward.source_id, reward.user_id, reward.amount, reward.role) == (
        "knowledge_challenge", str(challenge["id"]), "alice", 10000, "answerer")
    assert reward.status == "pending_audit"
    assert len(db.session.scalars(select(RewardRecord)).all()) == 1
    assert not db.session.scalars(select(Task)).all()


@pytest.mark.asyncio
async def test_rejected_review_requires_explicit_approval_before_first_reward(db, monkeypatch):
    challenge_id = (await published(db))["id"]
    answer = await submitted(db, challenge_id)
    after_deadline(monkeypatch)
    await service.settle(db, challenge_id)
    pending = await service.detail(db, admin(), challenge_id)
    assert pending["state"] == "pending_review"
    assert (await service.listing(db, actor("voter"), "ended"))["items"][0]["state"] == "pending_review"
    rejected = await service.override(db, admin(), challenge_id, OverrideBody(
        action="reject", reason="材料不足", version=pending["version"]))
    assert rejected["state"] == "rejected" and rejected["best_answer"] is None
    assert rejected["result_actions"] == ["approve"]
    assert not await service.settle(db, challenge_id)
    for action in ("restore", "replace"):
        with pytest.raises(HTTPException) as error:
            await service.override(db, admin(), challenge_id, OverrideBody(
                action=action, answer_id=answer.id, reason="非审核操作", version=rejected["version"]))
        assert error.value.status_code == 409
    assert not db.session.scalars(select(RewardRecord)).all()
    assert (await approve(db, challenge_id, answer.id))["reward_status"] == "pending_audit"
    assert db.session.scalars(select(RewardRecord)).one().user_id == "alice"


@pytest.mark.asyncio
async def test_review_requires_independent_manager_and_a_frozen_available_answer(db, monkeypatch):
    seed(db, 1)
    challenge_id = (await published(db, task_id=1))["id"]
    answer = await submitted(db, challenge_id, "bob")
    after_deadline(monkeypatch)
    await service.settle(db, challenge_id)
    pending = await service.detail(db, admin(), challenge_id)
    assert pending["state"] == "pending_review"
    for reader in (actor("voter"), admin("alice"), admin("bob")):
        assert not (await service.detail(db, reader, challenge_id)).get("result_actions")
        for action in ("approve", "reject"):
            with pytest.raises(HTTPException) as error:
                await service.override(db, reader, challenge_id, OverrideBody(
                    action=action, answer_id=answer.id if action == "approve" else None,
                    reason="复核", version=pending["version"]))
            assert error.value.status_code == 403
    for action in ("replace", "restore"):
        with pytest.raises(HTTPException) as error:
            await service.override(db, admin(), challenge_id, OverrideBody(
                action=action, answer_id=answer.id, reason="错误操作", version=pending["version"]))
        assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        await approve(db, challenge_id, answer.id + 99)
    assert error.value.status_code == 422
    answer.hidden = True
    await db.commit()
    with pytest.raises(HTTPException) as error:
        await approve(db, challenge_id, answer.id)
    assert error.value.status_code == 422
    assert not db.session.scalars(select(RewardRecord)).all()


@pytest.mark.asyncio
async def test_review_failure_keeps_pending_decision_and_can_retry(db, monkeypatch):
    challenge_id = (await published(db))["id"]
    answer = await submitted(db, challenge_id)
    after_deadline(monkeypatch)
    await service.settle(db, challenge_id)
    answer_id = answer.id
    with monkeypatch.context() as patch:
        patch.setattr(service, "enabled", lambda: False)
        paused = await service.detail(db, admin(), challenge_id)
        assert not paused["result_actions"] and paused["review_paused"]
        with pytest.raises(HTTPException) as error:
            await approve(db, challenge_id, answer_id)
        assert error.value.status_code == 409
    async def fail_commit():
        await db.flush()
        raise RuntimeError("commit failure")
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="commit failure"):
            await approve(db, challenge_id, answer_id)
        await db.rollback()
    assert db.session.get(KnowledgeChallenge, challenge_id).state == "pending_review"
    assert not db.session.scalars(select(RewardRecord)).all()
    assert not db.session.scalars(select(KnowledgeChallengeAudit).where(KnowledgeChallengeAudit.action == "approve")).all()
    assert (await approve(db, challenge_id, answer_id))["state"] == "completed"
    assert db.session.scalars(select(RewardRecord)).one().user_id == "alice"


@pytest.mark.asyncio
async def test_zero_bounty_still_selects_best_answer_without_granting_reward(db, monkeypatch):
    challenge = await published(db, bounty_fen=0)
    answer = await submitted(db, challenge["id"])
    after_deadline(monkeypatch)
    assert await service.settle(db, challenge["id"]) is True
    assert await service.settle(db, challenge["id"]) is False
    result = await service.community_result(db, actor("alice"), challenge["id"])
    assert result["bounty_fen"] == 0
    assert result["best_answer"]["id"] == answer.id
    assert result["my_reward_status"] is None
    assert not db.session.scalars(select(RewardRecord)).all()


@pytest.mark.parametrize("amount", [-1, 1.5, "0", True, 2147483648])
def test_bounty_rejects_negative_noninteger_and_overflow_amounts(amount):
    with pytest.raises(ValueError):
        CreateChallenge(request_key="invalid", title="问题", content="内容", bounty_fen=amount,
            ends_at=datetime(2026, 11, 21, tzinfo=timezone.utc))


@pytest.mark.asyncio
async def test_paid_question_likes_rank_answers_but_reviewer_chooses_winner(db, monkeypatch):
    challenge = await published(db)
    record = db.session.get(KnowledgeChallenge, challenge["id"])
    record.rule_version = "likes-first-submit-v1"
    await db.commit()
    first = await submitted(db, challenge["id"], "alice")
    second = await submitted(db, challenge["id"], "bob", "另一种定位方法")
    await service.set_like(db, actor("voter"), challenge["id"], True)
    await service.set_like(db, actor("voter"), challenge["id"], True, second.id)
    after_deadline(monkeypatch)
    await service.settle(db, challenge["id"])
    pending = await service.detail(db, admin(), challenge["id"])
    assert pending["state"] == "pending_review"
    assert pending["result_actions"] == ["approve", "reject"]
    assert [entry["id"] for entry in pending["answers"]] == [second.id, first.id]
    assert record.default_answer_id is None and record.best_answer_id is None
    assert record.snapshot["rule_version"] == "manual-review-v1"
    assert not db.session.scalars(select(RewardRecord)).all()
    result = await approve(db, challenge["id"], first.id)
    assert result["state"] == "completed" and result["best_answer"]["id"] == first.id
    assert db.session.scalars(select(RewardRecord)).one().user_id == "alice"
    audit = db.session.scalars(select(KnowledgeChallengeAudit).where(KnowledgeChallengeAudit.action == "approve")).one()
    assert (audit.operator_id, audit.reason, audit.before["state"]) == ("reviewer", "经复核，方案可行", "pending_review")
    assert audit.after["best_answer_id"] == first.id
    for version in (pending["version"], result["version"]):
        with pytest.raises(HTTPException) as error:
            await service.override(db, admin(), challenge["id"], OverrideBody(
                action="approve", answer_id=second.id, reason="重复提交", version=version))
        assert error.value.status_code == 409
    assert db.session.scalars(select(RewardRecord)).one().user_id == "alice"


@pytest.mark.asyncio
async def test_zero_votes_and_ties_use_first_submission_and_id(db, monkeypatch):
    challenge = await published(db, bounty_fen=0)
    first = await submitted(db, challenge["id"], "alice")
    await submitted(db, challenge["id"], "bob")
    after_deadline(monkeypatch)
    await service.settle(db, challenge["id"])
    assert db.session.get(KnowledgeChallenge, challenge["id"]).best_answer_id == first.id


@pytest.mark.asyncio
async def test_drafts_do_not_qualify_and_private_edits_do_not_replace_public_answer(db, monkeypatch):
    challenge = await published(db)
    await service.write_answer(db, actor("bob"), challenge["id"], "未提交草稿", 0)
    answer = await submitted(db, challenge["id"])
    saved = await service.write_answer(db, actor("alice"), challenge["id"], "新的私有草稿", answer.version)
    result = await service.detail(db, actor("voter"), challenge["id"])
    assert len(result["answers"]) == 1
    assert result["answers"][0]["content"] != saved["content"]
    assert "私有草稿" not in json.dumps(result, ensure_ascii=False)
    after_deadline(monkeypatch)
    await service.settle(db, challenge["id"])
    await approve(db, challenge["id"], answer.id)
    assert db.session.get(KnowledgeChallenge, challenge["id"]).best_answer_id == answer.id


@pytest.mark.asyncio
async def test_answer_allows_only_one_published_edit_and_drafts_do_not_consume_it(db):
    challenge = await published(db)
    answer = await submitted(db, challenge["id"])
    original_content, original_time = answer.content, answer.submitted_at
    await service.set_like(db, actor("voter"), challenge["id"], True, answer.id)
    mine = (await service.detail(db, actor("alice"), challenge["id"]))["answers"][0]
    assert mine["can_edit"] is True and mine["remaining_edits"] == 1
    for content in ("修订草稿一", "修订草稿二"):
        saved = await service.write_answer(db, actor("alice"), challenge["id"], content, answer.version)
        assert saved["remaining_edits"] == 1 and saved["can_submit"] is True
        assert answer.history == []
        assert answer.content == original_content
    revision_version = answer.version
    revised = await service.write_answer(db, actor("alice"), challenge["id"], "补充后的完整解答", revision_version, submit=True)
    assert revised["remaining_edits"] == 0 and revised["can_submit"] is False
    assert answer.content == "补充后的完整解答"
    assert answer.submitted_at == original_time
    assert len(answer.history) == 1 and answer.history[0]["content"] == original_content
    assert await service.answer_votes(db, answer.id) == 1
    mine = (await service.detail(db, actor("alice"), challenge["id"]))["answers"][0]
    assert mine["can_edit"] is False and mine["remaining_edits"] == 0
    for submit in (False, True):
        with pytest.raises(HTTPException) as error:
            await service.write_answer(db, actor("alice"), challenge["id"], "禁止再次修改", answer.version, submit=submit)
        assert error.value.status_code == 409
        assert "只能修改一次" in error.value.detail
    with pytest.raises(HTTPException) as stale:
        await service.write_answer(db, actor("alice"), challenge["id"], "旧版本重复提交", revision_version, submit=True)
    assert stale.value.status_code == 409
    assert answer.content == "补充后的完整解答" and len(answer.history) == 1
    assert (await service.my_answer(db, actor("bob"), challenge["id"]))["remaining_edits"] == 1
    await submitted(db, challenge["id"], "bob")


@pytest.mark.asyncio
async def test_answer_edit_permission_is_private_and_expires_with_the_question(db, monkeypatch):
    challenge = await published(db)
    answer = await submitted(db, challenge["id"])
    other = (await service.detail(db, actor("voter"), challenge["id"]))["answers"][0]
    assert other["can_edit"] is False and other["remaining_edits"] == 0
    assert (await service.my_answer(db, actor("alice"), challenge["id"]))["can_submit"] is True
    after_deadline(monkeypatch)
    mine = (await service.detail(db, actor("alice"), challenge["id"]))["answers"][0]
    assert mine["can_edit"] is False and mine["remaining_edits"] == 1
    private = await service.my_answer(db, actor("alice"), challenge["id"])
    assert private["can_submit"] is False and private["content"] == answer.content
    with pytest.raises(HTTPException) as error:
        await service.write_answer(db, actor("alice"), challenge["id"], "截止后修改", answer.version, submit=True)
    assert error.value.status_code == 409
    assert answer.history == []


@pytest.mark.asyncio
async def test_no_answers_finish_without_reward(db, monkeypatch):
    challenge = await published(db)
    after_deadline(monkeypatch)
    await service.settle(db, challenge["id"])
    assert db.session.get(KnowledgeChallenge, challenge["id"]).state == "unanswered"
    assert not db.session.scalars(select(RewardRecord)).all()


@pytest.mark.asyncio
async def test_deadline_hides_previews_and_rejects_writes_even_before_worker(db, monkeypatch):
    challenge = await published(db)
    answer = await submitted(db, challenge["id"])
    monkeypatch.setattr(knowledge, "utcnow", lambda: datetime(2026, 11, 21))
    assert (await service.listing(db, actor("voter")))["items"] == []
    for operation in (
        service.set_like(db, actor("voter"), challenge["id"], True),
        service.set_like(db, actor("voter"), challenge["id"], True, answer.id),
        service.write_answer(db, actor("bob"), challenge["id"], "迟到答案", 0, submit=True),
    ):
        with pytest.raises(HTTPException) as error:
            await operation
        assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_shared_five_question_quota_works_in_both_directions(db):
    for task_id in range(1, 6):
        seed(db, task_id)
    independent = await published(db)
    await service.set_like(db, actor("voter"), independent["id"], True)
    for task_id in range(1, 5):
        await knowledge.set_like(db, actor("voter"), task_id, True)
    with pytest.raises(HTTPException) as error:
        await knowledge.set_like(db, actor("voter"), 5, True)
    assert error.value.status_code == 429
    second = await published(db, "second")
    with pytest.raises(HTTPException):
        await service.set_like(db, actor("voter"), second["id"], True)
    await service.set_like(db, actor("voter"), independent["id"], False)
    with pytest.raises(HTTPException):
        await service.set_like(db, actor("voter"), second["id"], True)
    await service.set_like(db, actor("voter"), independent["id"], True)


@pytest.mark.asyncio
async def test_task_linked_votes_reuse_the_same_fact_and_original_month(db):
    seed(db, 1, created=datetime(2026, 8, 2))
    challenge = await published(db, task_id=1)
    assert challenge["asked_at"].startswith("2026-08-02")
    await service.set_like(db, actor("voter"), challenge["id"], True)
    result = await knowledge.set_like(db, actor("voter"), 1, True)
    assert result["valid_like_count"] == 1
    assert (await service.detail(db, actor("voter"), challenge["id"]))["like_count"] == 1
    with pytest.raises(HTTPException):
        await published(db, key="duplicate", task_id=1)


@pytest.mark.asyncio
async def test_self_likes_and_stale_answer_versions_are_rejected(db):
    challenge = await published(db)
    answer = await submitted(db, challenge["id"])
    with pytest.raises(HTTPException) as error:
        await service.set_like(db, actor("alice"), challenge["id"], True, answer.id)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        await service.write_answer(db, actor("alice"), challenge["id"], "覆盖", 0)
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_admin_override_keeps_original_finance_record_and_audit(db, monkeypatch):
    challenge = await published(db)
    first = await submitted(db, challenge["id"], "alice")
    second = await submitted(db, challenge["id"], "bob")
    after_deadline(monkeypatch)
    await service.settle(db, challenge["id"])
    await approve(db, challenge["id"], first.id)
    original_reward = db.session.scalar(select(RewardRecord))
    original = (original_reward.user_id, original_reward.amount, original_reward.status)
    record = db.session.get(KnowledgeChallenge, challenge["id"])
    updated = await service.override(db, admin(), challenge["id"], OverrideBody(
        action="replace", answer_id=second.id, reason="原答案存在错误", version=record.version))
    assert updated["best_answer"]["id"] == second.id
    assert updated["reward_attention"] is True
    assert (original_reward.user_id, original_reward.amount, original_reward.status) == original
    assert len(db.session.scalars(select(RewardRecord)).all()) == 1
    assert db.session.scalars(select(KnowledgeChallengeAudit).where(
        KnowledgeChallengeAudit.action == "replace")).one().reason == "原答案存在错误"
    assert "restore" in updated["result_actions"]
    updated = await service.override(db, admin(), challenge["id"], OverrideBody(
        action="restore", reason="再次核实，恢复原获奖人", version=updated["version"]))
    assert updated["best_answer"]["id"] == first.id and not updated["reward_attention"]
    assert db.session.scalars(select(RewardRecord)).one().id == original_reward.id
    await service.override(db, admin(), challenge["id"], OverrideBody(
        action="reject", reason="结果不予通过", version=updated["version"]))
    assert db.session.get(KnowledgeChallenge, challenge["id"]).best_answer_id is None


@pytest.mark.asyncio
async def test_pause_still_settles_and_ordinary_users_cannot_manage(db, monkeypatch):
    challenge = await published(db)
    await submitted(db, challenge["id"])
    with pytest.raises(HTTPException) as error:
        await service.change_state(db, actor("alice"), challenge["id"], StateBody(
            action="pause", reason="暂停", version=challenge["version"]))
    assert error.value.status_code == 403
    await service.change_state(db, admin(), challenge["id"], StateBody(
        action="pause", reason="补充问题信息", version=challenge["version"]))
    after_deadline(monkeypatch)
    assert await service.settle(db, challenge["id"])


@pytest.mark.asyncio
async def test_public_payloads_show_author_but_redact_sensitive_content_and_do_not_leak_drafts(db):
    challenge = await published(db)
    await submitted(db, challenge["id"], content="提单甲 alice-account 联系13800138000 http://192.168.1.20/private")
    await service.write_answer(db, actor("bob"), challenge["id"], "未发布的私人草稿", 0)
    result = await service.detail(db, actor("voter"), challenge["id"])
    assert len(result["answers"]) == 1
    assert result["answers"][0]["author"] == "提单甲"
    for secret in ("提单甲", "alice-account", "13800138000", "192.168.1.20"):
        assert secret not in result["answers"][0]["content"]
    serialized = json.dumps(result, ensure_ascii=False)
    for secret in ("未发布的私人草稿", "author_id", "publisher_id", "questioner_id"):
        assert secret not in serialized
    assert result["can_manage_state"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", [None, 1])
async def test_answer_public_links_survive_draft_publish_edit_and_settlement(db, monkeypatch, task_id):
    if task_id is not None:
        seed(db, task_id)
    challenge = await published(db, task_id=task_id)
    manual = "https://docs.example.com/robot/manual.pdf?version=2&lang=zh"
    guide = "https://mp.weixin.qq.com/s?__biz=example&mid=123&idx=1&sn=public-article"
    content = f"使用手册 {manual}，操作方法参考[排障指南]({guide})。提单甲 电话13800138000 邮箱user@example.com"
    draft = await service.write_answer(db, actor("alice"), challenge["id"], content, 0)
    assert draft["content"] == content
    assert (await service.detail(db, actor("voter"), challenge["id"]))["answers"] == []
    answer = await service.write_answer(db, actor("alice"), challenge["id"], content, draft["version"], submit=True)
    public = (await service.detail(db, actor("voter"), challenge["id"]))["answers"][0]["content"]
    assert manual in public
    assert f"[排障指南]({guide})" in public
    for secret in ("提单甲", "13800138000", "user@example.com"):
        assert secret not in public
    updated_manual = "https://docs.example.com/robot/manual-v3.pdf"
    edited = await service.write_answer(db, actor("alice"), challenge["id"], updated_manual, answer["version"], submit=True)
    assert edited["content"] == updated_manual
    row = db.session.scalar(select(KnowledgeChallengeAnswer))
    assert manual in row.history[0]["content"]
    after_deadline(monkeypatch)
    await service.settle(db, challenge["id"])
    await approve(db, challenge["id"], row.id)
    result = await service.detail(db, actor("voter"), challenge["id"])
    assert result["best_answer"]["content"] == updated_manual
    assert db.session.get(KnowledgeChallenge, challenge["id"]).snapshot["answers"][0]["content"] == updated_manual


@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", [None, 1])
async def test_answer_links_do_not_expose_internal_tickets_or_credentials(db, monkeypatch, task_id):
    if task_id is not None:
        seed(db, task_id)
    monkeypatch.setattr(service.settings, "FRONTEND_BASE_URL", "https://service.example.com/p/app")
    challenge = await published(db, task_id=task_id)
    content = (
        "公开 https://docs.example.com/manual 内网 http://192.168.1.2/robot "
        "内部[工单](https://service.example.com/p/app/tasks/12) "
        "凭据[附件](https://docs.example.com/a?access_token=do-not-leak) "
        "联系人 https://docs.example.com/13800138000"
    )
    answer = await service.write_answer(db, actor("alice"), challenge["id"], content, 0, submit=True)
    assert "https://docs.example.com/manual" in answer["content"]
    for secret in ("192.168.1.2", "/tasks/12", "do-not-leak", "13800138000"):
        assert secret not in answer["content"]
    assert answer["content"].count("[链接已隐藏]") == 4


@pytest.mark.asyncio
async def test_public_links_are_enabled_only_for_answers_not_question_or_knowledge_text(db):
    seed(db, 1)
    challenge = await published(db)
    row = db.session.get(KnowledgeChallenge, challenge["id"])
    url = "https://docs.example.com/manual"
    assert await service.public_text(db, row, url) == "[链接已隐藏]"
    task = db.session.get(Task, 1)
    assert await knowledge.anonymous_text(db, task, f"[手册]({url})") == "[附件链接已隐藏]"


@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", [None, 1])
@pytest.mark.parametrize("completed", [False, True])
async def test_answer_author_is_visible_for_all_readers_and_community_results(db, monkeypatch, task_id, completed):
    if task_id is not None:
        seed(db, task_id)
    challenge = await published(db, task_id=task_id)
    answer = await submitted(db, challenge["id"], user_id="bob")
    if completed:
        after_deadline(monkeypatch)
        await service.settle(db, challenge["id"])
        await approve(db, challenge["id"], answer.id)
    for reader in (actor("bob"), actor("voter"), admin()):
        result = await service.detail(db, reader, challenge["id"])
        assert result["answers"][0]["author"] == "接单乙"
        assert result["questioner"] == ("匿名提问人" if task_id else "平台发布")
        if completed:
            assert result["best_answer"]["author"] == "接单乙"
            community = await service.community_result(db, reader, challenge["id"])
            assert community["best_answer"]["author"] == "接单乙"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [None, ""])
async def test_answer_author_falls_back_to_username_when_name_is_empty(db, name):
    challenge = await published(db)
    await submitted(db, challenge["id"])
    user = await db.get(UserDB, "alice")
    user.name = name
    await db.commit()
    result = await service.detail(db, actor("voter"), challenge["id"])
    assert result["answers"][0]["author"] == "alice-account"


@pytest.mark.asyncio
async def test_answer_stays_readable_when_author_account_is_missing(db):
    challenge = await published(db)
    await submitted(db, challenge["id"])
    db.session.delete(await db.get(UserDB, "alice"))
    await db.commit()
    result = await service.detail(db, actor("voter"), challenge["id"])
    assert result["answers"][0]["author"] == "未知用户"


def test_migration_is_idempotent_and_supports_multiple_independent_questions():
    path = Path(__file__).parents[1] / "alembic/versions/e1f4a7b0c326_knowledge_challenges.py"
    spec = importlib.util.spec_from_file_location("challenge_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            assert "knowledge_challenges" in inspect(connection).get_table_names()
            migration.downgrade()
            assert "knowledge_challenges" not in inspect(connection).get_table_names()
    engine.dispose()


def test_api_forbids_non_admin_create_and_accepts_standalone_payload(db):
    app = FastAPI()
    app.include_router(router)

    async def get_db():
        yield db

    app.dependency_overrides[get_async_db] = get_db
    app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("alice")
    client = TestClient(app)
    body = {"request_key": "api", "title": "独立题目", "content": "无需工单", "bounty_fen": 100,
            "ends_at": "2026-11-21T00:00:00Z"}
    assert client.post("/knowledge/challenges", json=body).status_code == 403
    app.dependency_overrides[get_current_active_user_from_token] = admin
    response = client.post("/knowledge/challenges", json=body)
    assert response.status_code == 201
    assert response.json()["source"] == "standalone"
    assert client.post("/knowledge/challenges", json=body).json()["id"] == response.json()["id"]
    assert client.post("/knowledge/challenges", json={**body, "bounty_fen": 200}).status_code == 409


def test_image_migration_preserves_existing_answers_and_is_idempotent():
    path = Path(__file__).parents[1] / "alembic/versions/f2a5b8c1d437_challenge_answer_images.py"
    spec = importlib.util.spec_from_file_location("challenge_image_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE knowledge_challenge_answers (id INTEGER PRIMARY KEY, content TEXT)")
        connection.exec_driver_sql("INSERT INTO knowledge_challenge_answers (id, content) VALUES (1, 'legacy answer')")
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            columns = {column["name"]: column for column in inspect(connection).get_columns("knowledge_challenge_answers")}
            assert columns["images"]["nullable"] and columns["draft_images"]["nullable"]
            assert connection.exec_driver_sql("SELECT content, images, draft_images FROM knowledge_challenge_answers").one() == ("legacy answer", None, None)
            migration.downgrade()
            migration.downgrade()
            assert {column["name"] for column in inspect(connection).get_columns("knowledge_challenge_answers")} == {"id", "content"}
            assert connection.exec_driver_sql("SELECT content FROM knowledge_challenge_answers").scalar_one() == "legacy answer"
    engine.dispose()


def test_answer_image_api_saves_private_drafts_and_publishes_images(db):
    images = [IMAGE.replace("a" * 32, f"{index:032x}") for index in range(12)]
    published_images = [*images, OTHER_IMAGE]
    app = FastAPI()
    app.include_router(router)

    async def get_db():
        yield db

    app.dependency_overrides[get_async_db] = get_db
    app.dependency_overrides[get_current_active_user_from_token] = admin
    with TestClient(app) as client:
        created = client.post("/knowledge/challenges", json={
            "request_key": "image-api", "title": "带图问题", "content": "请附图解答", "bounty_fen": 100,
            "ends_at": "2026-11-21T00:00:00Z",
        }).json()
        base = f"/knowledge/challenges/{created['id']}"
        assert client.post(f"{base}/publish", json={"version": created["version"]}).status_code == 200
        app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("alice")
        invalid = client.put(f"{base}/my-answer", json={"content": "步骤", "version": 0, "images": ["https://example.com/image.png"]})
        assert invalid.status_code == 422
        saved = client.put(f"{base}/my-answer", json={"content": "步骤", "version": 0, "images": images})
        assert saved.status_code == 200
        assert saved.json()["images"] == images
        assert client.get(f"{base}/my-answer").json()["images"] == images
        app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("voter")
        assert client.get(base).json()["answers"] == []
        assert client.get(f"{base}/my-answer").json()["images"] == []
        app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("alice")
        submitted = client.post(f"{base}/my-answer/submit", json={"content": "步骤", "version": saved.json()["version"], "images": published_images})
        assert submitted.status_code == 200
        assert submitted.json()["images"] == published_images
        app.dependency_overrides[get_current_active_user_from_token] = lambda: actor("voter")
        assert client.get(base).json()["answers"][0]["images"] == published_images


@pytest.mark.asyncio
async def test_cancelled_questions_are_visible_in_ended_before_original_deadline(db):
    challenge = await published(db)
    await service.change_state(db, admin(), challenge["id"], StateBody(
        action="cancel", reason="取消征集", version=challenge["version"]))
    assert not (await service.listing(db, actor("voter")))["items"]
    assert (await service.listing(db, actor("voter"), "ended"))["items"][0]["id"] == challenge["id"]


@pytest.mark.asyncio
async def test_linked_task_participants_cannot_bypass_existing_self_vote_rule(db):
    seed(db, 1)
    challenge = await published(db, task_id=1)
    for user_id in ("alice", "bob", "reviewer"):
        with pytest.raises(HTTPException) as error:
            await service.set_like(db, actor(user_id), challenge["id"], True)
        assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_worker_retries_failed_settlement_without_duplicate_rewards(db, monkeypatch):
    from app.modules.admin.services import knowledge_challenge_tasks as tasks

    challenge = await published(db)
    await submitted(db, challenge["id"])
    after_deadline(monkeypatch)

    @asynccontextmanager
    async def session_factory():
        yield db

    async def failure(*args):
        raise RuntimeError("isolated failure")

    monkeypatch.setattr(tasks, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(tasks, "settle", failure)
    await tasks.run_once()
    assert db.session.get(KnowledgeChallenge, challenge["id"]).last_error
    assert not db.session.scalars(select(RewardRecord)).all()
    monkeypatch.setattr(tasks, "settle", service.settle)
    await tasks.run_once()
    await tasks.run_once()
    assert db.session.get(KnowledgeChallenge, challenge["id"]).last_error is None
    assert db.session.get(KnowledgeChallenge, challenge["id"]).state == "pending_review"
    assert not db.session.scalars(select(RewardRecord)).all()


@pytest.mark.asyncio
async def test_answer_like_quota_is_separate_and_cancellation_does_not_refund(db):
    challenges = [await published(db, key=f"answer-{position}") for position in range(6)]
    answers = [await submitted(db, challenge["id"]) for challenge in challenges]
    for challenge, answer in zip(challenges[:5], answers[:5]):
        await service.set_like(db, actor("voter"), challenge["id"], True, answer.id)
    await service.set_like(db, actor("voter"), challenges[0]["id"], False, answers[0].id)
    with pytest.raises(HTTPException) as error:
        await service.set_like(db, actor("voter"), challenges[5]["id"], True, answers[5].id)
    assert error.value.status_code == 429
    await service.set_like(db, actor("voter"), challenges[5]["id"], True)


@pytest.mark.asyncio
async def test_feature_switch_blocks_new_participation_and_grants_but_preserves_reading(db, monkeypatch):
    challenge = await published(db)
    await submitted(db, challenge["id"])
    monkeypatch.setattr(service.settings, "KNOWLEDGE_CHALLENGES_ENABLED", False)
    assert (await service.detail(db, actor("voter"), challenge["id"]))["can_answer"] is False
    with pytest.raises(HTTPException):
        await service.write_answer(db, actor("bob"), challenge["id"], "暂停期间", 0, submit=True)
    after_deadline(monkeypatch)
    assert await service.settle(db, challenge["id"]) is False
    assert not db.session.scalars(select(RewardRecord)).all()
