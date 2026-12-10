"""回答反馈接口（1203 v1）。

被测：
  用户侧（/api/call/feedback）
    - GET  /config        开关/展示概率（env 默认 0.3）
    - POST ""             提交反馈（原因校验、幂等去重）
  工作台（/api/admin/ai-feedbacks）
    - GET  ""             列表（仅知识库管理员/审核人）
    - POST /{id}/status   处理状态
    - POST /{id}/to-supplement  采纳为知识补充（生成 open 状态知识点）

一律不连真库：conftest 已把 app.core.database 换成 MagicMock；
这里 override get_db 与鉴权依赖，返回可编排的 Mock。
"""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.ai_feedback import AiAnswerFeedback
from app.models.kb_supplement import KbSupplementQuestion
from app.modules.call.api import feedback as fb_api
from app.modules.admin.api import ai_feedback as af_api

USER = {"id": "u-bob", "username": "bob", "name": "Bob", "permissions": [], "roles": {}}
ADMIN = {"id": "u-adm", "username": "admin", "name": "管理员", "permissions": ["admin"], "roles": {}}


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class _Res:
    def __init__(self, scalar=None, rows=None, all_rows=None):
        self._scalar = scalar
        self._rows = list(rows or [])
        self._all = list(all_rows or [])

    def scalar(self):
        return self._scalar

    def scalars(self):
        return _Scalars(self._rows)

    def all(self):
        return self._all

    def __iter__(self):
        return iter(self._all)


def _row(**over):
    data = dict(
        id="f1",
        conversation_id=1,
        message_id=2,
        session_id="s1",
        user_id="u-bob",
        username="bob",
        user_name="Bob",
        question="为什么车不动",
        answer_excerpt="请检查锁区",
        sources=None,
        dialog_context=None,
        reason="unsolved",
        content="按答案操作后仍然不动",
        images=None,
        status="pending",
        supplement_question_id=None,
        reward_cents=0,
        reviewer_id=None,
        review_comment=None,
        created_at=datetime(2026, 12, 3, 8, 0, 0),
        reviewed_at=None,
    )
    data.update(over)
    return SimpleNamespace(**data)


@pytest.fixture
def db():
    mock = MagicMock()
    mock.commit = AsyncMock()
    mock.refresh = AsyncMock()
    mock.execute = AsyncMock(return_value=_Res())
    mock.get = AsyncMock(return_value=None)
    mock.add = MagicMock()
    mock.delete = AsyncMock()
    return mock


@pytest.fixture
def make_client(db):
    clients = []

    def _make(user, db_override=None):
        app = FastAPI()
        app.include_router(fb_api.router, prefix="/api/call")
        app.include_router(af_api.router, prefix="/api/admin")

        async def override_db():
            yield db_override or db

        app.dependency_overrides[fb_api.get_db] = override_db
        app.dependency_overrides[fb_api.get_current_active_user_from_token] = lambda: user
        app.dependency_overrides[af_api.get_current_active_user_from_token] = lambda: user
        clients.append(TestClient(app))
        return clients[-1]

    yield _make
    for c in clients:
        c.close()


def test_config_default_rate(make_client, monkeypatch):
    monkeypatch.delenv("AI_FEEDBACK_ENABLED", raising=False)
    monkeypatch.delenv("AI_FEEDBACK_RATE", raising=False)
    body = make_client(USER).get("/api/call/feedback/config").json()
    assert body["code"] == 0
    assert body["data"] == {"enabled": True, "rate": 0.3}


def test_create_rejects_bad_reason(make_client):
    resp = make_client(USER).post("/api/call/feedback", json={"reason": "bad"})
    assert resp.status_code == 400


def test_create_feedback_ok(make_client, db):
    db.execute.return_value = _Res(scalar=None)  # 无重复
    body = make_client(USER).post("/api/call/feedback", json={
        "conversation_id": 1,
        "message_id": 2,
        "session_id": "s1",
        "question": "为什么车不动",
        "answer_excerpt": "请检查锁区",
        "dialog_context": [{"role": "user", "content": "之前的问题"}, {"role": "assistant", "content": "之前的回答"}],
        "reason": "unsolved",
        "content": "按答案操作后仍然不动",
    }).json()
    assert body["code"] == 0
    assert body["data"]["duplicated"] is False
    db.add.assert_called_once()
    row = db.add.call_args[0][0]
    assert isinstance(row, AiAnswerFeedback)
    assert row.reason == "unsolved"
    assert row.user_id == "u-bob"
    # 前几轮对话随反馈留档（JSON 存储）
    assert "之前的问题" in (row.dialog_context or "")


def test_create_feedback_dedupes_by_message(make_client, db):
    db.execute.return_value = _Res(rows=[_row(id="existing-id", reason="wrong")])
    body = make_client(USER).post("/api/call/feedback", json={
        "message_id": 2, "reason": "wrong",
    }).json()
    assert body["data"]["duplicated"] is True
    assert body["data"]["id"] == "existing-id"
    db.add.assert_not_called()


