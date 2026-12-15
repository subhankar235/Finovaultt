"""Add user-scoped email notification recipient preferences."""
from alembic import op
import sqlalchemy as sa

revision = '0029_notification_email_preferences'
down_revision = '0028_agent_preferences_feedback'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'notification_email_preferences',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('recipient_mode', sa.String(length=16), nullable=False, server_default='account'),
        sa.Column('custom_email', sa.String(length=255), nullable=True),
        sa.Column('custom_email_verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('verification_token_hash', sa.String(length=64), nullable=True),
        sa.Column('verification_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('user_id', name='uq_notification_email_user'),
    )


def downgrade() -> None:
    op.drop_table('notification_email_preferences')
