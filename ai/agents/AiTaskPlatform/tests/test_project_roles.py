"""项目主数据角色：与讨论区 @ 置顶同源，不走现场档案。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai.agents.AiTaskPlatform.contexts.contexts import format_project_roles
from ai.core import database


def test_empty_project_id_returns_empty():
    assert format_project_roles("") == ""
    assert format_project_roles("   ") == ""


def test_role_route_requires_explicit_semantic_decision():
    from ai.agents.AiTaskPlatform.capabilities.core.router import Router

    assert Router._parse('{"intent":"project_role","confidence":0.95}')["intent"] == "project_role"
    assert Router._parse('{"intent":"general","confidence":0.95}')["intent"] == "general"


@pytest.mark.parametrize("use_id", [False, True], ids=["contact-name", "contact-id"])
def test_project_roles_resolve_contact(monkeypatch, use_id):
    project = SimpleNamespace(
        contact_person="" if use_id else "李金喜",
        contact_person_id="u-ljx" if use_id else "",
        project_manager="" if use_id else "张三",
        sales="" if use_id else "何乐伟",
    )
    user = SimpleNamespace(id="u-ljx", username="lijinxi", name="李金喜")
    session = MagicMock()

    def query(model):
        result = MagicMock()
        result.filter.return_value.first.return_value = user if model is database.User else project
        return result

    session.query.side_effect = query
    monkeypatch.setattr(database, "SessionLocal", lambda: session)
    text = format_project_roles("P001")
    assert "项目主数据角色" in text
    assert "项目对接人: 李金喜" in text
    if not use_id:
        assert "项目经理: 张三" in text
        assert "销售: 何乐伟" in text
    session.close.assert_called_once()