def test_create_feedback_merges_reaction_placeholder(make_client, db):
    """先点了 👎（占位行 reason=dislike），再提交详细反馈 → 合并同一行，不新增。"""
    placeholder = _row(id="reaction-1", reason="dislike", content=None,
                       images=None, status="reaction")
    db.execute.return_value = _Res(rows=[placeholder])
    body = make_client(USER).post("/api/call/feedback", json={
        "message_id": 2, "reason": "unsolved", "content": "门打不开",
    }).json()
    assert body["data"]["duplicated"] is False
    assert body["data"].get("updated") is True
    assert placeholder.reason == "unsolved"
    assert placeholder.content == "门打不开"
    assert placeholder.status == "pending"
    db.add.assert_not_called()
    db.commit.assert_awaited()


def test_reaction_like_creates_placeholder(make_client, db):
    db.execute.return_value = _Res(rows=[])
    body = make_client(USER).post("/api/call/feedback/reaction", json={
        "message_id": 9, "conversation_id": 1, "session_id": "s1",
        "sentiment": "like", "answer_excerpt": "答案很准",
    }).json()
    assert body["data"] == {"message_id": 9, "sentiment": "like"}
    row = db.add.call_args[0][0]
    assert isinstance(row, AiAnswerFeedback)
    assert row.reason == "like"
    assert row.reason == "like"
    assert row.status == "reaction"
    assert row.message_id == 9
    db.commit.assert_awaited()


def test_reaction_toggle_updates_existing_row(make_client, db):
    row = _row(id="r1", reason="like", status="reaction", content=None)
    db.execute.return_value = _Res(rows=[row])
    body = make_client(USER).post("/api/call/feedback/reaction", json={
        "message_id": 2, "sentiment": "dislike",
    }).json()
    assert body["data"]["sentiment"] == "dislike"
    assert row.reason == "dislike"
    assert row.reason == "dislike"  # 占位 reason 跟随态度


def test_reaction_cancel_deletes_placeholder(make_client, db):
    row = _row(id="r1", reason="like", status="reaction", content=None)
    db.execute.return_value = _Res(rows=[row])
    body = make_client(USER).post("/api/call/feedback/reaction", json={
        "message_id": 2, "sentiment": "",
    }).json()
    assert body["data"]["sentiment"] is None
    db.delete.assert_awaited_once_with(row)
    db.commit.assert_awaited()


def test_reaction_cancel_keeps_detailed_feedback(make_client, db):
    row = _row(id="f1", reason="unsolved")
    db.execute.return_value = _Res(rows=[row])
    make_client(USER).post("/api/call/feedback/reaction", json={
        "message_id": 2, "sentiment": "",
    })
    db.delete.assert_not_awaited()
    assert row.reason == "unsolved"  # 详细反馈保留，取消不删


def test_reaction_rejects_bad_sentiment(make_client):
    resp = make_client(USER).post("/api/call/feedback/reaction", json={
        "message_id": 2, "sentiment": "angry",
    })
    assert resp.status_code == 400


def test_my_reactions_returns_map(make_client, db):
    db.execute.return_value = _Res(all_rows=[(2, "like"), (3, "unsolved"), (4, "dislike")])
    body = make_client(USER).get(
        "/api/call/feedback/reactions", params={"conversation_id": 1}).json()
    assert body["data"]["reactions"] == {"2": "like", "3": "dislike", "4": "dislike"}


def test_admin_list_requires_manager(make_client):
    resp = make_client(USER).get("/api/admin/ai-feedbacks")
    assert resp.status_code == 403


def test_admin_list_ok(make_client, db):
    db.execute.side_effect = [
        _Res(rows=[_row(dialog_context='[{"role": "user", "content": "之前问过的问题"}]')]),
        _Res(all_rows=[("pending", 1)]),
    ]
    body = make_client(ADMIN).get("/api/admin/ai-feedbacks").json()
    assert body["code"] == 0
    assert body["data"]["items"][0]["reason_label"] == "没解决我的问题"
    # 前几轮对话解析成结构返回（老数据为空数组）
    assert body["data"]["items"][0]["dialog_context"][0]["content"] == "之前问过的问题"
    assert body["data"]["counts"]["pending"] == 1


def test_status_update(make_client, db):
    row = _row()
    db.get.return_value = row
    body = make_client(ADMIN).post("/api/admin/ai-feedbacks/f1/status", json={
        "status": "rejected", "comment": "重复反馈",
    }).json()
    assert body["code"] == 0
    assert row.status == "rejected"
    assert row.review_comment == "重复反馈"
    db.commit.assert_awaited()


def test_to_supplement_creates_question(make_client, db):
    row = _row()
    db.get.side_effect = lambda model, key: row if model is AiAnswerFeedback else None
    body = make_client(ADMIN).post("/api/admin/ai-feedbacks/f1/to-supplement").json()
    assert body["code"] == 0
    assert body["data"]["created"] is True
    qid = body["data"]["question_id"]
    assert qid.startswith("fb")
    assert row.status == "accepted"
    assert row.supplement_question_id == qid
    # 生成的知识补充为待补充 open 状态
    added = [c[0][0] for c in db.add.call_args_list]
    q = next(x for x in added if isinstance(x, KbSupplementQuestion))
    assert q.status == "open"
    assert "为什么车不动" in q.title


def test_can_manage_superuser():
    """超级名单（胡健楠/风味茄子）对问答反馈工作台全权限。"""
    from app.modules.admin.api import ai_feedback as af
    assert af._can_manage({"name": "风味茄子", "username": "fengweiquzi", "permissions": []})
