"""Add user_identities for third-party authentication providers.

Creates provider_subject identity mapping so that Google (and future providers)
can be linked to existing application users without creating duplicate accounts.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = '0035_google_user_identities'
down_revision = '0034_email_observability'
branch_labels = None
depends_on = None


def _indexes_exist(table_name: str) -> set:
    conn = op.get_bind()
    inspector = inspect(conn)
    try:
        return {idx['name'] for idx in inspector.get_indexes(table_name)}
    except Exception:
        return set()


def upgrade() -> None:
    conn = op.get_bind()
    inspector = inspect(conn)
    existing_tables = inspector.get_table_names()

    if 'user_identities' not in existing_tables:
        op.create_table(
            'user_identities',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('provider', sa.String(length=64), nullable=False),
            sa.Column('provider_subject', sa.String(length=255), nullable=False),
            sa.Column('provider_email', sa.String(length=255), nullable=False),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False,
                      onupdate=sa.func.now()),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('provider', 'provider_subject',
                                name='uq_user_identity_provider_subject'),
        )

    existing_indexes = _indexes_exist('user_identities')
    if 'ix_user_identities_user_id' not in existing_indexes:
        op.create_index(
            'ix_user_identities_user_id', 'user_identities', ['user_id'])
    if 'ix_user_identities_provider_email' not in existing_indexes:
        op.create_index(
            'ix_user_identities_provider_email', 'user_identities', ['provider_email'])


def downgrade() -> None:
    op.drop_index('ix_user_identities_provider_email', table_name='user_identities')
    op.drop_index('ix_user_identities_user_id', table_name='user_identities')
    op.drop_table('user_identities')
