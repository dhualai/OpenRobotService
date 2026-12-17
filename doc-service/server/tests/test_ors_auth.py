"""账号统一通道（app/services/ors_auth.py）的单测。

这组用例**不需要 Postgres**：只覆盖权限码匹配、角色映射，以及
``verify_ors_token`` 对摇人吧响应的各种失败处理（httpx.get 被打桩）。

注意：conftest 为了跑带库的用例会把 ``verify_ors_token`` 换成 fake，
本文件用 autouse fixture 先恢复真实实现，保证测的是真代码。
"""

from __future__ import annotations

import pytest

from app.services import ors_auth
from app.services.ors_auth import OrsUser


@pytest.fixture(autouse=True)
def _restore_real_verify(monkeypatch):
    real = getattr(ors_auth, "_real_verify_ors_token", None)
    if real is not None:
        monkeypatch.setattr(ors_auth, "verify_ors_token", real)
    yield


# ---------- 权限码段匹配（星号在用户串侧） ----------

@pytest.mark.parametrize(
    "user_perm,required,expected",
    [
        ("frontend:kb:write", "frontend:kb:write", True),
        ("frontend:kb:read", "frontend:kb:write", False),
        ("frontend:kb:manage", "frontend:kb:write", False),
        ("frontend:kb:*", "frontend:kb:write", True),
        ("frontend:*:write", "frontend:kb:write", True),
        ("*", "frontend:kb:write", False),  # 段数不同；通配直达在 _perm_matches_any 层
        ("frontend:kb", "frontend:kb:write", False),  # 段数不同
        ("backend:kb:write", "frontend:kb:write", False),
        ("admin", "frontend:kb:write", False),
        ("", "frontend:kb:write", False),
    ],
)
def test_perm_matches(user_perm, required, expected):
    assert ors_auth._perm_matches(user_perm, required) is expected


# ---------- 角色映射 ----------

@pytest.mark.parametrize(
    "perms,expected",
    [
        (("admin",), "admin"),
        (("*",), "admin"),
        # 超级管理员的 kb:admin 码不升成文档管理员
        (("frontend:kb:admin",), "guest"),
        (("frontend:kb:write",), "engineer"),
        # 通配含 write，角色是工程师；不再因为同时含 admin 升成管理员
        (("frontend:kb:*",), "engineer"),
        (("backend:project:all",), "guest"),
        ((), "guest"),
    ],
)
def test_role_for(perms, expected):
    assert ors_auth.role_for(perms) == expected


def test_admin_and_kb_flags():
    assert ors_auth.is_ors_admin(("admin",)) is True
    assert ors_auth.is_ors_admin(("frontend:kb:write",)) is False
    assert ors_auth.has_kb_write(("frontend:kb:write",)) is True
    assert ors_auth.has_kb_write(("frontend:kb:read",)) is False
    assert ors_auth.has_kb_write(()) is False


def test_perm_matches_any_wildcard_and_empty():
    # 单独的 "*" 权限直达（与摇人吧 hasPermission 一致）
    assert ors_auth._perm_matches_any(("*",), "frontend:kb:write") is True
    assert ors_auth.has_kb_write(("*",)) is True
    assert ors_auth.is_ors_admin(("*",)) is True
    assert ors_auth._perm_matches_any((), "frontend:kb:write") is False


# ---------- 提权：只读账号获得写权限码后升级（A 方案不降级） ----------


def test_upgrade_readonly_to_engineer(db):
    """guest + frontend:kb:write → engineer，已有只读授权保持 read，不升成整产品写。"""
    from app.infra.models import Grant, User

    db.add(User(username="ro", password_hash="", role="guest"))
    for product in ("usp", "ors"):
        db.add(Grant(username="ro", product=product, kind="product_all", resource_id="", perm="read"))
    db.commit()

    ors_auth.provision(db, OrsUser("ro", "RO", ("frontend:kb:write",)))
    db.commit()

    assert db.get(User, "ro").role == "engineer"
    perms = {
        g.product: g.perm
        for g in db.query(Grant).filter(Grant.username == "ro").all()
    }
    assert perms == {"usp": "read", "ors": "read"}


