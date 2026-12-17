# -*- coding: utf-8 -*-
"""网页版邀请码注册 + 自助改密（ORS-1250）。

被测（app/core/auth_routes.py）：
  - POST /auth/register：邀请码必填（统一错误语不泄露存在性）、用户名规则
    （字母开头 3~32 位、禁 wechat 前缀）、密码 ≥8、邮箱可选格式校验、
    同 IP 滑动窗口限流（429）、注册成功直接签发 Token（status=active、
    permissions=["user"]、email 落库、绑定项目自动加角色）。
  - POST /auth/change-password：旧密码验证 → 新密码落哈希。

一律不连真库：SessionLocal / db_manager 均 monkeypatch。
"""
import importlib
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.core.auth_routes as ar
from app.core import rate_limit as rl
from app.core.auth_routes import router as auth_router
from tests.test_login_rate_limit import FakeRedis


class _FakeSession:
    """_consume_invite 用的最小 Session 替身。"""

    def __init__(self, invite, update_result=1):
        self._invite = invite
        self._update_result = update_result
        self.committed = False

    def query(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def first(self):
        return self._invite

    def update(self, *a, **k):
        return self._update_result

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    def close(self):
        pass

    def refresh(self, obj):
        pass


def _invite(**over):
    row = SimpleNamespace(
        id=1, code="ORS-TEST-CODE", note=None, project_id=None,
        max_uses=1, used_count=0, expires_at=None, created_by="admin",
        created_at=datetime.utcnow(), is_active=1,
    )
    for k, v in over.items():
        setattr(row, k, v)
    return row


@pytest.fixture()
def client(monkeypatch):
    """TestClient + db_manager 打桩（get_user 默认「不存在」，add_user 成功）。"""
    app = FastAPI()
    app.include_router(auth_router, prefix="/auth")
    monkeypatch.setattr(ar, "SessionLocal", lambda: _FakeSession(_invite()))
    monkeypatch.setattr(ar.db_manager, "get_user", lambda username: None, raising=False)
    add_user = MagicMock(return_value=True)
    monkeypatch.setattr(ar.db_manager, "add_user", add_user, raising=False)
    monkeypatch.setattr(ar.db_manager, "update_user", lambda *a, **k: True, raising=False)
    add_upr = MagicMock()
    monkeypatch.setattr(ar.db_manager, "add_user_project_role", add_upr, raising=False)
    # 默认角色动态解析（2026-12-17）：注册/谷歌首登不再写死 role_e9351224，
    # 从 roles 里按名字取「普通用户」，测试给一个稳定的假角色，避免走真库查询
    monkeypatch.setattr(
        ar.db_manager, "get_all_roles",
        lambda: [{"id": "role_default_test", "name": "普通用户", "role_type": "project"}],
        raising=False,
    )
    # 注册限流已迁 Redis（ORS-1521）：挂内存桩，用例间天然隔离（进程重启不再清零）
    monkeypatch.setattr(rl, "_client", FakeRedis())
    c = TestClient(app)
    c.add_upr = add_upr
    c.add_user_mock = add_user
    return c


def _reg(client, username="alice", password="password123", invite="ORS-TEST-CODE", **extra):
    payload = {"username": username, "password": password, "invite_code": invite}
    payload.update(extra)
    return client.post("/auth/register", json=payload)


class TestRegister:
    def test_success_returns_token_and_active_user(self, client):
        resp = _reg(client)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["access_token"] and data["refresh_token"]
        # add_user：status=active、permissions=["user"]（schema 层拦 422，接口层拦 400）
        kw = client.add_user_mock.call_args
        assert kw.kwargs.get("status") == "active"
        assert kw.kwargs.get("permissions") == ["user"]
        # add_user_project_role 被调用（默认全局角色）
        assert client.add_upr.call_count >= 1

    def test_email_persisted_via_update_user(self, client, monkeypatch):
        calls = []
        monkeypatch.setattr(ar.db_manager, "update_user", lambda uid, **kw: calls.append((uid, kw)) or True, raising=False)
        _reg(client, email="Bob@Example.com")
        assert any("email" in kw for _, kw in calls), "注册邮箱应经 update_user 落库"

    def test_invalid_invite_code(self, client, monkeypatch):
        monkeypatch.setattr(ar, "SessionLocal", lambda: _FakeSession(None))
        resp = _reg(client, invite="ORS-NOPE-NOPE")
        assert resp.status_code == 400
        # 统一错误语：不泄露「码是否存在」
        assert resp.json()["detail"] == "邀请码无效或已失效"

    def test_expired_invite(self, client, monkeypatch):
        expired = _invite(expires_at=datetime.utcnow() - timedelta(days=1))
        monkeypatch.setattr(ar, "SessionLocal", lambda: _FakeSession(expired))
        assert _reg(client).status_code == 400

    def test_exhausted_invite(self, client, monkeypatch):
        used_up = _invite(max_uses=1, used_count=1)
        monkeypatch.setattr(ar, "SessionLocal", lambda: _FakeSession(used_up, update_result=0))
        assert _reg(client).status_code == 400

    def test_deactivated_invite(self, client, monkeypatch):
        off = _invite(is_active=0)
        monkeypatch.setattr(ar, "SessionLocal", lambda: _FakeSession(off))
        assert _reg(client).status_code == 400

    def test_username_rules(self, client):
        assert _reg(client, username="1abc").status_code == 400      # 非字母开头
        assert _reg(client, username="ab").status_code == 400        # 少于 3 位
        assert _reg(client, username="wechat_fake").status_code == 400  # 冒用微信命名空间
        assert _reg(client, username="a b c").status_code == 400     # 含空格
        assert _reg(client, username="alice-01").status_code == 200  # 合法

    def test_weak_password(self, client):
        # schema 层（Pydantic min_length）拦 422；接口层双保险拦 400
        assert _reg(client, password="short").status_code in (400, 422)

    def test_bad_email(self, client):
        assert _reg(client, email="not-an-email").status_code == 400

    def test_duplicate_username(self, client, monkeypatch):
        monkeypatch.setattr(ar.db_manager, "get_user", lambda username: {"id": "x"}, raising=False)
        resp = _reg(client)
        assert resp.status_code == 400
        assert "已被使用" in resp.json()["detail"]

    def test_rate_limit_429(self, client):
        ip = "testclient"
        # 限流已迁 Redis（ORS-1521）：用桩打满窗口计数，下一次请求即 429
        for _ in range(rl.REGISTER_MAX_PER_WINDOW):
            rl.register_ip_hit(ip)
        resp = _reg(client)
        assert resp.status_code == 429

    def test_bound_project_adds_role(self, client, monkeypatch):
        bound = _invite(project_id="p-1")
        monkeypatch.setattr(ar, "SessionLocal", lambda: _FakeSession(bound))
        _reg(client)
        # add_user_project_role 被调用两次：默认全局角色 + 项目绑定
        assert client.add_upr.call_count == 2


class TestChangePassword:
    def _client_with_user(self, monkeypatch, stored_hash):
        app = FastAPI()
        app.include_router(auth_router, prefix="/auth")
        app.dependency_overrides[ar.get_current_active_user_from_token] = lambda: {"id": "u-1", "username": "alice"}
        monkeypatch.setattr(ar.db_manager, "get_user", lambda username: {"id": "u-1", "password_hash": stored_hash}, raising=False)
        calls = []
        monkeypatch.setattr(ar.db_manager, "update_user", lambda uid, **kw: calls.append(kw) or True, raising=False)
        return TestClient(app), calls

    def test_wrong_old_password(self, monkeypatch):
        from app.core.security import get_password_hash
        c, _ = self._client_with_user(monkeypatch, get_password_hash("correct-old-1"))
        resp = c.post("/auth/change-password", json={"old_password": "wrong-old-999", "new_password": "newpass-123"})
        assert resp.status_code == 400

    def test_success_updates_hash(self, monkeypatch):
        from app.core.security import get_password_hash, verify_password
        old_hash = get_password_hash("correct-old-1")
        c, calls = self._client_with_user(monkeypatch, old_hash)
        resp = c.post("/auth/change-password", json={"old_password": "correct-old-1", "new_password": "brand-new-99"})
        assert resp.status_code == 200
        assert len(calls) == 1 and "password_hash" in calls[0]
        assert verify_password("brand-new-99", calls[0]["password_hash"])

    def test_usp_password_is_rewritten(self, monkeypatch):
        from app.core.security import get_password_hash, verify_password
        old_hash = get_password_hash("usp-old-pass")
        user = {
            "id": "u-1",
            "password_hash": get_password_hash("login-hash-not-used"),
            "external_credentials": {"usp": {"username": "luohao", "password": old_hash}},
        }
        app = FastAPI()
        app.include_router(auth_router, prefix="/auth")
        app.dependency_overrides[ar.get_current_active_user_from_token] = lambda: {"id": "u-1", "username": "wechat_abc"}
        monkeypatch.setattr(ar.db_manager, "get_user", lambda username: user, raising=False)
        calls = []
        monkeypatch.setattr(ar.db_manager, "update_user", lambda uid, **kw: calls.append(kw) or True, raising=False)
        resp = TestClient(app).post(
            "/auth/change-password",
            json={"old_password": "usp-old-pass", "new_password": "usp-new-pass"},
        )
        assert resp.status_code == 200
        assert len(calls) == 1
        assert verify_password("usp-new-pass", calls[0]["password_hash"])
        assert verify_password("usp-new-pass", calls[0]["external_credentials"]["usp"]["password"])
        assert calls[0]["external_credentials"]["usp"]["username"] == "luohao"

    def test_new_password_min_length(self, monkeypatch):
        from app.core.security import get_password_hash
        c, calls = self._client_with_user(monkeypatch, get_password_hash("correct-old-1"))
        resp = c.post("/auth/change-password", json={"old_password": "correct-old-1", "new_password": "short"})
        assert resp.status_code in (400, 422)  # schema 层 422 / 接口层 400 均为有效拦截
        assert not calls
