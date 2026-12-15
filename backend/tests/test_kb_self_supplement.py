"""用户自助知识补充（ORS-1332）接口测试。

覆盖：
  - 相似知识检索聚合返回（只查已审核入库）
  - 相似知识不拦截投稿（无勾选确认）
  - 创建 source=user 知识点 + 用户草稿
  - 我的投稿只返回自己的记录
  - 模型新增字段/标题 hash 稳定
不连真库：get_db 与登录依赖用 Mock 覆盖。
"""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.kb_supplement import KbSupplementDraft, KbSupplementQuestion
from app.modules.call.api import kb as kb_api
from app.modules.admin.api import kb_supplement as ks

USER = {"id": "u-bob", "username": "bob", "name": "Bob", "permissions": [], "roles": {}}
REVIEWER = {"id": "u-r", "username": "reviewer", "name": "审核人", "permissions": ["admin"], "roles": {}}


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

    def first(self):
        return self._all[0] if self._all else None


@pytest.fixture
def db():
    mock = MagicMock()
    mock.commit = AsyncMock()
    mock.execute = AsyncMock(return_value=_Res(scalar=0))
    mock.get = AsyncMock(return_value=None)
    mock.add = MagicMock()
    return mock


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(kb_api.router, prefix="/api/call")

    async def override_db():
        yield db

    app.dependency_overrides[kb_api.get_db] = override_db
    app.dependency_overrides[kb_api.get_current_active_user_from_token] = lambda: USER
    with TestClient(app) as test_client:
        yield test_client


def _high_similar():
    return {
        "items": [{"kind": "kb", "id": "c1", "title": "车不动", "snippet": "检查锁区", "score": 0.82}],
        "high_similarity": True,
        "threshold": 0.55,
    }


def test_qid_is_stable_and_whitespace_insensitive():
    assert kb_api._qid("车不动 怎么办") == kb_api._qid("  车不动怎么办 ")
    assert kb_api._qid("车不动怎么办") != kb_api._qid("车不动")


def test_model_has_self_supplement_columns():
    columns = KbSupplementQuestion.__table__.c
    for name in ("source", "submitter_id", "submitter_name", "feedback_id",
                 "usp_version", "similar_hits", "duplicate_ack"):
        assert name in columns


def test_similar_endpoint_returns_aggregated_items(client):
    with patch.object(kb_api, "_collect_similar", new=AsyncMock(return_value=_high_similar())):
        resp = client.get("/api/call/kb/similar", params={"q": "车不动"})
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["high_similarity"] is True
    assert data["items"][0]["title"] == "车不动"


def test_submit_not_blocked_by_similar_knowledge(client, db):
    with patch.object(kb_api, "_collect_similar", new=AsyncMock(return_value=_high_similar())):
        resp = client.post("/api/call/kb/supplements", json={
            "title": "车不动怎么办",
            "content": "检查锁区，确认没有互锁，然后重新下发任务。",
        })
    assert resp.status_code == 200, resp.text
    added = [call.args[0] for call in db.add.call_args_list]
    assert any(isinstance(item, KbSupplementQuestion) for item in added)


def test_submit_creates_user_question_and_draft(client, db):
    db.execute = AsyncMock(side_effect=[_Res(scalar=0), _Res(rows=["2.11.2"])])
    with patch.object(kb_api, "_collect_similar", new=AsyncMock(return_value=_high_similar())):
        resp = client.post("/api/call/kb/supplements", json={
            "title": "车不动怎么办",
            "content": "检查锁区，确认没有互锁，然后重新下发任务。",
            "related_usp": True,
            "usp_version": "2.11.2",
        })
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "submitted"
    added = [call.args[0] for call in db.add.call_args_list]
    question = next(item for item in added if isinstance(item, KbSupplementQuestion))
    draft = next(item for item in added if isinstance(item, KbSupplementDraft))
    assert question.source == "user"
    assert question.status == "submitted"
    assert question.submitter_id == "u-bob"
    assert question.usp_version == "2.11.2"
    assert draft.content_md.startswith("检查锁区")
    assert draft.author_id == "u-bob"


