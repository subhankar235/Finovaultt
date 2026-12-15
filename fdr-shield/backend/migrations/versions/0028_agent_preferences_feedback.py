"""Add user-managed agent preferences and command feedback."""
from alembic import op
import sqlalchemy as sa

revision = '0028_agent_preferences_feedback'
down_revision = '0027_command_workflow_references'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'agent_preferences',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'),
                  nullable=False, unique=True),
        sa.Column('preference_text', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        'ix_agent_preference_user_updated', 'agent_preferences', ['user_id', 'updated_at'],
    )
    op.create_table(
        'agent_feedback',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('command_id', sa.Integer(),
                  sa.ForeignKey('command_executions.id', ondelete='CASCADE'), nullable=False),
        sa.Column('rating', sa.String(length=16), nullable=False),
        sa.Column('comment', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("rating IN ('helpful','not_helpful')", name='ck_agent_feedback_rating'),
    )
    op.create_index('ix_agent_feedback_user_created', 'agent_feedback', ['user_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('ix_agent_feedback_user_created', table_name='agent_feedback')
    op.drop_table('agent_feedback')
    op.drop_index('ix_agent_preference_user_updated', table_name='agent_preferences')
    op.drop_table('agent_preferences')
