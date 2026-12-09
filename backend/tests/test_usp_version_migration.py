import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Boolean, Column, JSON, MetaData, String, Table, create_engine, inspect, select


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
            {"version_id": "2.11.1", "document_ids": ["req-2", "req-1"], "members_configured": True, "updated_by": "doc-editor"},
            {"version_id": "v2.11.3", "document_ids": [], "members_configured": True, "updated_by": "clear-editor"},
        ])
        connection.execute(members.insert(), [
            {"version_id": "2.11.1", "role": "研发", "user_id": "u1", "updated_by": "member-editor"},
            {"version_id": "2.11.1", "role": "测试", "user_id": "u1", "updated_by": "another-editor"},
            {"version_id": "release-legacy", "role": "负责人", "user_id": "deleted-user", "updated_by": "legacy-editor"},
        ])
        yield connection, settings, members
    engine.dispose()


def run_migration(connection, direction):
    spec = importlib.util.spec_from_file_location("usp_version_merge_migration", MIGRATION_PATH)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, direction)()


def test_merge_preserves_all_versions_members_editors_and_clear_markers(migration_db):
    connection, settings, members = migration_db
    original_settings = connection.execute(select(settings)).mappings().all()
    original_members = connection.execute(select(members)).mappings().all()
    run_migration(connection, "upgrade")
    versions = Table("usp_versions", MetaData(), autoload_with=connection)
    rows = {row["version_id"]: row for row in connection.execute(select(versions)).mappings()}
    assert set(rows) == {"2.11.1", "2.11.3", "release-legacy"}
    assert rows["2.11.1"]["document_ids"] == ["req-2", "req-1"]
    assert rows["2.11.1"]["updated_by"] == "doc-editor"
    assert sorted(rows["2.11.1"]["members"], key=lambda member: member["updated_by"]) == [
        {"role": "测试", "user_id": "u1", "updated_by": "another-editor"},
        {"role": "研发", "user_id": "u1", "updated_by": "member-editor"},
    ]
    assert rows["2.11.3"]["members"] == []
    assert rows["2.11.3"]["members_configured"] is True
    assert rows["release-legacy"]["members"][0]["user_id"] == "deleted-user"
    assert connection.execute(select(settings)).mappings().all() == original_settings
    assert connection.execute(select(members)).mappings().all() == original_members
    run_migration(connection, "upgrade")
    assert len(connection.execute(select(versions)).all()) == 3


def test_merge_never_overwrites_conflicting_preexisting_target(migration_db):
    connection, _, _ = migration_db
    run_migration(connection, "upgrade")
    versions = Table("usp_versions", MetaData(), autoload_with=connection)
    connection.execute(versions.update().where(versions.c.version_id == "2.11.1").values(document_ids=["do-not-overwrite"]))
    with pytest.raises(RuntimeError, match="2.11.1"):
        run_migration(connection, "upgrade")
    assert connection.execute(select(versions.c.document_ids).where(versions.c.version_id == "2.11.1")).scalar_one() == ["do-not-overwrite"]


def test_downgrade_restores_latest_edits_and_renames_not_stale_backups(migration_db):
    connection, settings, members = migration_db
    run_migration(connection, "upgrade")
    versions = Table("usp_versions", MetaData(), autoload_with=connection)
    connection.execute(versions.update().where(versions.c.version_id == "2.11.1").values(
        version_id="2.11.4", document_ids=["req-new"], members=[], members_configured=True, updated_by="latest-editor"))
    run_migration(connection, "downgrade")
    assert "usp_versions" not in inspect(connection).get_table_names()
    restored = {row["version_id"]: row for row in connection.execute(select(settings)).mappings()}
    assert "2.11.1" not in restored
    assert restored["2.11.4"]["document_ids"] == ["req-new"]
    assert restored["2.11.4"]["members_configured"] is True
    assert restored["2.11.4"]["updated_by"] == "latest-editor"
    assert {row.version_id for row in connection.execute(select(members))} == {"release-legacy"}


