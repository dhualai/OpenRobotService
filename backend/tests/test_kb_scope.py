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


def test_both_kb_departments_allowed_in_strict_mode(monkeypatch):
    """组织架构调整后新旧两个「智能规划研究院」部门 ID 都要放行。"""
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    assert kb_scope.DEFAULT_KB_DEPT_IDS == (
        "34555bff-3321-4628-9a21-31d3beb5a0d0",
        "26c24e4f-c44a-4e60-9d9f-1419b1df2da6",
    )
    for dept_id in kb_scope.DEFAULT_KB_DEPT_IDS:
        assert is_kb_viewer({"name": "同事", "username": "c", "department_id": dept_id})


def test_dept_ids_env_accepts_multiple_values():
    assert kb_scope._parse_dept_ids(" dept-a, dept-b;dept-c ") == ("dept-a", "dept-b", "dept-c")
    assert kb_scope._parse_dept_ids("") == kb_scope.DEFAULT_KB_DEPT_IDS


def test_strict_mode_uses_configured_dept_ids(monkeypatch):
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    monkeypatch.setattr(kb_scope, "KB_DEPT_IDS", ("dept-new",))
    assert is_kb_viewer({"name": "同事", "username": "c", "department_id": "dept-new"})
    assert not is_kb_viewer({"name": "旧同事", "username": "o", "department_id": "34555bff-3321-4628-9a21-31d3beb5a0d0"})


def test_open_mode_allows_logged_in_user(monkeypatch):
    monkeypatch.setenv("KB_PERMISSION_MODE", "open")
    assert is_kb_viewer({"name": "路人", "username": "bob"})
