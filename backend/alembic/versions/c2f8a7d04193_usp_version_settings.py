"""Persist calendar-version document selections and member configuration state."""

from alembic import op
import sqlalchemy as sa


revision = "c2f8a7d04193"
down_revision = "b7d4f0a91c62"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "usp_version_settings",
        sa.Column("version_id", sa.String(100), nullable=False),
        sa.Column("document_ids", sa.JSON(), nullable=False),
        sa.Column("members_configured", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_by", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("version_id"),
    )


def downgrade():
    op.drop_table("usp_version_settings")
