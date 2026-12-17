"""Explicit ORS-only copy and optional verified cleanup; dry-run by default."""

import argparse
import json
from pathlib import Path

from sqlalchemy import Boolean, Column, JSON, MetaData, String, Table, create_engine, delete, func, inspect, select, text
from sqlalchemy.engine import URL


def target_table():
    return Table("ors_version_settings", MetaData(),
        Column("version_id", String(100), primary_key=True),
        Column("members", JSON(none_as_null=True), nullable=True),
        Column("version_meta", JSON(none_as_null=True), nullable=True),
        Column("document_ids", JSON, nullable=False),
        Column("members_configured", Boolean, nullable=False, server_default="0"),
        Column("updated_by", String(64), nullable=False))


def migrate(connection, *, execute=False, cleanup_legacy=False):
    inspector = inspect(connection)
    target = target_table()
    if not inspector.has_table("usp_version_settings"):
        raise RuntimeError("USP 原表不存在，请先核对数据库")
    source = Table("usp_version_settings", MetaData(), autoload_with=connection)
    if not set(target.c.keys()).issubset(source.c.keys()):
        raise RuntimeError("USP 原表配置列不完整，请先核对已有 schema")
    if inspector.has_table(target.name):
        columns = {column["name"]: column for column in inspector.get_columns(target.name)}
        if not set(target.c.keys()).issubset(columns) or (getattr(columns.get("version_id", {}).get("type"), "length", 0) or 0) < 100:
            raise RuntimeError("ORS 表结构不符合要求，请人工核对列和版本号长度")
    exists = inspector.has_table(target.name)
    if execute and not exists:
        target.create(connection)
    source_query = select(source).where(func.lower(source.c.version_id).startswith("ors:"))
    target_query = select(target)
    legacy = list(connection.execute(source_query.with_for_update() if execute else source_query).mappings())
    stored = {row["version_id"].casefold(): dict(row) for row in connection.execute(target_query.with_for_update() if execute else target_query).mappings()} if exists or execute else {}
    missing = []
    for row in legacy:
        values = {name: row[name] for name in target.c.keys()}
        current = stored.get(row["version_id"].casefold())
        if current is not None and current != values:
            raise RuntimeError(f"ORS 版本数据冲突，拒绝覆盖或清理：{row['version_id']}")
        if current is None:
            missing.append(values)
    result = {"legacy": len(legacy), "to_copy": len(missing), "copied": 0, "removed": 0, "create_table": not exists}
    if not execute:
        return result
    if missing:
        connection.execute(target.insert(), missing)
        result["copied"] = len(missing)
    verified = {row["version_id"]: dict(row) for row in connection.execute(select(target)).mappings()}
    for row in legacy:
        if verified.get(row["version_id"]) != {name: row[name] for name in target.c.keys()}:
            raise RuntimeError("ORS 数据复制校验失败，拒绝清理")
    if cleanup_legacy and legacy:
        result["removed"] = connection.execute(delete(source).where(source.c.version_id.in_([row["version_id"] for row in legacy]))).rowcount
    return result


def main():
    from schema_sync import resolve_db_config

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=str(Path(__file__).parents[1] / ".env"))
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--cleanup-legacy", action="store_true")
    args = parser.parse_args()
    config = resolve_db_config(args.env_file)
    engine = create_engine(URL.create("mysql+pymysql", username=config["user"], password=config["password"], host=config["host"], port=config["port"], database=config["database"], query={"charset": "utf8mb4"}))
    try:
        with engine.connect() as connection:
            acquired = False
            try:
                if args.execute:
                    acquired = connection.scalar(text("SELECT GET_LOCK('ors_version_migration', 15)")) == 1
                    if not acquired:
                        raise RuntimeError("无法取得迁移锁，请稍后重试")
                    connection.commit()
                result = migrate(connection, execute=args.execute, cleanup_legacy=args.cleanup_legacy)
                if args.execute:
                    connection.commit()
                else:
                    connection.rollback()
                print(json.dumps({"execute": args.execute, **result}, ensure_ascii=False))
            finally:
                connection.rollback()
                if acquired:
                    connection.execute(text("SELECT RELEASE_LOCK('ors_version_migration')"))
    except Exception as error:
        print(f"迁移失败（{type(error).__name__}），请核对结构及数据；未自动覆盖冲突数据或删除表。")
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
