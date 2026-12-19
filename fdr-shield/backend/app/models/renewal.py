"""Renewal request, alert occurrence, and notification read state models."""

from datetime import date, datetime, timezone

import sqlalchemy as sa
from sqlalchemy import String, Numeric, Date, DateTime, ForeignKey, Text, \
    Index, UniqueConstraint, Integer
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class RenewalRequest(Base):
    """Institution renewal request for replacing a matured FDR.

    Lifecycle: submitted -> under_review -> approved | rejected
    The original FDR remains; a replacement FDR is linked upon approval.
    """

    __tablename__ = 'renewal_requests'
    __table_args__ = (
        UniqueConstraint('idempotency_key', name='uq_renewal_idempotency'),
        Index('ix_renewal_requests_original_fdr', 'original_fdr_id'),
        Index('ix_renewal_requests_replacement_fdr', 'replacement_fdr_id'),
        Index('ix_renewal_requests_status', 'status'),
        Index('ix_renewal_requests_requested_by', 'requested_by'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    original_fdr_id: Mapped[int] = mapped_column(
        ForeignKey('fdrs.id', ondelete='CASCADE'), nullable=False)
    replacement_fdr_id: Mapped[int | None] = mapped_column(
        ForeignKey('fdrs.id', ondelete='SET NULL'), nullable=True)
    requested_by: Mapped[int] = mapped_column(
        ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='submitted')
    new_fdr_number: Mapped[str] = mapped_column(String(50), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(100), nullable=False)
    branch: Mapped[str | None] = mapped_column(String(100), nullable=True)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    issue_date: Mapped[date] = mapped_column(Date, nullable=False)
    maturity_date: Mapped[date] = mapped_column(Date, nullable=False)
    holder: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(
        ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(), nullable=False)

    original_fdr: Mapped['FDR'] = relationship(
        'FDR', foreign_keys=[original_fdr_id], lazy='select')
    replacement_fdr: Mapped['FDR | None'] = relationship(
        'FDR', foreign_keys=[replacement_fdr_id], lazy='select')
    requester: Mapped['User'] = relationship(
        'User', foreign_keys=[requested_by], lazy='select')
    reviewer: Mapped['User | None'] = relationship(
        'User', foreign_keys=[reviewed_by], lazy='select')


class FDRAlertOccurrence(Base):
    """Tracks maturity alert occurrences per FDR per maturity cycle.

    Prevents duplicate automatic alerts for the same FDR + stage + maturity date.
    """

    __tablename__ = 'fdr_alert_occurrences'
    __table_args__ = (
        UniqueConstraint('fdr_id', 'stage', 'maturity_date',
                         name='uq_alert_occurrence_fdr_stage_maturity'),
        Index('ix_alert_occurrences_fdr_stage', 'fdr_id', 'stage'),
        Index('ix_alert_occurrences_created_at', 'created_at'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    fdr_id: Mapped[int] = mapped_column(
        ForeignKey('fdrs.id', ondelete='CASCADE'), nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    maturity_date: Mapped[date] = mapped_column(Date, nullable=False)
    notification_id: Mapped[int | None] = mapped_column(
        ForeignKey('notifications.id', ondelete='SET NULL'), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False)

    fdr: Mapped['FDR'] = relationship('FDR', lazy='select')
    notification: Mapped['Notification | None'] = relationship(
        'Notification', lazy='select')


class NotificationReadState(Base):
    """Per-user read state for notifications."""

    __tablename__ = 'notification_read_state'
    __table_args__ = (
        UniqueConstraint('user_id', 'notification_id',
                         name='uq_notification_read_user_notification'),
        Index('ix_notification_read_state_user', 'user_id'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    notification_id: Mapped[int] = mapped_column(
        ForeignKey('notifications.id', ondelete='CASCADE'), nullable=False)
    read_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False)

    user: Mapped['User'] = relationship('User', lazy='select')
    notification: Mapped['Notification'] = relationship(
        'Notification', lazy='select')