def test_member_only_canonical_key_inherits_real_alias_documents_through_rename_and_rollback(migration_db):
    from sqlalchemy.orm import Session
    from app.modules.admin.api.usp import VersionRename, rename_version

    connection, settings, members = migration_db
    connection.execute(settings.delete())
    connection.execute(members.delete())
    connection.execute(settings.insert(), {"version_id": "v2.11.1", "document_ids": ["req-keep"], "members_configured": True, "updated_by": "doc-editor"})
    connection.execute(members.insert(), {"version_id": "2.11.1", "role": "研发", "user_id": "u1", "updated_by": "member-editor"})
    Table("users", MetaData(), Column("id", String(64), primary_key=True), Column("name", String(128)), Column("username", String(64))).create(connection)
    run_migration(connection, "upgrade")
    versions = Table("usp_versions", MetaData(), autoload_with=connection)
    row = connection.execute(select(versions).where(versions.c.version_id == "2.11.1")).mappings().one()
    assert row["document_ids"] == ["req-keep"]
    assert row["members"][0]["user_id"] == "u1"
    with Session(connection) as session:
        response = rename_version("2.11.1", VersionRename(version_id="2.11.3"), db=session, actor={"id": "editor", "permissions": ["admin"]})
        assert response["version_id"] == "2.11.3"
    run_migration(connection, "downgrade")
    row = connection.execute(select(settings).where(settings.c.version_id == "2.11.3")).mappings().one()
    assert row["document_ids"] == ["req-keep"]
    assert connection.execute(select(members.c.user_id).where(members.c.version_id == "2.11.3")).scalars().all() == ["u1"]


@pytest.mark.parametrize("conflict", ["documents", "members"])
def test_conflicting_aliases_stop_migration_without_overwriting_sources(migration_db, conflict):
    connection, settings, members = migration_db
    connection.execute(settings.delete())
    connection.execute(members.delete())
    connection.execute(settings.insert(), [
        {"version_id": "v2.11.1", "document_ids": ["req-1"], "members_configured": True, "updated_by": "first-editor"},
        {"version_id": "02.011.01", "document_ids": ["req-2"] if conflict == "documents" else ["req-1"], "members_configured": True, "updated_by": "second-editor"},
    ])
    if conflict == "members":
        connection.execute(members.insert(), {"version_id": "v2.11.1", "role": "研发", "user_id": "u1", "updated_by": "first-editor"})
    original = connection.execute(select(settings)).mappings().all()
    with pytest.raises(RuntimeError, match="2.11.1"):
        run_migration(connection, "upgrade")
    assert connection.execute(select(settings)).mappings().all() == original
    versions = Table("usp_versions", MetaData(), autoload_with=connection)
    assert connection.execute(select(versions)).all() == []


def test_canonical_clear_takes_precedence_over_old_alias_members_and_documents(migration_db):
    connection, settings, members = migration_db
    connection.execute(settings.insert(), {"version_id": "v2.11.1", "document_ids": ["req-outdated"], "members_configured": True, "updated_by": "outdated"})
    connection.execute(members.insert(), {"version_id": "v2.11.3", "role": "研发", "user_id": "u1", "updated_by": "outdated"})
    connection.execute(settings.insert(), {"version_id": "2.11.3", "document_ids": [], "members_configured": True, "updated_by": "clear-editor"})
    run_migration(connection, "upgrade")
    versions = Table("usp_versions", MetaData(), autoload_with=connection)
    rows = {row["version_id"]: row for row in connection.execute(select(versions)).mappings()}
    assert rows["2.11.1"]["document_ids"] == ["req-2", "req-1"]
    assert rows["2.11.3"]["members"] == []
    assert rows["2.11.3"]["members_configured"] is True


def test_rerunning_import_after_rename_cannot_resurrect_old_version_from_backup(migration_db):
    connection, _, _ = migration_db
    run_migration(connection, "upgrade")
    versions = Table("usp_versions", MetaData(), autoload_with=connection)
    connection.execute(versions.update().where(versions.c.version_id == "2.11.1").values(version_id="2.11.4"))
    with pytest.raises(RuntimeError, match="renamed|changed"):
        run_migration(connection, "upgrade")
    assert set(connection.execute(select(versions.c.version_id)).scalars()) == {"2.11.4", "2.11.3", "release-legacy"}
