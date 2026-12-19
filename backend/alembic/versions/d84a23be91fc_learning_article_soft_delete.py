"""Track soft-deleted learning articles."""

from alembic import op
import sqlalchemy as sa


revision = "d84a23be91fc"
down_revision = "e7a1b3c5d9f1"
branch_labels = None
depends_on = None


def upgrade():
    if "deleted_at" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("learning_articles")}:
        op.add_column("learning_articles", sa.Column("deleted_at", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("learning_articles", "deleted_at")
