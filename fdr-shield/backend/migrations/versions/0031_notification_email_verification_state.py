"""Add replaced-token observability to notification email verification."""
from alembic import op
import sqlalchemy as sa

revision = '0031_notification_email_verification_state'
down_revision = '0030_scheduled_command_execution'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'notification_email_preferences',
        sa.Column('verification_replaced_token_hash', sa.String(length=64), nullable=True),
    )
    op.add_column(
        'notification_email_preferences',
        sa.Column('verification_created_at', sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('notification_email_preferences', 'verification_created_at')
    op.drop_column('notification_email_preferences', 'verification_replaced_token_hash')
