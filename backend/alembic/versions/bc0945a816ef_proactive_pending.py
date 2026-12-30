"""Persist a coalesced pending discussion per ticket."""
from alembic import op
import sqlalchemy as sa

revision = "bc0945a816ef"
down_revision = "f2b613e4a95c"
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table("task_proactive_pending"):
        return
    op.create_table(
        "task_proactive_pending",
        sa.Column("task_id", sa.BigInteger(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("comment_ids", sa.JSON(), nullable=False),
        sa.Column("ready_at", sa.BigInteger(), nullable=False, index=True),
        sa.Column("failures", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("task_proactive_pending")
