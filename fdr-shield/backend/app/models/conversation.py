"""Persistent Institutional AI Assistant conversation history and summaries."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class InstitutionConversationMessage(Base):
    __tablename__ = 'institution_conversation_messages'
    __table_args__ = (
        Index(
            'ix_institution_conversation_messages_user_conv',
            'user_id', 'conversation_id', 'id',
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey('users.id', ondelete='CASCADE'), nullable=False,
    )
    conversation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    message_metadata: Mapped[dict | None] = mapped_column('metadata', JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False,
    )


class InstitutionConversationSummary(Base):
    __tablename__ = 'institution_conversation_summaries'
    __table_args__ = (
        UniqueConstraint(
            'user_id', 'conversation_id',
            name='uq_institution_conversation_summary_user_conv',
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey('users.id', ondelete='CASCADE'), nullable=False,
    )
    conversation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=func.now(), nullable=False,
    )
