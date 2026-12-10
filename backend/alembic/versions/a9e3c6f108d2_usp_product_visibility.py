"""Add the nullable USP product visibility override without changing existing users."""

from alembic import op
import sqlalchemy as sa


revision = 'a9e3c6f108d2'
down_revision = 'f4c27d91a8b0'
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if 'usp_product_visible' not in {column['name'] for column in inspector.get_columns('users')}:
        op.add_column('users', sa.Column('usp_product_visible', sa.Boolean(), nullable=True))


def downgrade():
    return None