def test_db_similar_only_searches_approved_questions():
    """未审核/驳回/缺口知识点不能出现在相似知识自检结果里。"""
    assert kb_api.ALLOWED_STATUSES == ("approved",)
    db = MagicMock()
    db.execute = AsyncMock(return_value=_Res(rows=[]))
    asyncio.run(kb_api._db_similar(db, "车不动"))
    stmt = db.execute.call_args.args[0]
    sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "kb_supplement_questions.status IN ('approved')" in sql
    assert "submitted" not in sql and "reviewing" not in sql


def test_my_supplements_returns_only_own_rows(client, db):
    row = SimpleNamespace(
        id="u_1", title="我的知识点", status="submitted", usp_version="2.11.2",
        review_comment="", reward_cents=0, created_at=datetime(2026, 12, 14, 1, 0, 0),
        updated_at=datetime(2026, 12, 14, 1, 0, 0), source="user", submitter_id="u-bob",
    )
    db.execute = AsyncMock(side_effect=[
        _Res(scalar=1),
        _Res(rows=[row]),
        _Res(rows=[]),
    ])
    resp = client.get("/api/call/kb/supplements/mine")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["title"] == "我的知识点"
    assert data["items"][0]["status"] == "submitted"


def test_approve_user_submission_rewards_submitter(tmp_path):
    """用户投稿审核通过：发奖励给投稿人（不是 assignee），金额按审核人定档。"""
    q = SimpleNamespace(
        id="u_1", source="user", submitter_id="u-bob", submitter_name="Bob",
        title="车不动怎么办", status="submitted", reward_cents=500,
        usp_version="2.11.2", ticket_id=None, assignee_id=None,
        review_comment=None, description="用户自助补充", qtype="用户投稿",
        hit_count=0, week_date="20261214", env="prod", ticket_no=None,
        pushed_at=None, updated_at=None, created_at=None,
    )
    draft = SimpleNamespace(content_md="检查锁区，确认没有互锁，然后重新下发任务。")
    db = MagicMock()
    db.commit = AsyncMock()
    db.get = AsyncMock(return_value=q)
    db.execute = AsyncMock(side_effect=[_Res(scalar=0), _Res(rows=[draft])])

    app = FastAPI()
    app.include_router(ks.kb_supplement_router, prefix="/api/admin")

    async def override_db():
        yield db

    app.dependency_overrides[ks.get_db] = override_db
    app.dependency_overrides[ks.get_current_active_user_from_token] = lambda: REVIEWER

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

    posted = []

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            posted.append((args, kwargs))
            return _Resp()

    with patch.object(ks, "KB_ROOT", tmp_path), \
         patch.object(ks, "run_in_threadpool", new=AsyncMock(return_value=draft.content_md)), \
         patch.object(ks.httpx, "AsyncClient", return_value=_Client()), \
         patch("app.modules.wxpay.service.RewardService.grant", new=AsyncMock()) as grant:
        with TestClient(app) as client:
            resp = client.post("/api/admin/kb/supplement-questions/u_1/approve",
                               json={"reward_cents": 800})
    assert resp.status_code == 200, resp.text
    assert q.status == "approved"
    assert q.reward_cents == 800
    grant.assert_awaited_once()
    args = grant.await_args.args[1]
    assert args.user_id == "u-bob"
    assert args.amount == 800
    assert args.source_type == "kb_supplement_user"
    assert args.source_id == "u_1"
    assert (tmp_path / "team" / "kb_supplement" / "user" / "车不动怎么办.md").is_file()
    # 用户投稿与缺口补充走同一个按篇增量入库接口，审核通过即刻可检索
    ingest_calls = [kw for _args, kw in posted if "/api/ai/kb/ingest/file" in str(_args[0])]
    assert ingest_calls, posted
    assert ingest_calls[0]["json"]["path"] == "team/kb_supplement/user/车不动怎么办.md"
