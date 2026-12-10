"""Add nullable member configuration to the existing USP settings table.

This revision no longer creates or backfills usp_versions. Deployments use the
existing additive schema gate; an explicitly run downgrade retains the column
and data so that code rollback remains compatible with the two original tables.
"""

from alembic import op
import sqlalchemy as sa


revision = "d6e9b2c47a10"
down_revision = "c2f8a7d04193"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    tables = inspector.get_table_names()
    if "usp_versions" in tables:
        raise RuntimeError("usp_versions exists from the retired merge migration; reconcile its data with usp_version_settings before proceeding")
    if "usp_version_settings" not in tables:
        raise RuntimeError("usp_version_settings is missing; establish the existing USP schema before adding member configuration")
    if "members" not in {column["name"] for column in inspector.get_columns("usp_version_settings")}:
        op.add_column("usp_version_settings", sa.Column("members", sa.JSON(none_as_null=True), nullable=True))


def downgrade():
    return None
