"""微信开放平台扫码登录（ORS-1521 二期）：state/ticket 一次性、unionid 匹配/自动建号、回调与换票。

FakeRedis 内存桩替代真实 Redis；微信 API 用 async 桩；DB 用假 db_manager，不触真库/真网。
"""
import asyncio
from urllib.parse import urlparse, parse_qs

import pytest
from fastapi import HTTPException


class _FakePipe:
    def __init__(self, r):
        self._r = r
        self._ops = []

    def get(self, key):
        self._ops.append(("get", key))
        return self

    def delete(self, key):
        self._ops.append(("delete", key))
        return self

    def execute(self):
        out = []
        for op, key in self._ops:
            if op == "get":
                out.append(self._r.get(key))
            else:
                out.append(self._r.delete(key))
        return out


class FakeRedis:
    def __init__(self, fail: bool = False):
        self._data = {}
        self.fail = fail

    def _check(self):
        if self.fail:
            raise ConnectionError("redis down")

    def set(self, key, value, ex=None):
        self._check()
        self._data[key] = value
        return True

    def get(self, key):
        self._check()
        return self._data.get(key)

    def delete(self, key):
        self._check()
        self._data.pop(key, None)
        return 1

    def pipeline(self):
        self._check()
        return _FakePipe(self)


class _FakeDb:
    def __init__(self, users=None):
        self._users = {}
        for u in users or []:
            self._users[u["username"]] = dict(u)
        self.added = None
        self.updated = []
        self.last_upr_args = None

    def get_user(self, username):
        return self._users.get(username)

    def add_user(self, **kwargs):
        self.added = kwargs
        self._users[kwargs["username"]] = {
            "id": kwargs["user_id"],
            "username": kwargs["username"],
            "name": kwargs.get("name"),
            "status": kwargs.get("status"),
            "external_credentials": kwargs.get("external_credentials"),
            "avatar_resource_id": None,
        }
        return True

    def update_user(self, user_id, **kwargs):
        self.updated.append((user_id, kwargs))
        for u in self._users.values():
            if u.get("id") == user_id:
                u.update(kwargs)
        return True

    def add_user_project_role(self, *args, **kwargs):
        self.last_upr_args = args
        return True

    def get_all_roles(self):
        return [
            {"id": "role_prod_user_1234", "name": "普通用户", "role_type": "project"},
            {"id": "user", "name": "用户", "role_type": "system"},
        ]


@pytest.fixture()
def qr_env(monkeypatch):
    from app.core import wechat_qr_auth
    monkeypatch.setattr(wechat_qr_auth, "_client", FakeRedis())
    monkeypatch.setattr(wechat_qr_auth.settings, "WECHAT_OPEN_APP_ID", "wx-open-appid")
    monkeypatch.setattr(wechat_qr_auth.settings, "WECHAT_OPEN_APP_SECRET", "open-secret")
    monkeypatch.setattr(
        wechat_qr_auth.settings,
        "WECHAT_OPEN_QR_REDIRECT_URI",
        "https://usp.ep-zl.com/t/api/auth/wechat/qr/callback",
    )
    return wechat_qr_auth


def _request(ip: str = "1.2.3.4"):
    from starlette.requests import Request
    return Request({"type": "http", "client": (ip, 5000), "headers": []})


def test_disabled_when_config_missing(monkeypatch):
    from app.core import wechat_qr_auth
    monkeypatch.setattr(wechat_qr_auth.settings, "WECHAT_OPEN_APP_ID", "")
    assert wechat_qr_auth.qr_login_enabled() is False
    with pytest.raises(wechat_qr_auth.WeChatQrAuthError) as exc:
        wechat_qr_auth.build_qrconnect_url("s")
    assert exc.value.status_code == 503


def test_build_qrconnect_url(qr_env):
    state = qr_env.create_state()
    url = qr_env.build_qrconnect_url(state)
    assert url.startswith("https://open.weixin.qq.com/connect/qrconnect?")
    assert url.endswith("#wechat_redirect")
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    assert qs["appid"] == ["wx-open-appid"]
    assert qs["redirect_uri"] == ["https://usp.ep-zl.com/t/api/auth/wechat/qr/callback"]
    assert qs["response_type"] == ["code"]
    assert qs["scope"] == ["snsapi_login"]
    assert qs["state"] == [state]


def test_state_is_one_time(qr_env):
    state = qr_env.create_state()
    assert qr_env.consume_state(state) is True
    assert qr_env.consume_state(state) is False
    assert qr_env.consume_state("") is False


