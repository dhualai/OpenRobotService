import importlib.util
import runpy
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, select

from app.models.usp_version import UspVersion
from app.models.ors_version import OrsVersion


SCRIPT = Path(__file__).parents[1] / "scripts" / "migrate_ors_versions.py"


def migration():
    spec = importlib.util.spec_from_file_location("migrate_ors_versions", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_one_ors_table_and_unchanged_internal_identity():
    assert OrsVersion.__tablename__ == "ors_version_settings"
    assert set(OrsVersion.__table__.columns.keys()) == set(UspVersion.__table__.columns.keys())
    assert OrsVersion.version_id.type.length == 100
    assert [name for name in OrsVersion.metadata.tables if name.startswith("ors_version")] == ["ors_version_settings"]


def test_missing_ors_table_blocks_schema_gate_instead_of_silently_passing():
    gate = runpy.run_path(str(SCRIPT.with_name("schema_sync.py")))
    with pytest.raises(RuntimeError, match="ors_version_settings is missing"):
        gate["diff_structure"]({"ors_version_settings": {"columns": {}}}, {})


def test_migration_dry_run_copy_idempotency_and_explicit_cleanup():
    engine = create_engine("sqlite://")
    UspVersion.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(UspVersion.__table__.insert(), [
            {"version_id": "ors:1.1.2", "document_ids": ["ors-doc"], "members": [{"role": "研发", "user_id": "u1"}], "version_meta": {"product": "ors", "release_state": {"head": "existing-history"}}, "updated_by": "editor"},
            {"version_id": "2.11.0", "document_ids": ["usp-doc"], "members": [], "version_meta": {}, "updated_by": "usp-editor"},
        ])
        assert migration().migrate(connection)["legacy"] == 1
        assert not inspect(connection).has_table("ors_version_settings")
        assert migration().migrate(connection, execute=True)["copied"] == 1
        assert migration().migrate(connection, execute=True)["copied"] == 0
        assert connection.execute(select(OrsVersion.__table__.c.version_meta)).scalar_one()["release_state"]["head"] == "existing-history"
        assert migration().migrate(connection, execute=True, cleanup_legacy=True)["removed"] == 1
        assert connection.execute(select(UspVersion.__table__.c.version_id)).scalars().all() == ["2.11.0"]
        assert migration().migrate(connection, execute=True, cleanup_legacy=True)["removed"] == 0
    engine.dispose()


def test_migration_refuses_to_overwrite_or_remove_conflicting_data():
    engine = create_engine("sqlite://")
    UspVersion.__table__.create(engine)
    OrsVersion.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(UspVersion.__table__.insert(), {"version_id": "ors:1.1.2", "document_ids": ["old"], "updated_by": "editor"})
        connection.execute(OrsVersion.__table__.insert(), {"version_id": "ors:1.1.2", "document_ids": ["new"], "updated_by": "editor"})
        with pytest.raises(RuntimeError, match="冲突"):
            migration().migrate(connection, execute=True, cleanup_legacy=True)
        assert connection.execute(select(UspVersion.__table__.c.document_ids)).scalar_one() == ["old"]
        assert connection.execute(select(OrsVersion.__table__.c.document_ids)).scalar_one() == ["new"]
    engine.dispose()
