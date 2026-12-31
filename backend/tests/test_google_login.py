"""谷歌登录（ORS-1521）：验签 + 匹配/自动建号。

验签用例用本进程生成的 RSA 密钥对自签 ID token，JWKS 注入进程内缓存，全程不出网；
建号/匹配用例 monkeypatch verify 与 IdentityService/db_manager，不触真库。
"""
import json
import time

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

CLIENT_ID = "test-client-id.apps.googleusercontent.com"
_SUB = "123456789012345678901"


def _rsa_keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(pyjwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "test-kid"
    jwk["alg"] = "RS256"
    return key, jwk


def _make_token(sign_key, claims, kid="test-kid"):
    now = int(time.time())
    base = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": _SUB,
        "email": "tester@example.com",
        "email_verified": True,
        "name": "Tester",
        "iat": now,
        "exp": now + 3600,
    }
    base.update(claims or {})
    return pyjwt.encode(base, sign_key, algorithm="RS256", headers={"kid": kid})


@pytest.fixture()
def google_env(monkeypatch):
    from app.core import config, google_auth
    key, jwk = _rsa_keypair()
    monkeypatch.setattr(config.settings, "GOOGLE_OAUTH_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(google_auth, "_jwks_cache", {"keys": [jwk], "fetched_at": time.time()})
    return key


def test_verify_accepts_valid_token(google_env):
    from app.core import google_auth
    claims = google_auth.verify_google_id_token(_make_token(google_env, None))
    assert claims["sub"] == _SUB
    assert claims["email_verified"] is True


def test_verify_rejects_wrong_audience(google_env):
    from app.core import google_auth
    token = _make_token(google_env, {"aud": "other-client"})
    with pytest.raises(google_auth.GoogleAuthError):
        google_auth.verify_google_id_token(token)


def test_verify_rejects_wrong_issuer(google_env):
    from app.core import google_auth
    token = _make_token(google_env, {"iss": "https://evil.example"})
    with pytest.raises(google_auth.GoogleAuthError):
        google_auth.verify_google_id_token(token)


def test_verify_rejects_expired_token(google_env):
    from app.core import google_auth
    token = _make_token(google_env, {"iat": int(time.time()) - 7200, "exp": int(time.time()) - 3600})
    with pytest.raises(google_auth.GoogleAuthError) as exc:
        google_auth.verify_google_id_token(token)
    assert "过期" in exc.value.detail


def test_verify_tolerates_small_clock_skew(google_env):
    """服务器时钟略慢（iat 小幅超前）时靠 leeway 仍能登录（2026-12-30 漂移事故）。"""
    from app.core import google_auth
    now = int(time.time())
    token = _make_token(google_env, {"iat": now + 20, "exp": now + 3620})
    claims = google_auth.verify_google_id_token(token)
    assert claims["sub"] == _SUB


def test_verify_rejects_large_future_iat(google_env):
    from app.core import google_auth
    now = int(time.time())
    token = _make_token(google_env, {"iat": now + 300, "exp": now + 3900})
    with pytest.raises(google_auth.GoogleAuthError) as exc:
        google_auth.verify_google_id_token(token)
    assert exc.value.status_code == 401


def test_verify_rejects_unknown_kid(google_env):
    from app.core import google_auth
    token = _make_token(google_env, None, kid="rotated-kid")
    with pytest.raises(google_auth.GoogleAuthError) as exc:
        google_auth.verify_google_id_token(token)
    assert exc.value.status_code == 401


def test_verify_disabled_without_client_id(monkeypatch):
    from app.core import config, google_auth
    monkeypatch.setattr(config.settings, "GOOGLE_OAUTH_CLIENT_ID", "")
    with pytest.raises(google_auth.GoogleAuthError) as exc:
        google_auth.verify_google_id_token("whatever")
    assert exc.value.status_code == 503


def test_fetch_jwks_uses_github_raw_accept(monkeypatch):
    from app.core import config, google_auth

    monkeypatch.setattr(
        config.settings,
        "GOOGLE_JWKS_URL",
        "https://api.github.com/repos/example/mirror/contents/jwks.json",
    )
    monkeypatch.setattr(google_auth, "_jwks_cache", {"keys": None, "fetched_at": 0})
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"keys": [{"kid": "test-kid"}]}

    def fake_get(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(google_auth.httpx, "get", fake_get)

    assert google_auth._fetch_jwks() == [{"kid": "test-kid"}]
    assert captured["headers"]["Accept"] == "application/vnd.github.raw+json"
    assert captured["timeout"] == 10.0


class _FakeDb:
    """google_auth 内 db_manager 替身：建号路径断言 + 免真库。"""

    def __init__(self, existing=None):
        self._users = {}
        if existing:
            self._users[existing["username"]] = existing
        self.added = None
        self.last_upr_args = None

    def get_user(self, username):
        return self._users.get(username)

    def add_user(self, **kwargs):
        self.added = kwargs
        self._users[kwargs["username"]] = {
            "username": kwargs["username"],
            "name": kwargs.get("name"),
            "status": kwargs.get("status"),
            "external_credentials": kwargs.get("external_credentials"),
            "avatar_resource_id": None,
        }
        return True

    def update_user(self, user_id, **kwargs):
        return True

    def add_user_project_role(self, *args, **kwargs):
        self.last_upr_args = args
        return True

    def get_all_roles(self):
        return [
            {"id": "role_prod_user_1234", "name": "普通用户", "role_type": "project"},
            {"id": "user", "name": "用户", "role_type": "system"},
        ]


def _patch_lookup(monkeypatch, by_sub=None, by_email=None):
    from app.core import google_auth
    monkeypatch.setattr(
        google_auth.IdentityService, "get_user_by_google_sub", staticmethod(lambda s: by_sub)
    )
    monkeypatch.setattr(
        google_auth.IdentityService, "get_user_by_email", staticmethod(lambda e: by_email)
    )


_CLAIMS = {"sub": _SUB, "email": "tester@example.com", "email_verified": True, "name": "Tester", "picture": "https://lh3.example/a.png"}


def test_login_sync_auto_provisions_new_user(monkeypatch):
    from app.core import google_auth
    monkeypatch.setattr(google_auth, "verify_google_id_token", lambda c: _CLAIMS)
    _patch_lookup(monkeypatch)  # 两级查找都未命中
    fake_db = _FakeDb()
    monkeypatch.setattr(google_auth, "db_manager", fake_db)

    result = google_auth.google_login_sync("credential")

    assert result["username"].startswith("google_")
    assert result["name"] == "Tester"
    assert result["access_token"]
    assert fake_db.added is not None
    assert fake_db.added["external_credentials"]["google"]["sub"] == _SUB
    assert fake_db.added["status"] == "active"
    # 默认角色走运行时解析（普通用户），不能再写死 role_e9351224
    assert fake_db.last_upr_args is not None
    assert fake_db.last_upr_args[3] == "role_prod_user_1234"


def test_resolve_default_role_prefers_plain_user(monkeypatch):
    from app.core import google_auth

    class _Roles:
        def get_all_roles(self):
            return [
                {"id": "role_random_a", "name": "项目经理", "role_type": "project"},
                {"id": "role_random_b", "name": "普通用户", "role_type": "project"},
                {"id": "user", "name": "用户", "role_type": "system"},
            ]

    monkeypatch.setattr(google_auth, "db_manager", _Roles())
    assert google_auth.resolve_default_role_id() == "role_random_b"


def test_resolve_default_role_falls_back_to_system_user(monkeypatch):
    from app.core import google_auth

    class _Roles:
        def get_all_roles(self):
            return [{"id": "role_x", "name": "项目经理", "role_type": "project"}]

    monkeypatch.setattr(google_auth, "db_manager", _Roles())
    assert google_auth.resolve_default_role_id() == "user"


def test_resolve_default_role_handles_db_error(monkeypatch):
    from app.core import google_auth

    class _Broken:
        def get_all_roles(self):
            raise RuntimeError("db down")

    monkeypatch.setattr(google_auth, "db_manager", _Broken())
    # 解析失败不抛异常，退回系统角色 user（后续插入若再失败由外层 catch 记日志）
    assert google_auth.resolve_default_role_id() == "user"


def test_login_sync_matches_bound_sub(monkeypatch):
    from app.core import google_auth
    monkeypatch.setattr(google_auth, "verify_google_id_token", lambda c: _CLAIMS)
    bound = {"username": "google_bound", "name": "已绑定", "status": "active", "external_credentials": {}}
    _patch_lookup(monkeypatch, by_sub=bound)
    fake_db = _FakeDb()
    monkeypatch.setattr(google_auth, "db_manager", fake_db)

    result = google_auth.google_login_sync("credential")

    assert result["username"] == "google_bound"
    assert fake_db.added is None  # 命中存量用户，不再建号


def test_login_sync_email_match_requires_email_verified(monkeypatch):
    from app.core import google_auth
    claims = dict(_CLAIMS, email_verified=False)
    monkeypatch.setattr(google_auth, "verify_google_id_token", lambda c: claims)
    called = {"email": False}

    def _by_email(e):
        called["email"] = True
        return None

    monkeypatch.setattr(google_auth.IdentityService, "get_user_by_google_sub", staticmethod(lambda s: None))
    monkeypatch.setattr(google_auth.IdentityService, "get_user_by_email", staticmethod(_by_email))
    fake_db = _FakeDb()
    monkeypatch.setattr(google_auth, "db_manager", fake_db)

    google_auth.google_login_sync("credential")
    assert called["email"] is False  # 未验证邮箱不做关联，防撞库


def test_login_sync_inactive_user_rejected(monkeypatch):
    from app.core import google_auth
    monkeypatch.setattr(google_auth, "verify_google_id_token", lambda c: _CLAIMS)
    inactive = {"username": "google_bound", "name": "停用", "status": "inactive", "external_credentials": {}}
    _patch_lookup(monkeypatch, by_sub=inactive)
    monkeypatch.setattr(google_auth, "db_manager", _FakeDb())

    with pytest.raises(google_auth.GoogleAuthError) as exc:
        google_auth.google_login_sync("credential")
    assert exc.value.status_code == 403
