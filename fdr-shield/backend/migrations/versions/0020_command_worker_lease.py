"""Persist Command Center worker leases for safe step commits and recovery."""
from alembic import op
import sqlalchemy as sa

revision = '0020_command_worker_lease'
down_revision = '0019_command_partial_status'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'command_executions',
        sa.Column('worker_lease_until', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        'ix_command_executions_worker_lease_until',
        'command_executions',
        ['worker_lease_until'],
    )


def downgrade():
    op.drop_index('ix_command_executions_worker_lease_until', table_name='command_executions')
    op.drop_column('command_executions', 'worker_lease_until')
