"""Add persistent bounded-autonomy run/step tables.

Creates:
- institution_agent_runs - one row per persisted assistant run (including
  runs paused awaiting human confirmation, with a sanitized state snapshot).
- institution_agent_steps - ordered tool/RAG steps belonging to each run.

All tables are created idempotently and do not touch existing data.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = '0042_institution_agent_runs'
down_revision = '0041_institution_conversation_persistence'
branch_labels = None
depends_on = None


def _tables_exist() -> set:
    conn = op.get_bind()
    try:
        return set(inspect(conn).get_table_names())
    except Exception:
        return set()


def upgrade() -> None:
    existing = _tables_exist()

    if 'institution_agent_runs' not in existing:
        op.create_table(
            'institution_agent_runs',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('run_id', sa.String(length=64), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('institution_id', sa.Integer(), nullable=True),
            sa.Column('conversation_id', sa.String(length=128), nullable=False),
            sa.Column('trace_id', sa.String(length=128), nullable=True),
            sa.Column('user_message', sa.Text(), nullable=False),
            sa.Column('fdr_ref', sa.String(length=128), nullable=True),
            sa.Column('status', sa.String(length=32), server_default='running', nullable=False),
            sa.Column('autonomy_mode', sa.String(length=32), server_default='legacy', nullable=False),
            sa.Column('plan', sa.JSON(), nullable=True),
            sa.Column('state', sa.JSON(), nullable=True),
            sa.Column('step_count', sa.Integer(), server_default='0', nullable=False),
            sa.Column('tool_call_count', sa.Integer(), server_default='0', nullable=False),
            sa.Column('replan_count', sa.Integer(), server_default='0', nullable=False),
            sa.Column('rag_call_count', sa.Integer(), server_default='0', nullable=False),
            sa.Column('llm_call_count', sa.Integer(), server_default='0', nullable=False),
            sa.Column('pending_action_id', sa.Integer(), nullable=True),
            sa.Column('pending_step_id', sa.String(length=64), nullable=True),
            sa.Column('execution_status_detail', sa.String(length=160), nullable=True),
            sa.Column('error', sa.Text(), nullable=True),
            sa.Column('final_answer', sa.Text(), nullable=True),
            sa.Column('result', sa.JSON(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('run_id', name='uq_institution_agent_runs_run_id'),
        )
        op.create_index(
            'ix_institution_agent_runs_run_id', 'institution_agent_runs',
            ['run_id'], unique=True,
        )
        op.create_index(
            'ix_institution_agent_runs_user_conv', 'institution_agent_runs',
            ['user_id', 'conversation_id'],
        )
        op.create_index(
            'ix_institution_agent_runs_institution_status', 'institution_agent_runs',
            ['institution_id', 'status'],
        )

    if 'institution_agent_steps' not in existing:
        op.create_table(
            'institution_agent_steps',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('run_pk', sa.Integer(), nullable=False),
            sa.Column('step_id', sa.String(length=64), nullable=False),
            sa.Column('step_order', sa.Integer(), server_default='0', nullable=False),
            sa.Column('action', sa.String(length=32), server_default='tool', nullable=False),
            sa.Column('tool_name', sa.String(length=100), nullable=True),
            sa.Column('arguments', sa.JSON(), nullable=True),
            sa.Column('depends_on', sa.JSON(), nullable=True),
            sa.Column('success_criteria', sa.Text(), nullable=True),
            sa.Column('requires_confirmation', sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column('status', sa.String(length=32), server_default='pending', nullable=False),
            sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
            sa.Column('max_retries', sa.Integer(), server_default='1', nullable=False),
            sa.Column('result', sa.JSON(), nullable=True),
            sa.Column('error', sa.Text(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(['run_pk'], ['institution_agent_runs.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('run_pk', 'step_id', name='uq_institution_agent_steps_run_step'),
        )
        op.create_index(
            'ix_institution_agent_steps_run_order', 'institution_agent_steps',
            ['run_pk', 'step_order'],
        )


def downgrade() -> None:
    op.drop_index('ix_institution_agent_steps_run_order', table_name='institution_agent_steps')
    op.drop_table('institution_agent_steps')
    op.drop_index('ix_institution_agent_runs_institution_status', table_name='institution_agent_runs')
    op.drop_index('ix_institution_agent_runs_user_conv', table_name='institution_agent_runs')
    op.drop_index('ix_institution_agent_runs_run_id', table_name='institution_agent_runs')
    op.drop_table('institution_agent_runs')
