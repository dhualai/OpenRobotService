"""网页登录的账户名只查 external_credentials。命中的那一行就是这个账户。"""
import pytest

from app.core.security import get_password_hash
from app.services.identity_service import choose_usp_login_user


def test_one_credential_row_is_the_account():
    wechat = {"username": "wechat_oD5oY3RNsD", "id": "wx"}
    assert choose_usp_login_user([wechat], "luohao")["username"] == "wechat_oD5oY3RNsD"


def test_duplicate_credential_rows_keep_the_username_that_matches():
    plain = {"username": "wuyanqing", "id": "user_plain"}
    wechat = {"username": "wechat_oD5oY3Zu0l", "id": "wx"}
    chosen = choose_usp_login_user([wechat, plain], "wuyanqing")
    assert chosen["username"] == "wuyanqing"


def test_choose_empty():
    assert choose_usp_login_user([]) is None


def test_several_credential_rows_without_exact_username_use_the_wechat_row():
    first = {"username": "wechat_aaa", "id": "a"}
    second = {"username": "other", "id": "b"}
    chosen = choose_usp_login_user([second, first], "luohao")
    assert chosen["username"] == "wechat_aaa"


class _Db:
    def __init__(self, by_usp, by_name):
        self._by_usp = by_usp
        self._by_name = by_name

    def get_user_by_usp_username(self, name):
        return self._by_usp(name)

    def get_user(self, name):
        return self._by_name(name)


def _patch_tokens(monkeypatch, mod):
    monkeypatch.setattr(mod, "create_access_token", lambda data, expires_delta=None: data["sub"])
    monkeypatch.setattr(mod, "create_refresh_token", lambda data: "refresh-" + data["sub"])


def test_login_checks_live_usp_hash_and_skips_stale_copy(monkeypatch):
    from app.core import auth_service as mod

    usp_hash = get_password_hash("live-usp")
    wechat = {
        "username": "wechat_abc",
        "name": "罗昊",
        "password_hash": get_password_hash("random-wechat-secret"),
        "external_credentials": {"usp": {"username": "luohao", "password": usp_hash}},
    }
    def _no_fallback(name):
        raise AssertionError("fell through")

    monkeypatch.setattr(mod, "db_manager", _Db(lambda name: wechat if name == "luohao" else None, _no_fallback))
    _patch_tokens(monkeypatch, mod)

    ok = mod.AuthService.login("luohao", "live-usp")
    assert ok["access_token"] == "wechat_abc"

    with pytest.raises(mod.AuthServiceError) as exc:
        mod.AuthService.login("luohao", "stale-copy")
    assert exc.value.status_code == 401


def test_login_without_usp_uses_username_hash(monkeypatch):
    from app.core import auth_service as mod

    admin = {"username": "admin", "name": "管理员", "password_hash": get_password_hash("admin-pass")}
    monkeypatch.setattr(
        mod,
        "db_manager",
        _Db(lambda name: None, lambda name: admin if name == "admin" else None),
    )
    _patch_tokens(monkeypatch, mod)

    ok = mod.AuthService.login("admin", "admin-pass")
    assert ok["access_token"] == "admin"
