"""Persist generic temporal command schedules and execution occurrences."""
from alembic import op
import sqlalchemy as sa

revision = '0030_scheduled_command_execution'
down_revision = '0029_notification_email_preferences'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'scheduled_tasks',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('organization_id', sa.Integer(), sa.ForeignKey('institutions.id'), nullable=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('command_text', sa.Text(), nullable=False),
        sa.Column('trigger_definition', sa.JSON(), nullable=False),
        sa.Column('timezone', sa.String(80), nullable=False),
        sa.Column('next_run_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(16), nullable=False, server_default='active'),
        sa.Column('notify_on_completion', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active','paused','cancelled','completed','error')",
            name='ck_scheduled_task_status',
        ),
    )
    op.create_index('ix_scheduled_task_due', 'scheduled_tasks', ['status', 'next_run_at'])
    op.create_index('ix_scheduled_task_owner', 'scheduled_tasks', ['user_id', 'created_at'])

    op.create_table(
        'scheduled_executions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('scheduled_task_id', sa.Integer(),
                  sa.ForeignKey('scheduled_tasks.id', ondelete='CASCADE'), nullable=False),
        sa.Column('command_id', sa.Integer(),
                  sa.ForeignKey('command_executions.id', ondelete='SET NULL'), nullable=True),
        sa.Column('occurrence_key', sa.String(128), nullable=False),
        sa.Column('scheduled_for', sa.DateTime(timezone=True), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(24), nullable=False, server_default='pending'),
        sa.Column('result', sa.JSON(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('attempt_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('scheduled_task_id', 'occurrence_key', name='uq_schedule_occurrence'),
        sa.CheckConstraint(
            "status IN ('pending','queued','running','awaiting_approval','succeeded',"
            "'partially_completed','failed','blocked','cancelled')",
            name='ck_scheduled_execution_status',
        ),
    )
    op.create_index('ix_scheduled_execution_task_time', 'scheduled_executions',
                    ['scheduled_task_id', 'scheduled_for'])
    op.create_index('ix_scheduled_execution_recovery', 'scheduled_executions',
                    ['status', 'updated_at'])

    op.create_table(
        'scheduled_email_deliveries',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('scheduled_execution_id', sa.Integer(),
                  sa.ForeignKey('scheduled_executions.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('notification_type', sa.String(40), nullable=False),
        sa.Column('recipient', sa.String(255), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('provider', sa.String(40), nullable=False),
        sa.Column('provider_message_id', sa.String(255), nullable=True),
        sa.Column('status', sa.String(24), nullable=False, server_default='pending'),
        sa.Column('attempt_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('scheduled_execution_id', 'notification_type',
                            name='uq_scheduled_email_occurrence_type'),
    )
    op.create_index('ix_scheduled_email_delivery_status', 'scheduled_email_deliveries',
                    ['status', 'next_attempt_at'])


def downgrade() -> None:
    op.drop_index('ix_scheduled_email_delivery_status', table_name='scheduled_email_deliveries')
    op.drop_table('scheduled_email_deliveries')
    op.drop_index('ix_scheduled_execution_recovery', table_name='scheduled_executions')
    op.drop_index('ix_scheduled_execution_task_time', table_name='scheduled_executions')
    op.drop_table('scheduled_executions')
    op.drop_index('ix_scheduled_task_owner', table_name='scheduled_tasks')
    op.drop_index('ix_scheduled_task_due', table_name='scheduled_tasks')
    op.drop_table('scheduled_tasks')
