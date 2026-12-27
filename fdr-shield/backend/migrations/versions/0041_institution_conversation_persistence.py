"""Add persistent Institutional AI Assistant conversation tables.

Creates:
- institution_conversation_messages - user-scoped conversation messages.
- institution_conversation_summaries - one summary per user/conversation.

All tables are created idempotently and do not touch existing data.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = '0041_institution_conversation_persistence'
down_revision = '0040_institution_tool_idempotency'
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

    if 'institution_conversation_messages' not in existing:
        op.create_table(
            'institution_conversation_messages',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('conversation_id', sa.String(length=128), nullable=False),
            sa.Column('role', sa.String(length=32), nullable=False),
            sa.Column('content', sa.Text(), nullable=False),
            sa.Column('metadata', sa.JSON(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index(
            'ix_institution_conversation_messages_user_conv',
            'institution_conversation_messages',
            ['user_id', 'conversation_id', 'id'],
        )

    if 'institution_conversation_summaries' not in existing:
        op.create_table(
            'institution_conversation_summaries',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('conversation_id', sa.String(length=128), nullable=False),
            sa.Column('summary', sa.Text(), nullable=False),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint(
                'user_id', 'conversation_id',
                name='uq_institution_conversation_summary_user_conv',
            ),
        )


def downgrade() -> None:
    op.drop_table('institution_conversation_summaries')
    op.drop_index(
        'ix_institution_conversation_messages_user_conv',
        table_name='institution_conversation_messages',
    )
    op.drop_table('institution_conversation_messages')
