"""Add PostgreSQL-backed idempotency and pending-action tables for
Institutional AI Assistant tool dispatch.

Creates:
- institution_tool_idempotency - durable idempotency key store for
  state-changing tool executions (survives restarts and multiple instances).
- institution_tool_pending_actions - persistent confirmation/approval
  tokens for state-changing operations that require user approval.

All tables are idempotent where practical and do not touch existing
production data.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = '0040_institution_tool_idempotency'
down_revision = '0039_gemini_rag_embeddings'
branch_labels = None
depends_on = None


def _tables_exist() -> set:
    conn = op.get_bind()
    inspector = inspect(conn)
    try:
        return set(inspector.get_table_names())
    except Exception:
        return set()


def _indexes_exist(table_name: str) -> set:
    conn = op.get_bind()
    inspector = inspect(conn)
    try:
        return {idx['name'] for idx in inspector.get_indexes(table_name)}
    except Exception:
        return set()


def upgrade() -> None:
    existing_tables = _tables_exist()

    # --- institution_tool_idempotency ---
    if 'institution_tool_idempotency' not in existing_tables:
        op.create_table(
            'institution_tool_idempotency',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('idempotency_key', sa.String(length=255), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('institution_id', sa.Integer(), nullable=True),
            sa.Column('tool_name', sa.String(length=100), nullable=False),
            sa.Column('request_fingerprint', sa.String(length=64), nullable=False),
            sa.Column('execution_status', sa.String(length=32), nullable=False,
                      server_default='pending'),
            sa.Column('result_reference', sa.JSON(), nullable=True),
            sa.Column('error_code', sa.String(length=160), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False,
                      onupdate=sa.func.now()),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('idempotency_key', name='uq_tool_idempotency_key'),
        )
        op.create_index('ix_tool_idempotency_key', 'institution_tool_idempotency',
                        ['idempotency_key'], unique=True)
        op.create_index('ix_tool_idempotency_user_tool', 'institution_tool_idempotency',
                        ['user_id', 'tool_name'])
        op.create_index('ix_tool_idempotency_expires', 'institution_tool_idempotency',
                        ['expires_at'])

    # --- institution_tool_pending_actions ---
    if 'institution_tool_pending_actions' not in existing_tables:
        op.create_table(
            'institution_tool_pending_actions',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('confirmation_token', sa.String(length=255), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('institution_id', sa.Integer(), nullable=True),
            sa.Column('tool_name', sa.String(length=100), nullable=False),
            sa.Column('arguments', sa.JSON(), nullable=True),
            sa.Column('status', sa.String(length=32), nullable=False,
                      server_default='pending'),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('confirmation_token',
                                name='uq_tool_pending_confirmation_token'),
        )
        op.create_index('ix_tool_pending_token', 'institution_tool_pending_actions',
                        ['confirmation_token'], unique=True)
        op.create_index('ix_tool_pending_user_status', 'institution_tool_pending_actions',
                        ['user_id', 'status'])
        op.create_index('ix_tool_pending_expires', 'institution_tool_pending_actions',
                        ['expires_at'])


def downgrade() -> None:
    op.drop_index('ix_tool_pending_expires', table_name='institution_tool_pending_actions')
    op.drop_index('ix_tool_pending_user_status', table_name='institution_tool_pending_actions')
    op.drop_index('ix_tool_pending_token', table_name='institution_tool_pending_actions')
    op.drop_table('institution_tool_pending_actions')
    op.drop_index('ix_tool_idempotency_expires', table_name='institution_tool_idempotency')
    op.drop_index('ix_tool_idempotency_user_tool', table_name='institution_tool_idempotency')
    op.drop_index('ix_tool_idempotency_key', table_name='institution_tool_idempotency')
    op.drop_table('institution_tool_idempotency')