def test_readonly_without_write_permission_stays_guest(db):
    """guest + 没有写权限码 → 保持 guest（不误提权）。"""
    from app.infra.models import Grant, User

    db.add(User(username="ro2", password_hash="", role="guest"))
    db.add(Grant(username="ro2", product="usp", kind="product_all", resource_id="", perm="read"))
    db.commit()

    ors_auth.provision(db, OrsUser("ro2", "RO2", ("backend:project:all",)))
    db.commit()

    assert db.get(User, "ro2").role == "guest"
    perm = db.query(Grant).filter(Grant.username == "ro2").one().perm
    assert perm == "read"


def test_engineer_not_downgraded(db):
    """A 方案：已有可写角色即便当前没有写权限码也不降级。"""
    from app.infra.models import Grant, User

    db.add(User(username="eng2", password_hash="", role="engineer"))
    db.add(Grant(username="eng2", product="usp", kind="product_all", resource_id="", perm="write"))
    db.commit()

    ors_auth.provision(db, OrsUser("eng2", "E", ("backend:project:all",)))
    db.commit()

    assert db.get(User, "eng2").role == "engineer"
    assert db.query(Grant).filter(Grant.username == "eng2").one().perm == "write"


def test_upgrade_engineer_does_not_add_write(db):
    """guest 升为 engineer 时不补建写授权，缺的产品授权也不补。"""
    from app.infra.models import Grant, User

    db.add(User(username="ro3", password_hash="", role="guest"))
    db.add(Grant(username="ro3", product="usp", kind="product_all", resource_id="", perm="read"))
    db.commit()

    ors_auth.provision(db, OrsUser("ro3", "RO3", ("frontend:kb:write",)))
    db.commit()

    assert db.get(User, "ro3").role == "engineer"
    perms = {
        g.product: g.perm
        for g in db.query(Grant).filter(Grant.username == "ro3").all()
    }
    assert perms == {"usp": "read"}


def test_kb_admin_does_not_promote_existing_engineer(db):
    """超级管理员的 frontend:kb:admin 不把已有 engineer 提成文档管理员。"""
    from app.infra.models import Grant, User

    db.add(User(username="su", password_hash="", role="engineer"))
    for product in ("usp", "ors"):
        db.add(Grant(username="su", product=product, kind="product_all", resource_id="", perm="write"))
    db.commit()

    ors_auth.provision(db, OrsUser("su", "SU", ("frontend:kb:write", "frontend:kb:admin")))
    db.commit()

    assert db.get(User, "su").role == "engineer"
    perms = {
        g.product: g.perm
        for g in db.query(Grant).filter(Grant.username == "su").all()
    }
    assert perms == {"usp": "write", "ors": "write"}


def test_new_engineer_has_no_write_grant(db):
    """新的工程师加入两个产品，但不带任何模块写授权。"""
    from app.infra.models import Grant, User, UserProduct

    ors_auth.provision(db, OrsUser("neo", "Neo", ("frontend:kb:write",)))
    db.commit()

    assert db.get(User, "neo").role == "engineer"
    assert db.query(Grant).filter(Grant.username == "neo").count() == 0
    products = {
        row.product
        for row in db.query(UserProduct).filter(UserProduct.username == "neo").all()
    }
    assert products == {"usp", "ors"}


def test_new_super_admin_is_guest_without_write(db):
    """只有 frontend:kb:admin 的新用户是只读访客，不是文档管理员。"""
    from app.infra.models import Grant, User

    ors_auth.provision(db, OrsUser("sa", "SA", ("frontend:kb:admin",)))
    db.commit()

    assert db.get(User, "sa").role == "guest"
    perms = {
        g.product: g.perm
        for g in db.query(Grant).filter(Grant.username == "sa").all()
    }
    assert perms == {"usp": "read", "ors": "read"}