def test_ticket_is_one_time(qr_env):
    ticket = qr_env.create_ticket("zhangsan")
    assert qr_env.consume_ticket(ticket) == "zhangsan"
    assert qr_env.consume_ticket(ticket) is None


def test_redis_unavailable_fail_closed(qr_env, monkeypatch):
    monkeypatch.setattr(qr_env, "_client", FakeRedis(fail=True))
    with pytest.raises(qr_env.WeChatQrAuthError) as exc:
        qr_env.create_state()
    assert exc.value.status_code == 503
    with pytest.raises(qr_env.WeChatQrAuthError) as exc2:
        qr_env.consume_state("any")
    assert exc2.value.status_code == 503


def test_resolve_matches_existing_unionid_user(qr_env, monkeypatch):
    user = {
        "id": "oid-1",
        "username": "wechat_abc",
        "status": "active",
        "name": "老用户",
        "external_credentials": {"wechat": {"unionid": "UNION_1"}},
    }
    monkeypatch.setattr(
        qr_env.IdentityService, "get_user_by_wechat_unionid", staticmethod(lambda uid: user)
    )
    fake_db = _FakeDb([user])
    monkeypatch.setattr(qr_env, "db_manager", fake_db)
    result = qr_env.resolve_or_create_user_by_unionid("UNION_1", "web-openid-1")
    assert result["username"] == "wechat_abc"
    # 补齐 website_openid（仅首次）
    assert any(
        kwargs.get("external_credentials", {}).get("wechat", {}).get("website_openid") == "web-openid-1"
        for _, kwargs in fake_db.updated
    )
    assert fake_db.added is None


def test_resolve_rejects_inactive_user(qr_env, monkeypatch):
    user = {"id": "oid-2", "username": "wechat_x", "status": "inactive", "external_credentials": {}}
    monkeypatch.setattr(
        qr_env.IdentityService, "get_user_by_wechat_unionid", staticmethod(lambda uid: user)
    )
    with pytest.raises(qr_env.WeChatQrAuthError) as exc:
        qr_env.resolve_or_create_user_by_unionid("UNION_2")
    assert exc.value.status_code == 403


def test_resolve_auto_creates_new_user(qr_env, monkeypatch):
    from app.core import google_auth
    monkeypatch.setattr(
        qr_env.IdentityService, "get_user_by_wechat_unionid", staticmethod(lambda uid: None)
    )
    fake_db = _FakeDb()
    monkeypatch.setattr(qr_env, "db_manager", fake_db)
    # resolve_default_role_id 内部使用 google_auth.db_manager
    monkeypatch.setattr(google_auth, "db_manager", fake_db)
    result = qr_env.resolve_or_create_user_by_unionid("UNION_NEW", "web-openid-9", "微信昵称")
    assert result["username"].startswith("wxqr_")
    assert result["status"] == "active"
    assert fake_db.added["external_credentials"]["wechat"]["unionid"] == "UNION_NEW"
    assert fake_db.added["external_credentials"]["wechat"]["website_openid"] == "web-openid-9"
    assert fake_db.added["name"] == "微信昵称"
    assert fake_db.last_upr_args[3] == "role_prod_user_1234"


def test_login_by_ticket_issues_tokens_once(qr_env, monkeypatch):
    fake_db = _FakeDb([{
        "id": "user_1",
        "username": "wxqr_union1",
        "status": "active",
        "name": "扫码用户",
        "avatar_resource_id": None,
        "external_credentials": {},
    }])
    monkeypatch.setattr(qr_env, "db_manager", fake_db)
    ticket = qr_env.create_ticket("wxqr_union1")
    result = qr_env.login_by_ticket(ticket)
    assert result["username"] == "wxqr_union1"
    assert result["access_token"]
    assert result["refresh_token"]
    assert result["name"] == "扫码用户"
    with pytest.raises(qr_env.WeChatQrAuthError) as exc:
        qr_env.login_by_ticket(ticket)
    assert exc.value.status_code == 401


def _patch_wechat_service(monkeypatch, openid_result, userinfo_result=None):
    from app.wechat.services import wechat_service as ws_instance

    async def fake_get_openid(code, app_id, app_secret):
        return openid_result

    async def fake_userinfo(access_token, openid, lang="zh_CN"):
        return userinfo_result

    monkeypatch.setattr(ws_instance, "get_openid", fake_get_openid)
    monkeypatch.setattr(ws_instance, "get_sns_userinfo", fake_userinfo)


