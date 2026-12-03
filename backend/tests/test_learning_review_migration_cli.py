import pytest
from sqlalchemy import create_engine

from backend.scripts.migrate_learning_reviews import install_safety_guards


@pytest.mark.parametrize("apply", [False, True])
def test_cli_never_creates_tables_during_import_or_migration(apply):
    engine = create_engine("sqlite://")
    install_safety_guards([engine], apply=apply)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1
        with pytest.raises(RuntimeError, match="DDL"):
            connection.exec_driver_sql("CREATE TABLE forbidden (id INTEGER)")
    engine.dispose()


def test_preview_blocks_writes_but_apply_allows_migration_updates():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE revisions (id INTEGER)")
    install_safety_guards([engine], apply=False)
    with engine.begin() as connection:
        with pytest.raises(RuntimeError, match="预演"):
            connection.exec_driver_sql("INSERT INTO revisions VALUES (1)")
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM revisions").scalar_one() == 0
    engine.dispose()

    writable = create_engine("sqlite://")
    with writable.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE revisions (id INTEGER)")
    install_safety_guards([writable], apply=True)
    with writable.begin() as connection:
        connection.exec_driver_sql("INSERT INTO revisions VALUES (1)")
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM revisions").scalar_one() == 1
    writable.dispose()
