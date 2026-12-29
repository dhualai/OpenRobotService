"""Preserve first submissions for the learning leaderboard."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME


revision = "f2b613e4a95c"
down_revision = "d84a23be91fc"
branch_labels = None
depends_on = None


def upgrade():
    if "first_answered_at" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("learning_answers")}:
        op.add_column("learning_answers", sa.Column(
            "first_answered_at", sa.DateTime().with_variant(DATETIME(fsp=6), "mysql", "mariadb"), nullable=True,
        ))


def downgrade():
    op.drop_column("learning_answers", "first_answered_at")
