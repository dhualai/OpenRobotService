from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.infra import schema
from app.settings import Settings


def _settings(**kwargs):
    base = {
        "database_url": "mysql+pymysql://u:p@127.0.0.1:3306/kb_test?charset=utf8mb4",
        "session_secret": "s" * 16,
        "topo_content_key": "k" * 32,
    }
    base.update(kwargs)
    return Settings(**base)


def test_auto_migrate_defaults_to_off(monkeypatch):
    monkeypatch.delenv("AUTO_MIGRATE", raising=False)
    assert _settings().auto_migrate is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1", True), ("true", True), ("on", True), ("0", False), ("false", False)],
)
def test_auto_migrate_explicit_switch(monkeypatch, raw, expected):
    monkeypatch.setenv("AUTO_MIGRATE", raw)
    assert _settings().auto_migrate is expected


def test_ensure_schema_default_never_runs_migration(monkeypatch):
    monkeypatch.setattr(
        schema, "schema_state",
        lambda engine: ("0018_draft_comments", "0018_draft_comments", "ok"),
    )
    monkeypatch.setattr(
        schema, "apply_schema",
        lambda engine: pytest.fail("默认关闭时不应执行迁移"),
    )
    monkeypatch.setattr(
        schema, "Base",
        SimpleNamespace(
            metadata=SimpleNamespace(
                create_all=lambda engine: pytest.fail("默认关闭时不应执行 create_all")
            )
        ),
    )
    schema.ensure_schema(object())


def test_ensure_schema_refuses_when_db_behind(monkeypatch):
    monkeypatch.setattr(
        schema, "schema_state",
        lambda engine: ("0017_visit_log", "0018_draft_comments", "behind"),
    )
    monkeypatch.setattr(
        schema, "apply_schema",
        lambda engine: pytest.fail("库落后时不应自动迁移"),
    )
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        schema.ensure_schema(object())


def test_ensure_schema_refuses_when_db_uninitialized(monkeypatch):
    monkeypatch.setattr(
        schema, "schema_state",
        lambda engine: (None, "0018_draft_comments", "behind"),
    )
    with pytest.raises(RuntimeError, match="未初始化"):
        schema.ensure_schema(object())


def test_ensure_schema_warns_when_db_ahead(monkeypatch, caplog):
    monkeypatch.setattr(
        schema, "schema_state",
        lambda engine: ("0018_draft_comments", "0017_visit_log", "ahead"),
    )
    with caplog.at_level("WARNING", logger="topo.schema"):
        schema.ensure_schema(object())
    assert "领先" in caplog.text


def test_ensure_schema_explicit_auto_migrate_calls_upgrade(monkeypatch):
    calls = []
    monkeypatch.setattr(
        schema, "schema_state",
        lambda engine: pytest.fail("显式开启自动迁移时不需要只读比对"),
    )
    monkeypatch.setattr(schema, "apply_schema", lambda engine: calls.append(engine))
    engine = object()
    schema.ensure_schema(engine, auto_migrate=True)
    assert calls == [engine]


def test_ensure_schema_auto_migrate_falls_back_to_create_all(monkeypatch):
    monkeypatch.setattr(
        schema, "apply_schema",
        lambda engine: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    recorded = []
    fake_base = SimpleNamespace(
        metadata=SimpleNamespace(create_all=lambda engine: recorded.append(engine))
    )
    monkeypatch.setattr(schema, "Base", fake_base)
    engine = object()
    schema.ensure_schema(engine, auto_migrate=True)
    assert recorded == [engine]
