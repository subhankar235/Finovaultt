"""Add email observability timestamps and idempotency key.

Adds per-stage timing columns and an idempotency key to scheduled_email_deliveries
so that email delivery latency can be measured and duplicate sends prevented.
"""

from alembic import op
import sqlalchemy as sa

revision = '0034_email_observability'
down_revision = '0033_deadline_aware_scheduling'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Observability timestamps
    op.add_column(
        'scheduled_email_deliveries',
        sa.Column('notification_worker_started_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_email_deliveries',
        sa.Column('resend_request_started_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_email_deliveries',
        sa.Column('resend_response_received_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_email_deliveries',
        sa.Column('email_accepted_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_email_deliveries',
        sa.Column('email_delivered_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_email_deliveries',
        sa.Column('email_failed_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_email_deliveries',
        sa.Column('idempotency_key', sa.String(length=255), nullable=True),
    )

    # Indexes for observability queries and idempotency
    op.create_index(
        'ix_scheduled_email_idempotency',
        'scheduled_email_deliveries',
        ['idempotency_key'],
        unique=True,
        postgresql_where=sa.text('idempotency_key IS NOT NULL'),
    )
    op.create_index(
        'ix_scheduled_email_status_created',
        'scheduled_email_deliveries',
        ['status', 'created_at'],
    )


def downgrade() -> None:
    op.drop_index('ix_scheduled_email_status_created', table_name='scheduled_email_deliveries')
    op.drop_index('ix_scheduled_email_idempotency', table_name='scheduled_email_deliveries')
    op.drop_column('scheduled_email_deliveries', 'idempotency_key')
    op.drop_column('scheduled_email_deliveries', 'email_failed_at')
    op.drop_column('scheduled_email_deliveries', 'email_delivered_at')
    op.drop_column('scheduled_email_deliveries', 'email_accepted_at')
    op.drop_column('scheduled_email_deliveries', 'resend_response_received_at')
    op.drop_column('scheduled_email_deliveries', 'resend_request_started_at')
    op.drop_column('scheduled_email_deliveries', 'notification_worker_started_at')
