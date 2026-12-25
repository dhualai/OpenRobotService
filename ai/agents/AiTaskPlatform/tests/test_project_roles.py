"""项目主数据角色：与讨论区 @ 置顶同源，不走现场档案。"""

import sys

from ai.agents.AiTaskPlatform.contexts.contexts import format_project_roles


def _current_db_module():
    """取当前生效的 ai.core.database 模块对象，patch 必须落在它上面。

    test_report._preload_database_module 会把 sys.modules["ai.core.database"]
    换成手工重载的副本且不恢复；format_project_roles 函数体内是
    from ai.core.database import（命中 sys.modules 当前条目）。monkeypatch 的
    字符串目标走 getattr 属性链，命中的是 ai.core 真包上的旧对象——双实例撕裂，
    patch 不生效（0904 全量回归同款坑，见 ai/tests/test_vehicle_mode.py 头部注释）。
    sys.modules.get 与 from-import 命中同一实例，两种收集顺序下都稳。
    """
    mod = sys.modules.get("ai.core.database")
    if mod is None:
        import ai.core.database as mod
    return mod


def test_empty_project_id_returns_empty():
    assert format_project_roles("") == ""
    assert format_project_roles("   ") == ""


def test_role_route_requires_explicit_semantic_decision():
    from ai.agents.AiTaskPlatform.capabilities.core.router import Router
    assert Router._parse('{"intent":"project_role","confidence":0.95}')["intent"] == "project_role"
    assert Router._parse('{"intent":"general","confidence":0.95}')["intent"] == "general"


def test_format_project_roles_uses_contact_person(monkeypatch):
    class _Row:
        contact_person = "李金喜"
        project_contact = ""
        contact_person_id = ""
        project_manager = "张三"
        project_manager_id = ""
        sales = "何乐伟"
        pre_sales = ""
        field_engineer = ""

    class _Q:
        def filter(self, *_a, **_k):
            return self

        def first(self):
            return _Row()

    class _Db:
        def query(self, *_a, **_k):
            return _Q()

        def close(self):
            return None

    monkeypatch.setattr(_current_db_module(), "SessionLocal", lambda: _Db())
    text = format_project_roles("P001")
    assert "项目主数据角色" in text
    assert "项目对接人: 李金喜" in text
    assert "项目经理: 张三" in text
    assert "销售: 何乐伟" in text


def test_format_project_roles_resolves_contact_person_id(monkeypatch):
    class _Project:
        contact_person = ""
        project_contact = ""
        contact_person_id = "u-ljx"
        project_manager = ""
        project_manager_id = ""
        sales = ""
        pre_sales = ""
        field_engineer = ""

    class _User:
        id = "u-ljx"
        username = "lijinxi"
        name = "李金喜"

    class _Q:
        def __init__(self, model):
            self._model = model

        def filter(self, *_a, **_k):
            return self

        def first(self):
            name = getattr(self._model, "__name__", "")
            if name == "User":
                return _User()
            return _Project()

    class _Db:
        def query(self, model, *_a, **_k):
            return _Q(model)

        def close(self):
            return None

    monkeypatch.setattr(_current_db_module(), "SessionLocal", lambda: _Db())
    text = format_project_roles("P001")
    assert "项目对接人: 李金喜" in text
