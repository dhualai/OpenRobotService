"""Add nullable USP version scheduling and knowledge Release references."""

from alembic import op
import sqlalchemy as sa


revision = "f4c27d91a8b0"
down_revision = "d6e9b2c47a10"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    if "usp_versions" in inspector.get_table_names():
        raise RuntimeError("usp_versions exists; reconcile the retired table before adding USP scheduling")
    if "usp_version_settings" not in inspector.get_table_names():
        raise RuntimeError("usp_version_settings is missing")
    if "version_meta" not in {column["name"] for column in inspector.get_columns("usp_version_settings")}:
        op.add_column("usp_version_settings", sa.Column("version_meta", sa.JSON(none_as_null=True), nullable=True))


def downgrade():
    return None
