"""Add scheduled execution latency timestamps."""
from alembic import op
import sqlalchemy as sa

revision = '0032_scheduled_execution_latency'
down_revision = '0031_notification_email_verification_state'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('scheduled_executions',
                  sa.Column('dispatcher_detected_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('scheduled_executions',
                  sa.Column('queued_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('scheduled_executions',
                  sa.Column('worker_received_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('scheduled_executions',
                  sa.Column('notification_enqueued_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('scheduled_executions',
                  sa.Column('notification_sent_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('scheduled_executions', 'notification_sent_at')
    op.drop_column('scheduled_executions', 'notification_enqueued_at')
    op.drop_column('scheduled_executions', 'worker_received_at')
    op.drop_column('scheduled_executions', 'queued_at')
    op.drop_column('scheduled_executions', 'dispatcher_detected_at')
