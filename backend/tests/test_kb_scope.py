"""知识库可见范围：超级名单 / 部门 / 测试环境放开（1203）。

硬要求：胡健楠、风味茄子是用户本人，知识库相关功能必须永远全权限，
不受部门与生产/测试环境影响。
"""
from app.modules.admin.api import kb_scope
from app.modules.admin.api.kb_scope import is_kb_superuser, is_kb_viewer

SUPER = {"name": "风味茄子", "username": "fengweiquzi", "department_id": "other-dept"}


def test_superuser_identities():
    assert is_kb_superuser(SUPER)
    assert is_kb_superuser({"name": "胡健楠", "username": "hujn"})
    assert not is_kb_superuser({"name": "路人", "username": "bob"})


def test_superuser_viewer_even_in_strict_mode(monkeypatch):
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    assert is_kb_viewer(SUPER)


def test_regular_user_rejected_in_strict_mode(monkeypatch):
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    assert not is_kb_viewer({"name": "路人", "username": "bob", "department_id": "x"})


def test_department_member_allowed_in_strict_mode(monkeypatch):
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    assert is_kb_viewer({"name": "同事", "username": "c",
                         "department_id": kb_scope.KB_DEPT_ID})


def test_open_mode_allows_logged_in_user(monkeypatch):
    monkeypatch.setenv("KB_PERMISSION_MODE", "open")
    assert is_kb_viewer({"name": "路人", "username": "bob"})
