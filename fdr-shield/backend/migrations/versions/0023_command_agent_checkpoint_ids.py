"""Persist LangGraph command thread/checkpoint identifiers."""
from alembic import op
import sqlalchemy as sa

revision = '0023_command_agent_checkpoint_ids'
down_revision = '0022_command_task_executions'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('command_executions') as batch:
        batch.add_column(sa.Column('agent_thread_id', sa.String(length=128), nullable=True))
        batch.add_column(sa.Column('agent_checkpoint_id', sa.String(length=128), nullable=True))
        batch.create_unique_constraint('uq_command_agent_thread_id', ['agent_thread_id'])


def downgrade():
    with op.batch_alter_table('command_executions') as batch:
        batch.drop_constraint('uq_command_agent_thread_id', type_='unique')
        batch.drop_column('agent_checkpoint_id')
        batch.drop_column('agent_thread_id')
