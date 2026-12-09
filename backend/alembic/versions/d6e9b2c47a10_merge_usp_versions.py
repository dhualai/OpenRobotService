"""Consolidate USP configuration; retain the two source tables as rollout backups."""

from alembic import op
from calendar import monthrange
import re
import sqlalchemy as sa


revision = "d6e9b2c47a10"
down_revision = "c2f8a7d04193"
branch_labels = None
depends_on = None


def canonical_id(version_id):
    match = re.fullmatch(r"[vV]?([0-9]+)\.([0-9]+)\.([0-9]+)", version_id)
    if match:
        year, month, week = (int(part) for part in match.groups())
        if month < 12 and week <= (monthrange(2024 + year, month + 1)[1] - 1) // 7:
            return f"{year}.{month}.{week}"
    return version_id


def merge_sources(settings_rows, member_rows):
    settings_by_id = {row["version_id"]: dict(row) for row in settings_rows}
    members_by_id = {}
    for row in member_rows:
        members_by_id.setdefault(row["version_id"], []).append({"role": row["role"], "user_id": row["user_id"], "updated_by": row["updated_by"]})
    groups = {}
    for source_id in sorted(settings_by_id.keys() | members_by_id.keys()):
        groups.setdefault(canonical_id(source_id), []).append(source_id)
    merged = {}
    for version_id, source_ids in groups.items():
        document_sources = [settings_by_id[source_id] for source_id in source_ids if source_id in settings_by_id]
        if version_id in settings_by_id:
            document_sources = [settings_by_id[version_id]]
        if document_sources and any(row["document_ids"] != document_sources[0]["document_ids"] for row in document_sources):
            raise RuntimeError(f"Conflicting USP document aliases for {version_id}; resolve before migration")
        member_sources = [source_id for source_id in source_ids if members_by_id.get(source_id) or settings_by_id.get(source_id, {}).get("members_configured")]
        if version_id in member_sources:
            member_sources = [version_id]
        binding_sets = [{(member["role"], member["user_id"]) for member in members_by_id.get(source_id, [])} for source_id in member_sources]
        if binding_sets and any(bindings != binding_sets[0] for bindings in binding_sets):
            raise RuntimeError(f"Conflicting USP member aliases for {version_id}; resolve before migration")
        document_source = document_sources[0] if document_sources else None
        member_source = member_sources[0] if member_sources else None
        bindings = members_by_id.get(member_source, [])
        updated_by = document_source["updated_by"] if document_source else bindings[0]["updated_by"]
        merged[version_id] = {
            "version_id": version_id,
            "members": bindings,
            "document_ids": document_source["document_ids"] if document_source else [],
            "members_configured": bool(bindings) or bool(member_source and settings_by_id.get(member_source, {}).get("members_configured")),
            "updated_by": updated_by,
        }
    return merged


def upgrade():
    connection = op.get_bind()
    if "usp_versions" not in sa.inspect(connection).get_table_names():
        op.create_table(
            "usp_versions",
            sa.Column("version_id", sa.String(100), nullable=False),
            sa.Column("members", sa.JSON(), nullable=False),
            sa.Column("document_ids", sa.JSON(), nullable=False),
            sa.Column("members_configured", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("updated_by", sa.String(64), nullable=False),
            sa.PrimaryKeyConstraint("version_id"),
        )
    metadata = sa.MetaData()
    settings = sa.Table("usp_version_settings", metadata, autoload_with=connection)
    members = sa.Table("usp_version_members", metadata, autoload_with=connection)
    versions = sa.Table("usp_versions", metadata, autoload_with=connection)
    settings_rows = connection.execute(sa.select(settings)).mappings().all()
    member_rows = connection.execute(sa.select(members).order_by(members.c.version_id, members.c.role, members.c.user_id)).mappings().all()
    merged = merge_sources(settings_rows, member_rows)
    existing = {row["version_id"]: dict(row) for row in connection.execute(sa.select(versions)).mappings()}
    if merged.keys() - existing.keys() and existing.keys() - merged.keys():
        raise RuntimeError("USP versions may have been renamed or changed after rollout; stale backups must not be reimported")
    for version_id, row in merged.items():
        if version_id in existing and existing[version_id] != row:
            raise RuntimeError(f"USP migration conflict for {version_id}; existing configuration was not overwritten")
    pending = [row for version_id, row in merged.items() if version_id not in existing]
    if pending:
        connection.execute(versions.insert(), pending)
    migrated = {row["version_id"]: dict(row) for row in connection.execute(sa.select(versions)).mappings()}
    if any(migrated.get(version_id) != row for version_id, row in merged.items()):
        raise RuntimeError("USP migration verification failed; source tables were retained")


def downgrade():
    connection = op.get_bind()
    metadata = sa.MetaData()
    versions = sa.Table("usp_versions", metadata, autoload_with=connection)
    settings = sa.Table("usp_version_settings", metadata, autoload_with=connection)
    members = sa.Table("usp_version_members", metadata, autoload_with=connection)
    rows = connection.execute(sa.select(versions)).mappings().all()
    settings_rows = [{"version_id": row["version_id"], "document_ids": row["document_ids"], "members_configured": row["members_configured"], "updated_by": row["updated_by"]} for row in rows]
    member_rows = [{"version_id": row["version_id"], "role": member["role"], "user_id": member["user_id"], "updated_by": member["updated_by"]} for row in rows for member in row["members"]]
    connection.execute(members.delete())
    connection.execute(settings.delete())
    if settings_rows:
        connection.execute(settings.insert(), settings_rows)
    if member_rows:
        connection.execute(members.insert(), member_rows)
    restored_settings = {row["version_id"]: dict(row) for row in connection.execute(sa.select(settings)).mappings()}
    restored_members = sorted((dict(row) for row in connection.execute(sa.select(members)).mappings()), key=lambda row: (row["version_id"], row["role"], row["user_id"]))
    if restored_settings != {row["version_id"]: row for row in settings_rows} or restored_members != sorted(member_rows, key=lambda row: (row["version_id"], row["role"], row["user_id"])):
        raise RuntimeError("USP rollback verification failed; single-table data was retained")
    op.drop_table("usp_versions")
