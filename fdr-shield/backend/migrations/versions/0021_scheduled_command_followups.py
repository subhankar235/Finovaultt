"""Persist explicitly confirmed read-only Command Center follow-ups."""
from alembic import op
import sqlalchemy as sa

revision = '0021_scheduled_command_followups'
down_revision = '0020_command_worker_lease'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('command_executions') as batch:
        batch.drop_constraint('ck_command_status', type_='check')
        batch.create_check_constraint(
            'ck_command_status',
            "status IN ('planned','confirmed','scheduled','running','awaiting_approval',"
            "'partially_completed','blocked','succeeded','failed','cancelled')",
        )
        batch.add_column(sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True))
        batch.create_index('ix_command_executions_scheduled_at', ['scheduled_at'])


def downgrade():
    with op.batch_alter_table('command_executions') as batch:
        batch.drop_index('ix_command_executions_scheduled_at')
        batch.drop_column('scheduled_at')
        batch.drop_constraint('ck_command_status', type_='check')
        batch.create_check_constraint(
            'ck_command_status',
            "status IN ('planned','confirmed','running','awaiting_approval',"
            "'partially_completed','blocked','succeeded','failed','cancelled')",
        )
