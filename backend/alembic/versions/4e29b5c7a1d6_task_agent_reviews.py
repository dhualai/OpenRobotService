"""Add manual TaskAgent reviews."""

from alembic import op
import sqlalchemy as sa


revision = "4e29b5c7a1d6"
down_revision = "a9e3c6f108d2"
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table("task_agent_reviews"):
        return
    op.create_table(
        "task_agent_reviews",
        sa.Column("comment_id", sa.BigInteger(), nullable=False),
        sa.Column("outcome", sa.String(24), nullable=False),
        sa.Column("evidence", sa.String(1000), nullable=False),
        sa.Column("reviewer_id", sa.String(64), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("comment_id"),
        sa.ForeignKeyConstraint(["comment_id"], ["task_comments.id"], ondelete="CASCADE"),
    )


def downgrade():
    op.drop_table("task_agent_reviews")
