"""Persist command queue telemetry and recovery attempts."""
from alembic import op
import sqlalchemy as sa

revision = '0026_command_dispatch_recovery'
down_revision = '0025_command_task_skipped_status'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('command_executions', sa.Column(
        'execution_stage', sa.String(length=32), nullable=False, server_default='planned'))
    op.add_column('command_executions', sa.Column(
        'queue_name', sa.String(length=64), nullable=True))
    op.add_column('command_executions', sa.Column(
        'queued_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('command_executions', sa.Column(
        'claimed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('command_executions', sa.Column(
        'last_heartbeat_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('command_executions', sa.Column(
        'worker_identity', sa.String(length=160), nullable=True))
    op.add_column('command_executions', sa.Column(
        'dispatch_recovery_attempts', sa.Integer(), nullable=False, server_default='0'))
    op.create_index(
        'ix_command_dispatch_recovery', 'command_executions',
        ['status', 'queued_at', 'worker_lease_until'])


def downgrade() -> None:
    op.drop_index('ix_command_dispatch_recovery', table_name='command_executions')
    op.drop_column('command_executions', 'dispatch_recovery_attempts')
    op.drop_column('command_executions', 'worker_identity')
    op.drop_column('command_executions', 'last_heartbeat_at')
    op.drop_column('command_executions', 'claimed_at')
    op.drop_column('command_executions', 'queued_at')
    op.drop_column('command_executions', 'queue_name')
    op.drop_column('command_executions', 'execution_stage')
