"""Third-party provider identity mapping for Google Sign-In and future providers."""

from datetime import datetime, timezone

from sqlalchemy import String, DateTime, ForeignKey, Integer, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class UserIdentity(Base):
    """Links an external provider identity (e.g. Google sub) to an application user."""

    __tablename__ = 'user_identities'
    __table_args__ = (
        UniqueConstraint('provider', 'provider_subject',
                         name='uq_user_identity_provider_subject'),
        Index('ix_user_identities_user_id', 'user_id'),
        Index('ix_user_identities_provider_email', 'provider_email'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'),
                                         nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)  # 'google'
    provider_subject: Mapped[str] = mapped_column(String(255), nullable=False)  # Google 'sub'
    provider_email: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    user: Mapped['User'] = relationship('User', backref='identities')
