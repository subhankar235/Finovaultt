"""Add renewal requests, alert occurrences, and notification read state.

Creates tables for tracking FDR renewal requests (institution submission through
AICTE approval/rejection), alert occurrence tracking for duplicate prevention
per maturity cycle, and per-user notification read state.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = '0036_renewal_alerts_notifications'
down_revision = '0035_google_user_identities'
branch_labels = None
depends_on = None


def _indexes_exist(table_name: str) -> set:
    conn = op.get_bind()
    inspector = inspect(conn)
    try:
        return {idx['name'] for idx in inspector.get_indexes(table_name)}
    except Exception:
        return set()


def _tables_exist() -> set:
    conn = op.get_bind()
    inspector = inspect(conn)
    try:
        return set(inspector.get_table_names())
    except Exception:
        return set()


def upgrade() -> None:
    existing = _tables_exist()

    # --- renewal_requests: institution renewal requests with full lifecycle ---
    if 'renewal_requests' not in existing:
        op.create_table(
            'renewal_requests',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('original_fdr_id', sa.Integer(), nullable=False),
            sa.Column('replacement_fdr_id', sa.Integer(), nullable=True),
            sa.Column('requested_by', sa.Integer(), nullable=False),
            sa.Column('status', sa.String(length=32), nullable=False,
                      server_default='submitted'),
            sa.Column('new_fdr_number', sa.String(length=50), nullable=False),
            sa.Column('bank_name', sa.String(length=100), nullable=False),
            sa.Column('branch', sa.String(length=100), nullable=True),
            sa.Column('amount', sa.Numeric(14, 2), nullable=False),
            sa.Column('issue_date', sa.Date(), nullable=False),
            sa.Column('maturity_date', sa.Date(), nullable=False),
            sa.Column('holder', sa.String(length=255), nullable=True),
            sa.Column('reason', sa.Text(), nullable=True),
            sa.Column('reviewed_by', sa.Integer(), nullable=True),
            sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('remarks', sa.Text(), nullable=True),
            sa.Column('idempotency_key', sa.String(length=255), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False,
                      onupdate=sa.func.now()),
            sa.ForeignKeyConstraint(['original_fdr_id'], ['fdrs.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['replacement_fdr_id'], ['fdrs.id'],
                                    ondelete='SET NULL'),
            sa.ForeignKeyConstraint(['requested_by'], ['users.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['reviewed_by'], ['users.id'], ondelete='SET NULL'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('idempotency_key', name='uq_renewal_idempotency'),
        )
        op.create_index('ix_renewal_requests_original_fdr',
                        'renewal_requests', ['original_fdr_id'])
        op.create_index('ix_renewal_requests_replacement_fdr',
                        'renewal_requests', ['replacement_fdr_id'])
        op.create_index('ix_renewal_requests_status',
                        'renewal_requests', ['status'])
        op.create_index('ix_renewal_requests_requested_by',
                        'renewal_requests', ['requested_by'])

    # --- fdr_alert_occurrences: track alerts per maturity cycle for dedup ---
    if 'fdr_alert_occurrences' not in existing:
        op.create_table(
            'fdr_alert_occurrences',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('fdr_id', sa.Integer(), nullable=False),
            sa.Column('stage', sa.String(length=16), nullable=False),
            sa.Column('maturity_date', sa.Date(), nullable=False),
            sa.Column('notification_id', sa.Integer(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(['fdr_id'], ['fdrs.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['notification_id'], ['notifications.id'],
                                    ondelete='SET NULL'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('fdr_id', 'stage', 'maturity_date',
                                name='uq_alert_occurrence_fdr_stage_maturity'),
        )
        op.create_index('ix_alert_occurrences_fdr_stage',
                        'fdr_alert_occurrences', ['fdr_id', 'stage'])
        op.create_index('ix_alert_occurrences_created_at',
                        'fdr_alert_occurrences', ['created_at'])

    # --- notification_read_state: per-user read tracking ---
    if 'notification_read_state' not in existing:
        op.create_table(
            'notification_read_state',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('notification_id', sa.Integer(), nullable=False),
            sa.Column('read_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['notification_id'], ['notifications.id'],
                                    ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('user_id', 'notification_id',
                                name='uq_notification_read_user_notification'),
        )
        op.create_index('ix_notification_read_state_user',
                        'notification_read_state', ['user_id'])

    # --- indexes on existing tables ---
    notification_idx = _indexes_exist('notifications')
    if 'ix_notifications_fdr_stage' not in notification_idx:
        op.create_index('ix_notifications_fdr_stage', 'notifications',
                        ['fdr_id', 'stage'])

    delivery_idx = _indexes_exist('notification_delivery_attempts')
    if 'ix_notification_attempt_notification' not in delivery_idx:
        op.create_index('ix_notification_attempt_notification',
                        'notification_delivery_attempts', ['notification_id'])


def downgrade() -> None:
    op.drop_index('ix_notification_attempt_notification',
                  table_name='notification_delivery_attempts')
    op.drop_index('ix_notifications_fdr_stage', table_name='notifications')
    op.drop_index('ix_notification_read_state_user',
                  table_name='notification_read_state')
    op.drop_index('ix_alert_occurrences_created_at',
                  table_name='fdr_alert_occurrences')
    op.drop_index('ix_alert_occurrences_fdr_stage',
                  table_name='fdr_alert_occurrences')
    op.drop_index('ix_renewal_requests_requested_by',
                  table_name='renewal_requests')
    op.drop_index('ix_renewal_requests_status',
                  table_name='renewal_requests')
    op.drop_index('ix_renewal_requests_replacement_fdr',
                  table_name='renewal_requests')
    op.drop_index('ix_renewal_requests_original_fdr',
                  table_name='renewal_requests')
    op.drop_table('notification_read_state')
    op.drop_table('fdr_alert_occurrences')
    op.drop_table('renewal_requests')
