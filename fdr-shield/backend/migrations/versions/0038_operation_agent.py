"""Operation Agent tables.

Creates:
- operations - top-level operation lifecycle records
- operation_steps - individual steps within an operation
- operation_approvals - approval records for medium/high-risk operations
- operation_audit - append-only audit trail for operation state transitions
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = '0038_operation_agent'
down_revision = '0037_rag_vector_search'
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

    # --- operations ---
    if 'operations' not in existing_tables:
        op.create_table(
            'operations',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('operation_id', sa.String(length=64), nullable=False),
            sa.Column('incident_id', sa.String(length=128), nullable=True),
            sa.Column('incident_severity', sa.String(length=32), nullable=True),
            sa.Column('incident_description', sa.Text(), nullable=True),
            sa.Column('initiator_id', sa.Integer(), nullable=False),
            sa.Column('initiator_type', sa.String(length=32), nullable=False),
            sa.Column('status', sa.String(length=32), nullable=False,
                      server_default='created'),
            sa.Column('risk_level', sa.String(length=16), nullable=False,
                      server_default='low'),
            sa.Column('root_cause', sa.Text(), nullable=True),
            sa.Column('diagnosis_summary', sa.Text(), nullable=True),
            sa.Column('approval_required', sa.Boolean(), nullable=False,
                      server_default='false'),
            sa.Column('approval_decision', sa.String(length=16), nullable=False,
                      server_default='pending'),
            sa.Column('approval_requested_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('approval_decided_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('approval_decided_by', sa.Integer(), nullable=True),
            sa.Column('approval_rationale', sa.Text(), nullable=True),
            sa.Column('approval_plan_hash', sa.String(length=64), nullable=True),
            sa.Column('execution_count', sa.Integer(), nullable=False,
                      server_default='0'),
            sa.Column('max_executions', sa.Integer(), nullable=False,
                      server_default='5'),
            sa.Column('retry_count', sa.Integer(), nullable=False,
                      server_default='0'),
            sa.Column('max_retries', sa.Integer(), nullable=False,
                      server_default='3'),
            sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('timeout_seconds', sa.Integer(), nullable=False,
                      server_default='3600'),
            sa.Column('trace_id', sa.String(length=64), nullable=False),
            sa.Column('error_details', sa.JSON(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False,
                      onupdate=sa.func.now()),
            sa.ForeignKeyConstraint(['initiator_id'], ['users.id']),
            sa.ForeignKeyConstraint(['approval_decided_by'], ['users.id']),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('operation_id', name='uq_operation_id'),
            sa.CheckConstraint(
                "status IN ('created','investigating','diagnosing','planning',"
                "'awaiting_approval','approved','executing','verifying',"
                "'resolved','partially_resolved','failed','escalated','cancelled')",
                name='ck_operation_status',
            ),
        )
        op.create_index('ix_operation_id', 'operations', ['operation_id'], unique=True)
        op.create_index('ix_operation_status_created', 'operations',
                        ['status', 'created_at'])
        op.create_index('ix_operation_incident', 'operations', ['incident_id'])
        op.create_index('ix_operation_initiator', 'operations',
                        ['initiator_id', 'initiator_type'])
        op.create_index('ix_operation_trace', 'operations', ['trace_id'])

    # --- operation_steps ---
    if 'operation_steps' not in existing_tables:
        op.create_table(
            'operation_steps',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('operation_id', sa.Integer(), nullable=False),
            sa.Column('step_order', sa.Integer(), nullable=False),
            sa.Column('step_name', sa.String(length=100), nullable=False),
            sa.Column('agent_name', sa.String(length=64), nullable=False),
            sa.Column('status', sa.String(length=32), nullable=False,
                      server_default='pending'),
            sa.Column('tool_name', sa.String(length=100), nullable=True),
            sa.Column('tool_args', sa.JSON(), nullable=True),
            sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('duration_ms', sa.Integer(), nullable=True),
            sa.Column('result', sa.JSON(), nullable=True),
            sa.Column('error', sa.Text(), nullable=True),
            sa.Column('error_class', sa.String(length=160), nullable=True),
            sa.Column('retry_count', sa.Integer(), nullable=False,
                      server_default='0'),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False,
                      onupdate=sa.func.now()),
            sa.ForeignKeyConstraint(['operation_id'], ['operations.id'],
                                    ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.CheckConstraint(
                "status IN ('pending','running','succeeded','failed',"
                "'skipped','blocked')", name='ck_operation_step_status',
            ),
        )
        op.create_index('ix_operation_step_operation', 'operation_steps',
                        ['operation_id', 'step_order'])
        op.create_index('ix_operation_step_status', 'operation_steps', ['status'])

    # --- operation_approvals ---
    if 'operation_approvals' not in existing_tables:
        op.create_table(
            'operation_approvals',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('operation_id', sa.Integer(), nullable=False),
            sa.Column('requested_by', sa.Integer(), nullable=False),
            sa.Column('decided_by', sa.Integer(), nullable=True),
            sa.Column('decision', sa.String(length=16), nullable=False,
                      server_default='pending'),
            sa.Column('rationale', sa.Text(), nullable=True),
            sa.Column('plan_hash', sa.String(length=64), nullable=True),
            sa.Column('tool_name', sa.String(length=100), nullable=True),
            sa.Column('tool_args_hash', sa.String(length=64), nullable=True),
            sa.Column('requested_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(['operation_id'], ['operations.id'],
                                    ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['requested_by'], ['users.id']),
            sa.ForeignKeyConstraint(['decided_by'], ['users.id']),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('operation_id', name='uq_operation_approval'),
            sa.CheckConstraint("decision IN ('pending','approved','rejected','expired')",
                               name='ck_operation_approval_decision'),
        )
        op.create_index('ix_operation_approval_operation', 'operation_approvals',
                        ['operation_id'], unique=True)
        op.create_index('ix_operation_approval_decision', 'operation_approvals',
                        ['decision'])

    # --- operation_audit ---
    if 'operation_audit' not in existing_tables:
        op.create_table(
            'operation_audit',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('operation_id', sa.Integer(), nullable=False),
            sa.Column('actor_id', sa.Integer(), nullable=True),
            sa.Column('actor_type', sa.String(length=32), nullable=True),
            sa.Column('from_status', sa.String(length=32), nullable=True),
            sa.Column('to_status', sa.String(length=32), nullable=False),
            sa.Column('action', sa.String(length=100), nullable=False),
            sa.Column('details', sa.JSON(), nullable=True),
            sa.Column('trace_id', sa.String(length=64), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(['operation_id'], ['operations.id'],
                                    ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['actor_id'], ['users.id']),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_operation_audit_operation', 'operation_audit',
                        ['operation_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('ix_operation_audit_operation', table_name='operation_audit')
    op.drop_table('operation_audit')
    op.drop_index('ix_operation_approval_decision', table_name='operation_approvals')
    op.drop_index('ix_operation_approval_operation', table_name='operation_approvals')
    op.drop_table('operation_approvals')
    op.drop_index('ix_operation_step_status', table_name='operation_steps')
    op.drop_index('ix_operation_step_operation', table_name='operation_steps')
    op.drop_table('operation_steps')
    op.drop_index('ix_operation_trace', table_name='operations')
    op.drop_index('ix_operation_initiator', table_name='operations')
    op.drop_index('ix_operation_incident', table_name='operations')
    op.drop_index('ix_operation_status_created', table_name='operations')
    op.drop_index('ix_operation_id', table_name='operations')
    op.drop_table('operations')