def test_new_ors_admin_account_still_doc_admin(db):
    """摇人吧 admin 账号第一次进入仍是文档管理员，并带整产品写授权。"""
    from app.infra.models import Grant, User

    ors_auth.provision(db, OrsUser("admin", "管理员", ("admin",)))
    db.commit()

    assert db.get(User, "admin").role == "admin"
    perms = {
        g.product: g.perm
        for g in db.query(Grant).filter(Grant.username == "admin").all()
    }
    assert perms == {"usp": "write", "ors": "write"}


def test_allocate_unique_name_starts_at_two():
    """第一个保持原名，从 2 往下排，不出现张三1。"""
    from app.services.names import allocate_unique_name

    assert allocate_unique_name("张三", set()) == "张三"
    assert allocate_unique_name(" 张三 ", {"张三"}) == "张三2"
    assert allocate_unique_name("张三", {"张三", "张三2"}) == "张三3"
    assert allocate_unique_name("  ", {"张三"}) == ""


def test_provision_suffixes_only_display_name(db):
    """后来的人显示名递增，USP 账户名保持不变，已经写上的同名也不改。"""
    from app.infra.models import User

    db.add(User(username="uniq_zhang_a", password_hash="", role="engineer", display_name="张三"))
    db.add(User(username="uniq_zhang_b", password_hash="", role="guest", display_name="张三"))
    db.commit()

    ors_auth.provision(db, OrsUser("uniq_zhang_a", "张三", ("frontend:kb:write",)))
    ors_auth.provision(db, OrsUser("uniq_zhang_c", "张三", ("frontend:kb:write",)))
    ors_auth.provision(db, OrsUser("uniq_zhang_d", "张三", ("frontend:kb:write",)))
    db.commit()

    assert db.get(User, "uniq_zhang_a").display_name == "张三"
    assert db.get(User, "uniq_zhang_b").display_name == "张三"
    assert db.get(User, "uniq_zhang_c").username == "uniq_zhang_c"
    assert db.get(User, "uniq_zhang_c").display_name == "张三2"
    assert db.get(User, "uniq_zhang_d").display_name == "张三3"


def test_provision_blank_name_skips_self_and_directory(db):
    """补空白显示名时，自己目录里的姓名不算占用；别人已经显示这个名字才递增。"""
    from app.infra.models import User

    db.add(User(username="donghualai", password_hash="", role="engineer"))
    db.commit()

    ors_auth.provision(db, OrsUser("donghualai", "董华来", ("frontend:kb:write",)))
    ors_auth.provision(db, OrsUser("uniq_dong_2", "董华来", ("frontend:kb:write",)))
    db.commit()

    assert db.get(User, "donghualai").username == "donghualai"
    assert db.get(User, "donghualai").display_name == "董华来"
    assert db.get(User, "uniq_dong_2").username == "uniq_dong_2"
    assert db.get(User, "uniq_dong_2").display_name == "董华来2"


def test_admin_not_downgraded_without_kb_admin(db):
    """已是 admin 的账号即使本次没有 kb:admin 码也不降级。"""
    from app.infra.models import User

    db.add(User(username="su2", password_hash="", role="admin"))
    db.commit()
    ors_auth.provision(db, OrsUser("su2", "SU2", ("frontend:kb:write",)))
    db.commit()
    assert db.get(User, "su2").role == "admin"


# ---------- verify_ors_token：对摇人吧响应的容错 ----------

class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def test_verify_uses_usp_username(monkeypatch):
    """微信登录名换成文档账户名：用 USP 用户名对旧数据，密码掩码不当成账户名。"""
    payload = {
        "username": "wechat_oD5oY3RNsD",
        "name": "罗昊",
        "permissions": ["frontend:kb:write"],
        "external_credentials": {"usp": {"username": "luohao", "password": "-"}},
    }
    monkeypatch.setattr(ors_auth.httpx, "get", lambda url, **kw: _Resp(200, payload))
    u = ors_auth.verify_ors_token("tok")
    assert u == OrsUser("luohao", "罗昊", ("frontend:kb:write",))


