import importlib.util
from pathlib import Path
import runpy

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Boolean, Column, JSON, MetaData, String, Table, create_engine, inspect, select
from sqlalchemy.dialects import mysql


MIGRATION_PATH = Path(__file__).parents[1] / "alembic" / "versions" / "d6e9b2c47a10_merge_usp_versions.py"


@pytest.fixture
def migration_db():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    settings = Table("usp_version_settings", metadata,
        Column("version_id", String(100), primary_key=True),
        Column("document_ids", JSON, nullable=False),
        Column("members_configured", Boolean, nullable=False),
        Column("updated_by", String(64), nullable=False))
    members = Table("usp_version_members", metadata,
        Column("version_id", String(100), primary_key=True),
        Column("role", String(16), primary_key=True),
        Column("user_id", String(64), primary_key=True),
        Column("updated_by", String(64), nullable=False))
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(settings.insert(), [
            {"version_id": "v2.11.1", "document_ids": ["req-keep"], "members_configured": True, "updated_by": "doc-editor"},
            {"version_id": "2.11.3", "document_ids": [], "members_configured": True, "updated_by": "clear-editor"},
        ])
        connection.execute(members.insert(), [
            {"version_id": "2.11.1", "role": "研发", "user_id": "u1", "updated_by": "member-editor"},
            {"version_id": "release-legacy", "role": "负责人", "user_id": "deleted-user", "updated_by": "legacy-editor"},
        ])
        yield connection, settings, members
    engine.dispose()


def run_migration(connection, direction, path=MIGRATION_PATH):
    spec = importlib.util.spec_from_file_location("usp_version_settings_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, direction)()


def test_upgrade_only_adds_nullable_members_without_new_tables_or_bulk_backfill(migration_db):
    connection, settings, members = migration_db
    original_settings = connection.execute(select(settings)).mappings().all()
    original_members = connection.execute(select(members)).mappings().all()
    run_migration(connection, "upgrade")
    assert set(inspect(connection).get_table_names()) == {"usp_version_settings", "usp_version_members"}
    columns = {column["name"]: column for column in inspect(connection).get_columns("usp_version_settings")}
    assert columns["members"]["nullable"] is True
    assert connection.execute(select(settings)).mappings().all() == original_settings
    assert connection.execute(select(members)).mappings().all() == original_members
    extended = Table("usp_version_settings", MetaData(), autoload_with=connection)
    assert connection.execute(select(extended.c.members)).scalars().all() == [None, None]
    run_migration(connection, "upgrade")
    assert connection.execute(select(settings)).mappings().all() == original_settings


def test_existing_schema_gate_reports_members_as_an_automatic_additive_column():
    from app.models.usp_version import UspVersion

    sync = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "schema_sync.py"))
    metadata = MetaData()
    UspVersion.__table__.to_metadata(metadata)
    expected = sync["build_expected"](metadata, mysql.dialect())
    actual = {"usp_version_settings": {"columns": {
        "version_id": {"type": "varchar(100)"},
        "document_ids": {"type": "json"},
        "members_configured": {"type": "bool"},
        "updated_by": {"type": "varchar(64)"},
    }, "indexes": {}}}
    result = sync["diff_structure"](expected, actual)
    assert {(item["table"], item["column"], item["classification"]) for item in result["missing_columns"]} == {("usp_version_settings", "members", "AUTOMATIC"), ("usp_version_settings", "version_meta", "AUTOMATIC")}


def test_schedule_migration_is_additive_idempotent_and_preserves_data_on_downgrade(migration_db):
    connection, settings, members = migration_db
    original = connection.execute(select(settings)).mappings().all()
    path = MIGRATION_PATH.with_name("f4c27d91a8b0_usp_version_schedule.py")
    run_migration(connection, "upgrade", path)
    run_migration(connection, "upgrade", path)
    extended = Table("usp_version_settings", MetaData(), autoload_with=connection)
    assert extended.c.version_meta.nullable is True
    connection.execute(extended.update().where(extended.c.version_id == "2.11.3").values(version_meta={"origin": "manual"}))
    run_migration(connection, "downgrade", path)
    assert connection.execute(select(extended.c.version_meta).where(extended.c.version_id == "2.11.3")).scalar_one() == {"origin": "manual"}
    assert connection.execute(select(settings)).mappings().all() == original
    assert set(inspect(connection).get_table_names()) == {"usp_version_settings", "usp_version_members"}


def test_downgrade_preserves_tables_and_latest_aggregate_data(migration_db):
    connection, settings, members = migration_db
    run_migration(connection, "upgrade")
    extended = Table("usp_version_settings", MetaData(), autoload_with=connection)
    connection.execute(extended.update().where(extended.c.version_id == "2.11.3").values(
        members=[{"role": "测试", "user_id": "u2", "updated_by": "latest-editor"}],
        document_ids=["req-latest"], updated_by="latest-editor"))
    original_settings = connection.execute(select(extended)).mappings().all()
    original_members = connection.execute(select(members)).mappings().all()
    run_migration(connection, "downgrade")
    assert set(inspect(connection).get_table_names()) == {"usp_version_settings", "usp_version_members"}
    assert connection.execute(select(extended)).mappings().all() == original_settings
    assert connection.execute(select(members)).mappings().all() == original_members


def test_previously_created_usp_versions_requires_manual_reconciliation(migration_db):
    connection, settings, members = migration_db
    Table("usp_versions", MetaData(), Column("version_id", String(100), primary_key=True)).create(connection)
    original_settings = connection.execute(select(settings)).mappings().all()
    with pytest.raises(RuntimeError, match="usp_versions"):
        run_migration(connection, "upgrade")
    assert connection.execute(select(settings)).mappings().all() == original_settings
    assert "members" not in {column["name"] for column in inspect(connection).get_columns("usp_version_settings")}


def test_additive_migration_requires_existing_settings_instead_of_creating_empty_tables():
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            with pytest.raises(RuntimeError, match="usp_version_settings"):
                run_migration(connection, "upgrade")
            assert inspect(connection).get_table_names() == []
    finally:
        engine.dispose()


@pytest.mark.parametrize("members_column_exists", [False, True])
def test_deployment_gate_blocks_retired_merge_table_before_code_upload(members_column_exists):
    sync = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "schema_sync.py"))
    expected = {"usp_version_settings": {"columns": {"members": {
        "ddl": "members JSON", "type": "json", "classification": "AUTOMATIC", "reason": "",
    }}, "indexes": {}}}
    actual = {
        "usp_version_settings": {"columns": {"members": {"type": "json"}} if members_column_exists else {}, "indexes": {}},
        "usp_versions": {"columns": {"version_id": {"type": "varchar(100)"}}, "indexes": {}},
    }
    with pytest.raises(RuntimeError, match="usp_versions"):
        sync["diff_structure"](expected, actual)
