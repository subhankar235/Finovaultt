"""Per-user destination and custom-address verification for email notifications."""
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class NotificationEmailPreference(Base):
    __tablename__ = 'notification_email_preferences'
    __table_args__ = (UniqueConstraint('user_id', name='uq_notification_email_user'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    recipient_mode: Mapped[str] = mapped_column(String(16), nullable=False, default='account')
    custom_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    custom_email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_replaced_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
