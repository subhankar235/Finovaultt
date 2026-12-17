"""Add deadline-aware scheduling fields and execution timing observability.

Adds columns to scheduled_tasks for completion deadline tracking, intent
preservation, and execution plan storage. Adds columns to
scheduled_executions for planned start time, actual duration, deadline
met/missed tracking, and per-execution timing telemetry.
"""

from alembic import op
import sqlalchemy as sa

revision = '0033_deadline_aware_scheduling'
down_revision = '0032_scheduled_execution_latency'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # scheduled_tasks: deadline-aware scheduling columns
    op.add_column(
        'scheduled_tasks',
        sa.Column('requested_start_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('requested_completion_deadline', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('trigger_type', sa.String(length=40), nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('intent', sa.Text, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('normalized_intent', sa.JSON, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('execution_plan', sa.JSON, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('completion_criteria', sa.JSON, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('notification_policy', sa.JSON, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('deadline_met', sa.Boolean, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('deadline_miss_reason', sa.Text, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('predicted_duration_seconds', sa.Integer, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('predicted_queue_delay_seconds', sa.Integer, nullable=True),
    )
    op.add_column(
        'scheduled_tasks',
        sa.Column('execution_history', sa.JSON, nullable=True),
    )

    # scheduled_executions: timing observability columns
    op.add_column(
        'scheduled_executions',
        sa.Column('planned_start_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'scheduled_executions',
        sa.Column('actual_execution_duration_ms', sa.Integer, nullable=True),
    )
    op.add_column(
        'scheduled_executions',
        sa.Column('deadline_met', sa.Boolean, nullable=True),
    )
    op.add_column(
        'scheduled_executions',
        sa.Column('deadline_miss_reason', sa.Text, nullable=True),
    )
    op.add_column(
        'scheduled_executions',
        sa.Column('execution_history', sa.JSON, nullable=True),
    )

    # Indexes for deadline-aware dispatch queries
    op.create_index(
        'ix_scheduled_task_deadline', 'scheduled_tasks',
        ['requested_completion_deadline', 'status'],
    )
    op.create_index(
        'ix_scheduled_execution_planned_start', 'scheduled_executions',
        ['planned_start_at', 'status'],
    )


def downgrade() -> None:
    op.drop_index('ix_scheduled_execution_planned_start', table_name='scheduled_executions')
    op.drop_index('ix_scheduled_task_deadline', table_name='scheduled_tasks')
    op.drop_column('scheduled_executions', 'execution_history')
    op.drop_column('scheduled_executions', 'deadline_miss_reason')
    op.drop_column('scheduled_executions', 'deadline_met')
    op.drop_column('scheduled_executions', 'actual_execution_duration_ms')
    op.drop_column('scheduled_executions', 'planned_start_at')
    op.drop_column('scheduled_tasks', 'execution_history')
    op.drop_column('scheduled_tasks', 'predicted_queue_delay_seconds')
    op.drop_column('scheduled_tasks', 'predicted_duration_seconds')
    op.drop_column('scheduled_tasks', 'deadline_miss_reason')
    op.drop_column('scheduled_tasks', 'deadline_met')
    op.drop_column('scheduled_tasks', 'notification_policy')
    op.drop_column('scheduled_tasks', 'completion_criteria')
    op.drop_column('scheduled_tasks', 'execution_plan')
    op.drop_column('scheduled_tasks', 'normalized_intent')
    op.drop_column('scheduled_tasks', 'intent')
    op.drop_column('scheduled_tasks', 'trigger_type')
    op.drop_column('scheduled_tasks', 'requested_completion_deadline')
    op.drop_column('scheduled_tasks', 'requested_start_at')
