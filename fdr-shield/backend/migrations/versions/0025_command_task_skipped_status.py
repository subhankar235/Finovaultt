"""Represent conditionally bypassed command tasks truthfully."""
from alembic import op

revision = '0025_command_task_skipped_status'
down_revision = '0024_command_task_complexity'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('command_task_executions') as batch:
        batch.drop_constraint('ck_command_task_status', type_='check')
        batch.create_check_constraint(
            'ck_command_task_status',
            "status IN ('pending','planning','running','waiting','requires_approval',"
            "'succeeded','completed','partially_completed','failed','cancelled','blocked','skipped')",
        )


def downgrade():
    with op.batch_alter_table('command_task_executions') as batch:
        batch.drop_constraint('ck_command_task_status', type_='check')
        batch.create_check_constraint(
            'ck_command_task_status',
            "status IN ('pending','planning','running','waiting','requires_approval',"
            "'succeeded','completed','partially_completed','failed','cancelled','blocked')",
        )
