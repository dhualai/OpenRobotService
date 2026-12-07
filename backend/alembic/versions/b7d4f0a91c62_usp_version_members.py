"""USP version participants."""

from alembic import op
import sqlalchemy as sa


revision = "b7d4f0a91c62"
down_revision = "a3f7c21b9e04"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "usp_version_members",
        sa.Column("version_id", sa.String(100), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("version_id", "role", "user_id"),
    )


def downgrade():
    op.drop_table("usp_version_members")
