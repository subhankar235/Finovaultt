"""Allow truthful partial/block/approval command states."""
from alembic import op
import sqlalchemy as sa

revision = '0019_command_partial_status'
down_revision = '0018_ml_training_recovery'
branch_labels = None
depends_on = None


COMMAND_STATUSES = (
    'planned', 'confirmed', 'running', 'awaiting_approval',
    'partially_completed', 'blocked', 'succeeded', 'failed', 'cancelled',
)


def upgrade():
    with op.batch_alter_table('command_executions') as batch:
        batch.drop_constraint('ck_command_status', type_='check')
        batch.alter_column('status', type_=sa.String(length=32), existing_type=sa.String(length=16),
                           existing_nullable=False)
        batch.create_check_constraint(
            'ck_command_status',
            "status IN (" + ','.join(repr(value) for value in COMMAND_STATUSES) + ")",
        )


def downgrade():
    with op.batch_alter_table('command_executions') as batch:
        batch.drop_constraint('ck_command_status', type_='check')
        batch.create_check_constraint(
            'ck_command_status',
            "status IN ('planned','confirmed','running','succeeded','failed','cancelled')",
        )
        batch.alter_column('status', type_=sa.String(length=16), existing_type=sa.String(length=32),
                           existing_nullable=False)
