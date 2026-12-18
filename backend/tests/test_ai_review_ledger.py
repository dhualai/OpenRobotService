"""AI 检视台账：数据入库、查询与判定回写接口单测。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.auth_routes import get_current_active_user_from_token as core_auth_dep
from app.modules.admin.api.auth import get_current_active_user_from_token as admin_auth_dep
from app.modules.admin.api import ai_review_ledger as api
from app.modules.admin.services import ai_review_ledger as svc
from app.models.ai_review_ledger import AiReviewLedgerItem, AiReviewLedgerPR


class _Res:
    def __init__(self, rows=None):
        self._rows = list(rows or [])

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


USER = {"id": "u-bob", "username": "bob", "permissions": [api.PERM_CODE], "roles": {}}
PLAIN = {"id": "u-x", "username": "x", "permissions": [], "roles": {}}


@pytest.fixture
def db():
    mock = MagicMock()
    mock.get = AsyncMock(return_value=None)
    mock.execute = AsyncMock(return_value=_Res())
    mock.commit = AsyncMock()
    mock.rollback = AsyncMock()
    mock.delete = AsyncMock()
    mock.add = MagicMock()
    return mock


@pytest.fixture
def make_client(db):
    clients = []

    def _make(user=USER):
        app = FastAPI()
        app.include_router(api.router, prefix="/api/admin")

        async def override_db():
            yield db

        app.dependency_overrides[api.get_async_db] = override_db
        app.dependency_overrides[core_auth_dep] = lambda: user
        app.dependency_overrides[admin_auth_dep] = lambda: user
        clients.append(TestClient(app))
        return clients[-1]

    yield _make
    for c in clients:
        c.close()


# ---------------------------------------------------------------- 服务层

def test_apply_verdict_to_body_replaces_old_mark():
    body = (
        "### 🔴 必须采纳\n\n"
        "- `a.py:12`：问题一\n"
        "- `b.py:34`：问题二 ✅ **采纳**（@old 12-01）\n"
    )
    out = svc.apply_verdict_to_body(
        body, 2, "b.py:34", "问题二", "reject", "误报", "bob", "12-18")
    line = [ln for ln in out.split("\n") if "b.py:34" in ln][0]
    assert "❌ **不予采纳**：误报（@bob 12-18）" in line
    assert "✅ **采纳**" not in line
    assert "@old" not in line


def test_apply_verdict_to_body_fallback_by_location():
    body = "- `a.py:1`：新条目\n- `b.py:2`：问题二\n"
    # item_index 1 指向 a.py，但按定位应命中 b.py
    out = svc.apply_verdict_to_body(
        body, 1, "b.py:2", "问题二", "adopt", "", "bob", "12-18")
    assert "✅ **采纳**（@bob 12-18）" in [ln for ln in out.split("\n") if "b.py" in ln][0]


def test_apply_verdict_to_body_stale_item():
    with pytest.raises(ValueError, match="报告评论已更新"):
        svc.apply_verdict_to_body(
            "- `a.py:1`：问题\n", 1, "b.py:2", "问题", "adopt", "", "bob")


@pytest.mark.asyncio
async def test_write_verdict_comment_requires_token(monkeypatch):
    monkeypatch.setattr(svc.settings, "AI_REVIEW_GITHUB_TOKEN", "")
    ok, status, detail = await svc.write_verdict_comment(
        1, 1, "a.py", "问题", "adopt", "", "bob")
    assert (ok, status) == (False, 503)


@pytest.mark.asyncio
async def test_write_verdict_comment_success(monkeypatch):
    monkeypatch.setattr(svc.settings, "AI_REVIEW_GITHUB_TOKEN", "token-x")
    calls = []

    async def fake_gh(method, path, token, payload=None):
        calls.append((method, path, payload))
        if method == "GET":
            return 200, {"body": "- `a.py:1`：问题\n"}
        return 200, {"id": 1}

    monkeypatch.setattr(svc, "_gh_request", fake_gh)
    ok, status, _ = await svc.write_verdict_comment(
        42, 1, "a.py:1", "问题", "adopt", "", "bob")
    assert ok and status == 200
    assert [c[0] for c in calls] == ["GET", "PATCH"]
    assert calls[1][1] == "issues/comments/42"
    assert "✅ **采纳**" in calls[1][2]["body"]


# ---------------------------------------------------------------- 入库与鉴权

def test_ingest_rejects_bad_token(make_client, db, monkeypatch):
    monkeypatch.setattr(api.settings, "AI_REVIEW_INGEST_TOKEN", "secret")
    resp = make_client().post("/api/admin/ai-review/ingest",
                              json={"prs": []}, headers={"X-AI-Review-Token": "bad"})
    assert resp.status_code == 401


def test_ingest_rejects_when_token_unset(make_client, db, monkeypatch):
    monkeypatch.setattr(api.settings, "AI_REVIEW_INGEST_TOKEN", "")
    resp = make_client().post("/api/admin/ai-review/ingest",
                              json={"prs": []}, headers={"X-AI-Review-Token": "anything"})
    assert resp.status_code == 503


def test_ingest_creates_pr_and_items(make_client, db, monkeypatch):
    monkeypatch.setattr(api.settings, "AI_REVIEW_INGEST_TOKEN", "secret")
    payload = {"repo": "dhualai/OpenRobotService", "prs": [{
        "pr": 701, "title": "标题", "author": "bob", "url": "https://x/pull/701",
        "state": "MERGED", "head_branch": "feat/x",
        "created": "2026-12-13T16:30:00Z",  # UTC+8 已是周一 12-14
        "runs": 1, "quick_triggered": True, "report": True,
        "comment_id": 123, "comment_url": "https://x#issuecomment-123",
        "items": [{
            "item_index": 1, "level": "AI", "path": "a.py:12", "line": 12,
            "desc": "问题", "verdict": "adopt", "verdict_by": "bob",
            "comment_id": 123, "comment_url": "https://x#issuecomment-123",
        }],
    }]}
    resp = make_client().post("/api/admin/ai-review/ingest", json=payload,
                              headers={"X-AI-Review-Token": "secret"})
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body == {"prs": 1, "items": 1}
    added = [c.args[0] for c in db.add.call_args_list]
    pr_obj = [o for o in added if isinstance(o, AiReviewLedgerPR)][0]
    item_obj = [o for o in added if isinstance(o, AiReviewLedgerItem)][0]
    assert pr_obj.week_start == "2026-12-14"
    assert pr_obj.deep_review is True
    assert item_obj.verdict == "adopt"
    assert item_obj.verdict_source == "comment"
    assert item_obj.line == 12
    db.commit.assert_awaited_once()


# ---------------------------------------------------------------- 查询

def _pr_row(**over):
    data = dict(
        pr_number=701, repo="dhualai/OpenRobotService", title="标题", author="bob",
        url="https://x/pull/701", state="MERGED", head_branch="feat/x",
        created_at=api._parse_iso("2026-12-14T02:00:00Z"), merged_at=None,
        week_start="2026-12-14", runs=1, sentinel=0, quick_triggered=True,
        deep_review=True, review_layer="deep", comment_id=123,
        comment_url="https://x#issuecomment-123", report_sha="abc1234",
        ingested_at=api._parse_iso("2026-12-18T01:00:00Z"),
    )
    data.update(over)
    return SimpleNamespace(**data)


def _item_row(**over):
    data = dict(
        id=1, pr_number=701, item_key="k", item_index=1, level="AI",
        location="a.py:12", line=12, desc="问题", comment_id=123,
        comment_url="https://x#issuecomment-123", verdict="adopt",
        verdict_source="comment", verdict_by="bob",
        verdict_at=None, verdict_reason=None,
        updated_at=api._utcnow(),
    )
    data.update(over)
    return SimpleNamespace(**data)


def test_get_ledger_metrics_and_week_filter(make_client, db):
    db.execute = AsyncMock(side_effect=[
        _Res(rows=[_pr_row()]),
        _Res(rows=[_item_row()]),
    ])
    resp = make_client().get("/api/admin/ai-review/ledger?week=2026-12-14")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["week_start"] == "2026-12-14"
    assert data["metrics"]["prs"] == 1
    assert data["metrics"]["items"] == 1
    assert data["metrics"]["adopt"] == 1
    assert data["metrics"]["adopt_rate"] == 100.0
    assert data["prs"][0]["items"][0]["verdict"] == "adopt"
    assert data["trend"][0]["week_start"] == "2026-12-14"


def test_get_ledger_requires_permission(make_client, db):
    db.execute = AsyncMock(side_effect=[_Res(rows=[]), _Res(rows=[])])
    resp = make_client(PLAIN).get("/api/admin/ai-review/ledger")
    assert resp.status_code == 403


def test_get_ledger_rejects_non_monday(make_client, db):
    resp = make_client().get("/api/admin/ai-review/ledger?week=2026-12-15")
    assert resp.status_code == 422


# ---------------------------------------------------------------- 判定回写

def _verdict_client(make_client, db, monkeypatch, result=(True, 200, {})):
    monkeypatch.setattr(api.settings, "AI_REVIEW_GITHUB_TOKEN", "token-x")
    mock_write = AsyncMock(return_value=result)
    monkeypatch.setattr(api, "write_verdict_comment", mock_write)
    return make_client(), mock_write


def test_put_verdict_updates_item_after_writeback(make_client, db, monkeypatch):
    item = _item_row(verdict=None, verdict_source=None, verdict_by=None)
    db.execute = AsyncMock(return_value=_Res(rows=[item]))
    client, mock_write = _verdict_client(make_client, db, monkeypatch)
    resp = client.put("/api/admin/ai-review/ledger/items/1/verdict",
                      json={"verdict": "adopt", "reason": ""})
    assert resp.status_code == 200
    assert resp.json()["data"]["verdict"] == "adopt"
    mock_write.assert_awaited_once()
    assert item.verdict == "adopt"
    assert item.verdict_source == "page"
    assert item.verdict_by == "bob"
    db.commit.assert_awaited_once()


def test_put_verdict_reject_requires_reason(make_client, db, monkeypatch):
    client, mock_write = _verdict_client(make_client, db, monkeypatch)
    resp = client.put("/api/admin/ai-review/ledger/items/1/verdict",
                      json={"verdict": "reject", "reason": "  "})
    assert resp.status_code == 422
    mock_write.assert_not_awaited()
    db.commit.assert_not_awaited()


def test_put_verdict_writeback_conflict_leaves_item(make_client, db, monkeypatch):
    item = _item_row(verdict=None, verdict_source=None, verdict_by=None)
    db.execute = AsyncMock(return_value=_Res(rows=[item]))
    client, _ = _verdict_client(make_client, db, monkeypatch,
                                result=(False, 409, "报告评论已更新，请先重新同步台账"))
    resp = client.put("/api/admin/ai-review/ledger/items/1/verdict",
                      json={"verdict": "adopt", "reason": ""})
    assert resp.status_code == 409
    assert item.verdict is None
    db.rollback.assert_awaited_once()
    db.commit.assert_not_awaited()


def test_put_verdict_requires_github_token(make_client, db, monkeypatch):
    monkeypatch.setattr(api.settings, "AI_REVIEW_GITHUB_TOKEN", "")
    resp = make_client().put("/api/admin/ai-review/ledger/items/1/verdict",
                             json={"verdict": "adopt", "reason": ""})
    assert resp.status_code == 503


def test_models_registered_and_mysql_ddl_compiles():
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable

    from app.models.base import Base
    import app.models  # noqa: F401  确保汇聚导入面已注册

    for table in ("ai_review_ledger_prs", "ai_review_ledger_items"):
        assert table in Base.metadata.tables
        ddl = str(CreateTable(Base.metadata.tables[table]).compile(dialect=mysql.dialect()))
        assert "CREATE TABLE" in ddl