def test_callback_success_posts_ticket(qr_env, monkeypatch):
    from app.core import auth_routes
    from app.wechat.services import wechat_service as ws_mod
    state = qr_env.create_state()
    _patch_wechat_service(
        monkeypatch,
        {"openid": "web-openid-1", "access_token": "at", "unionid": "UNION_1"},
    )
    monkeypatch.setattr(
        auth_routes.wechat_qr_auth,
        "resolve_or_create_user_by_unionid",
        lambda uid, oid, nick=None: {"username": "wxqr_user", "status": "active"},
    )
    resp = asyncio.run(auth_routes.wechat_qr_callback(request=_request(), code="code-1", state=state))
    body = resp.body.decode("utf-8")
    assert "ors-wechat-qr-result" in body
    assert "postMessage" in body
    assert "微信扫码登录成功" in body


def test_callback_rejects_invalid_state(qr_env, monkeypatch):
    from app.core import auth_routes
    _patch_wechat_service(monkeypatch, {"openid": "o", "access_token": "at", "unionid": "U"})
    resp = asyncio.run(auth_routes.wechat_qr_callback(request=_request(), code="code-1", state="bad"))
    body = resp.body.decode("utf-8")
    assert "登录会话已失效" in body
    assert "postMessage" in body


def test_callback_fetches_unionid_from_userinfo_when_absent(qr_env, monkeypatch):
    from app.core import auth_routes
    state = qr_env.create_state()
    _patch_wechat_service(
        monkeypatch,
        {"openid": "web-openid-2", "access_token": "at"},
        {"openid": "web-openid-2", "unionid": "UNION_FROM_USERINFO", "nickname": "昵称"},
    )
    captured = {}

    def fake_resolve(uid, oid, nick=None):
        captured.update({"uid": uid, "oid": oid, "nick": nick})
        return {"username": "wechat_abc", "status": "active"}

    monkeypatch.setattr(auth_routes.wechat_qr_auth, "resolve_or_create_user_by_unionid", fake_resolve)
    resp = asyncio.run(auth_routes.wechat_qr_callback(request=_request(), code="c", state=state))
    assert "ors-wechat-qr-result" in resp.body.decode("utf-8")
    assert captured == {"uid": "UNION_FROM_USERINFO", "oid": "web-openid-2", "nick": "昵称"}


def test_wechat_profile_fetch_backfills_unionid(monkeypatch):
    """公众号侧拉取用户资料时顺带回填 external_credentials.wechat.unionid / gzh_openid。"""
    from app.wechat.api import wechat as wechat_api
    from app.wechat.services import wechat_service as ws_instance

    async def fake_userinfo(access_token, openid, lang="zh_CN"):
        return {"openid": openid, "unionid": "UNION_GZH", "nickname": "公众号昵称", "headimgurl": ""}

    monkeypatch.setattr(ws_instance, "get_sns_userinfo", fake_userinfo)
    monkeypatch.setattr(
        wechat_api.user_service,
        "get_user_detail",
        staticmethod(lambda username: {
            "id": "oid-old",
            "username": username,
            "name": "",
            "external_credentials": {"usp": {"username": "wangzhuo"}},
        }),
    )
    captured = {}

    def fake_update(user_id, **kwargs):
        captured["user_id"] = user_id
        captured.update(kwargs)
        return True

    monkeypatch.setattr(wechat_api.db_manager, "update_user", fake_update)
    asyncio.run(wechat_api.fetch_and_persist_wechat_user_profile("oid-old", "sns-token"))
    assert captured["user_id"] == "oid-old"
    assert captured["name"] == "公众号昵称"
    wechat_cred = captured["external_credentials"]["wechat"]
    assert wechat_cred["unionid"] == "UNION_GZH"
    assert wechat_cred["gzh_openid"] == "oid-old"
    # 原有 usp 凭证不能被覆盖
    assert captured["external_credentials"]["usp"]["username"] == "wangzhuo"


def test_exchange_success_and_reuse_rejected(qr_env, monkeypatch):
    from app.core import auth_routes
    fake_db = _FakeDb([{
        "id": "user_2",
        "username": "wxqr_u2",
        "status": "active",
        "name": "n",
        "avatar_resource_id": 7,
        "external_credentials": {},
    }])
    monkeypatch.setattr(qr_env, "db_manager", fake_db)
    ticket = qr_env.create_ticket("wxqr_u2")
    result = asyncio.run(auth_routes.wechat_qr_exchange(auth_routes.WeChatQrTicketRequest(ticket=ticket)))
    assert result["username"] == "wxqr_u2"
    assert result["avatar_resource_id"] == 7
    with pytest.raises(HTTPException) as exc:
        asyncio.run(auth_routes.wechat_qr_exchange(auth_routes.WeChatQrTicketRequest(ticket=ticket)))
    assert exc.value.status_code == 401
