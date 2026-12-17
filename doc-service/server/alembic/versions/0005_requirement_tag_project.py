"""backfill requirement tag: pjm creator → project, else product"""

from alembic import op
from sqlalchemy import inspect, text

revision = "0005_requirement_tag_project"
down_revision = "0004_requirement_priority_p0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "kb_requirements" not in tables or "kb_users" not in tables:
        return
    if bind.dialect.name == "mysql":
        bind.execute(
            text(
                "UPDATE kb_requirements r "
                "JOIN kb_users u ON r.created_by = u.username AND u.role = 'pjm' "
                "SET r.tag = 'project' "
                "WHERE r.tag IS NULL OR TRIM(r.tag) = ''"
            )
        )
        bind.execute(
            text(
                "UPDATE kb_requirements SET tag = 'product' "
                "WHERE tag IS NULL OR TRIM(tag) = ''"
            )
        )
        return
    bind.execute(
        text(
            "UPDATE kb_requirements r SET tag = 'project' "
            "FROM kb_users u "
            "WHERE r.created_by = u.username AND u.role = 'pjm' "
            "AND (r.tag IS NULL OR btrim(r.tag) = '')"
        )
    )
    bind.execute(
        text(
            "UPDATE kb_requirements SET tag = 'product' "
            "WHERE tag IS NULL OR btrim(tag) = ''"
        )
    )


def downgrade() -> None:
    return
