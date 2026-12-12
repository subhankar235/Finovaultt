"""Persist planner structural complexity estimates on command tasks."""
from alembic import op
import sqlalchemy as sa

revision = '0024_command_task_complexity'
down_revision = '0023_command_agent_checkpoint_ids'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('command_task_executions') as batch:
        batch.add_column(sa.Column(
            'complexity', sa.String(length=16), nullable=False, server_default='medium',
        ))
        batch.create_check_constraint(
            'ck_command_task_complexity', "complexity IN ('low','medium','high')",
        )


def downgrade():
    with op.batch_alter_table('command_task_executions') as batch:
        batch.drop_constraint('ck_command_task_complexity', type_='check')
        batch.drop_column('complexity')
