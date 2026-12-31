"""USP Release phase 1, additive only.

Apply this revision manually ahead of backend rollout. Verify all nine tables
on the target MySQL schema. No existing rows are rewritten. Existing handoffs
keep their legacy input until the next real entry. Leave tables on rollback.
"""
from alembic import op
import sqlalchemy as sa

revision = "d950e1a301bc"
down_revision = "a9e3c6f108d2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('usp_release_delivery_scope',
        sa.Column('scope_id', sa.String(length=32), nullable=False),
        sa.Column('version_key', sa.String(length=32), nullable=False),
        sa.Column('version_id', sa.String(length=100), nullable=False),
        sa.Column('handoff_id', sa.String(length=32), nullable=False),
        sa.Column('task_id', sa.BigInteger(), nullable=False),
        sa.Column('phase_round', sa.Integer(), nullable=False),
        sa.Column('source_digest', sa.String(length=64), nullable=False),
        sa.Column('frozen_at', sa.DateTime(), nullable=False),
        sa.Column('invalidated_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('scope_id'),
        sa.UniqueConstraint('version_key', 'handoff_id', name='uq_release_entry')
    )
    op.create_table('usp_release_delivery_source',
        sa.Column('scope_id', sa.String(length=32), nullable=False),
        sa.Column('task_id', sa.BigInteger(), nullable=False),
        sa.Column('source_type', sa.String(length=32), nullable=False),
        sa.Column('original_status', sa.String(length=32), nullable=False),
        sa.Column('reason', sa.String(length=32), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint('scope_id', 'task_id')
    )
    op.create_table('usp_release_analysis',
        sa.Column('analysis_id', sa.String(length=32), nullable=False),
        sa.Column('analysis_revision', sa.Integer(), nullable=False),
        sa.Column('scope_id', sa.String(length=32), nullable=False),
        sa.Column('version_key', sa.String(length=32), nullable=False),
        sa.Column('handoff_id', sa.String(length=32), nullable=False),
        sa.Column('source_digest', sa.String(length=64), nullable=False),
        sa.Column('baseline_revision', sa.String(length=64), nullable=False),
        sa.Column('baseline', sa.JSON(), nullable=False),
        sa.Column('prompt_version', sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint('analysis_id', 'analysis_revision')
    )
    op.create_table('usp_release_analysis_item',
        sa.Column('analysis_id', sa.String(length=32), nullable=False),
        sa.Column('analysis_revision', sa.Integer(), nullable=False),
        sa.Column('item_id', sa.String(length=64), nullable=False),
        sa.Column('classification', sa.String(length=32), nullable=False),
        sa.Column('source_ids', sa.JSON(), nullable=False),
        sa.Column('attribution', sa.JSON(), nullable=False),
        sa.Column('manual_revision', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('analysis_id', 'analysis_revision', 'item_id')
    )
    op.create_table('usp_release_publication',
        sa.Column('publication_id', sa.String(length=32), nullable=False),
        sa.Column('version_key', sa.String(length=32), nullable=False),
        sa.Column('version_id', sa.String(length=100), nullable=False),
        sa.Column('seq', sa.BigInteger(), nullable=False),
        sa.Column('request_id', sa.String(length=64), nullable=False),
        sa.Column('scope_id', sa.String(length=32), nullable=False),
        sa.Column('analysis_id', sa.String(length=32), nullable=False),
        sa.Column('analysis_revision', sa.Integer(), nullable=False),
        sa.Column('editions', sa.JSON(), nullable=False),
        sa.Column('validation', sa.JSON(), nullable=False),
        sa.Column('published_by', sa.String(length=100), nullable=False),
        sa.Column('published_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('publication_id'),
        sa.UniqueConstraint('version_key', 'request_id', name='uq_release_request'),
        sa.UniqueConstraint('version_key', 'seq', name='uq_release_seq')
    )
    op.create_table('usp_release_reconcile_job',
        sa.Column('publication_id', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('lease_token', sa.String(length=32), nullable=True),
        sa.Column('lease_until', sa.DateTime(), nullable=True),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('retry_at', sa.DateTime(), nullable=True),
        sa.Column('error_kind', sa.String(length=64), nullable=True),
        sa.Column('progress', sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint('publication_id')
    )
    op.create_table('usp_release_decision_log',
        sa.Column('publication_id', sa.String(length=32), nullable=False),
        sa.Column('item_id', sa.String(length=64), nullable=False),
        sa.Column('decision_rev', sa.Integer(), nullable=False),
        sa.Column('prior_assignment', sa.JSON(), nullable=False),
        sa.Column('target_assignment', sa.JSON(), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('reason', sa.String(length=500), nullable=False),
        sa.Column('operator', sa.String(length=100), nullable=False),
        sa.Column('result', sa.String(length=32), nullable=False),
        sa.Column('decided_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('publication_id', 'item_id', 'decision_rev')
    )
    op.create_table('usp_release_active_change',
        sa.Column('version_key', sa.String(length=32), nullable=False),
        sa.Column('item_id', sa.String(length=64), nullable=False),
        sa.Column('change_id', sa.String(length=64), nullable=False),
        sa.Column('publication_id', sa.String(length=32), nullable=False),
        sa.Column('decision_rev', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('version_key', 'item_id')
    )
    op.create_table('usp_release_item_result',
        sa.Column('publication_id', sa.String(length=32), nullable=False),
        sa.Column('item_id', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('decision_rev', sa.Integer(), nullable=True),
        sa.Column('error_kind', sa.String(length=64), nullable=True),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('publication_id', 'item_id')
    )


def downgrade():
    raise RuntimeError("Release evidence must be retained. Roll back the application only.")