def test_verify_without_usp_username_keeps_ors_username(monkeypatch):
    payload = {
        "username": "admin",
        "name": "管理员",
        "permissions": ["admin"],
        "external_credentials": {"usp": {"password": "-"}},
    }
    monkeypatch.setattr(ors_auth.httpx, "get", lambda url, **kw: _Resp(200, payload))
    u = ors_auth.verify_ors_token("tok")
    assert u is not None and u.username == "admin"


def test_verify_ok(monkeypatch):
    captured = {}

    def _get(url, **kw):
        captured["url"] = url
        captured.update(kw)
        return _Resp(200, {"username": "zhangsan", "name": "张三", "permissions": ["frontend:kb:write"]})

    monkeypatch.setattr(ors_auth.httpx, "get", _get)
    u = ors_auth.verify_ors_token("tok")
    assert u == OrsUser("zhangsan", "张三", ("frontend:kb:write",))
    assert captured["url"].endswith("/api/auth/me")
    assert captured["headers"]["Authorization"] == "Bearer tok"
    assert captured["timeout"] == ors_auth._VERIFY_TIMEOUT


@pytest.mark.parametrize("status", [401, 403, 500, 502])
def test_verify_non_200_returns_none(monkeypatch, status):
    monkeypatch.setattr(ors_auth.httpx, "get", lambda url, **kw: _Resp(status, {"detail": "x"}))
    assert ors_auth.verify_ors_token("tok") is None


def test_verify_network_error_returns_none(monkeypatch):
    def _boom(url, **kw):
        raise OSError("connection refused")

    monkeypatch.setattr(ors_auth.httpx, "get", _boom)
    assert ors_auth.verify_ors_token("tok") is None


def test_verify_bad_json_returns_none(monkeypatch):
    monkeypatch.setattr(ors_auth.httpx, "get", lambda url, **kw: _Resp(200, None))
    assert ors_auth.verify_ors_token("tok") is None


def test_verify_non_dict_payload_returns_none(monkeypatch):
    monkeypatch.setattr(ors_auth.httpx, "get", lambda url, **kw: _Resp(200, ["not", "a", "dict"]))
    assert ors_auth.verify_ors_token("tok") is None


def test_verify_missing_username_returns_none(monkeypatch):
    monkeypatch.setattr(ors_auth.httpx, "get", lambda url, **kw: _Resp(200, {"username": "  ", "permissions": []}))
    assert ors_auth.verify_ors_token("tok") is None


def test_verify_permissions_not_list(monkeypatch):
    monkeypatch.setattr(
        ors_auth.httpx,
        "get",
        lambda url, **kw: _Resp(200, {"username": "u1", "permissions": "oops"}),
    )
    u = ors_auth.verify_ors_token("tok")
    assert u is not None and u.permissions == ()


def test_verify_empty_token_short_circuits(monkeypatch):
    def _boom(url, **kw):  # 空 token 不应发起请求
        raise AssertionError("should not call httpx")

    monkeypatch.setattr(ors_auth.httpx, "get", _boom)
    assert ors_auth.verify_ors_token("") is None
    assert ors_auth.verify_ors_token(None) is None


# ---------- principal_from_ors：Bearer 解析 ----------

def test_principal_from_ors_bad_bearer(monkeypatch):
    def _boom(url, **kw):
        raise AssertionError("should not call httpx")

    monkeypatch.setattr(ors_auth.httpx, "get", _boom)
    assert ors_auth.principal_from_ors(None, None) is None
    assert ors_auth.principal_from_ors(None, "Basic xyz") is None
    assert ors_auth.principal_from_ors(None, "Bearer ") is None
