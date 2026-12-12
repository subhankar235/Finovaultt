"""Persist individual Command Center agent tasks."""
from alembic import op
import sqlalchemy as sa

revision = '0022_command_task_executions'
down_revision = '0021_scheduled_command_followups'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'command_task_executions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('command_id', sa.Integer(),
                  sa.ForeignKey('command_executions.id', ondelete='CASCADE'), nullable=False),
        sa.Column('task_id', sa.String(length=64), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('assigned_agent', sa.String(length=32), nullable=False, server_default='executor'),
        sa.Column('tool', sa.String(length=100), nullable=False),
        sa.Column('args', sa.JSON(), nullable=False),
        sa.Column('dependencies', sa.JSON(), nullable=False),
        sa.Column('required_tools', sa.JSON(), nullable=False),
        sa.Column('priority', sa.String(length=16), nullable=False, server_default='normal'),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='pending'),
        sa.Column('stage', sa.String(length=64), nullable=False, server_default='pending'),
        sa.Column('tool_calls', sa.JSON(), nullable=False),
        sa.Column('result', sa.JSON(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('retry_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('idempotency_key', sa.String(length=160), nullable=False, unique=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('command_id', 'task_id', name='uq_command_task_id'),
        sa.CheckConstraint(
            "status IN ('pending','planning','running','waiting','requires_approval',"
            "'succeeded','completed','partially_completed','failed','cancelled','blocked')",
            name='ck_command_task_status',
        ),
    )
    op.create_index('ix_command_task_command_status',
                    'command_task_executions', ['command_id', 'status'])


def downgrade():
    op.drop_index('ix_command_task_command_status', table_name='command_task_executions')
    op.drop_table('command_task_executions')
