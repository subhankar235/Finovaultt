"""Link Command Center tasks to their durable FDR workflow executions."""
from alembic import op
import sqlalchemy as sa

revision = '0027_command_workflow_references'
down_revision = '0026_command_dispatch_recovery'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'command_workflow_references',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column(
            'command_id', sa.Integer(),
            sa.ForeignKey('command_executions.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column('task_id', sa.String(length=64), nullable=False),
        sa.Column(
            'workflow_instance_id', sa.Integer(),
            sa.ForeignKey('workflow_instances.id'), nullable=False,
        ),
        sa.Column('workflow_type', sa.String(length=80), nullable=False),
        sa.Column('external_reference', sa.String(length=255), nullable=True),
        sa.Column('current_status', sa.String(length=32), nullable=False, server_default='queued'),
        sa.Column('result_reference', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            'command_id', 'task_id', 'workflow_instance_id',
            name='uq_command_workflow_reference',
        ),
    )
    op.create_index(
        'ix_command_workflow_status', 'command_workflow_references',
        ['command_id', 'current_status'],
    )


def downgrade() -> None:
    op.drop_index('ix_command_workflow_status', table_name='command_workflow_references')
    op.drop_table('command_workflow_references')
