"""Institutional AI Assistant idempotency and pending-action models.

Provides durable PostgreSQL-backed storage for:
- Idempotency keys (survive restarts and multiple backend instances)
- Pending confirmation actions (user approval workflow for state-changing tools)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import sqlalchemy as sa
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSON as PGJSON
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class InstitutionToolIdempotency(Base):
    """Durable idempotency key store for Institutional AI Assistant tool
    executions.

    Ensures the same idempotency key with the same request is never
    executed twice, even across backend restarts and multiple instances.
    """

    __tablename__ = 'institution_tool_idempotency'
    __table_args__ = (
        UniqueConstraint('idempotency_key', name='uq_tool_idempotency_key'),
        Index('ix_tool_idempotency_key', 'idempotency_key', unique=True),
        Index('ix_tool_idempotency_user_tool', 'user_id', 'tool_name'),
        Index('ix_tool_idempotency_expires', 'expires_at'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    institution_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    execution_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='pending',
        index=True,
    )
    result_reference: Mapped[dict | None] = mapped_column(PGJSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class InstitutionToolPendingAction(Base):
    """Persistent confirmation/approval tokens for state-changing
    Institutional AI Assistant operations.

    Tokens are bound to a specific user, institution, and tool, are
    single-use, and expire after a configurable TTL.
    """

    __tablename__ = 'institution_tool_pending_actions'
    __table_args__ = (
        UniqueConstraint('confirmation_token',
                         name='uq_tool_pending_confirmation_token'),
        Index('ix_tool_pending_token', 'confirmation_token', unique=True),
        Index('ix_tool_pending_user_status', 'user_id', 'status'),
        Index('ix_tool_pending_expires', 'expires_at'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    confirmation_token: Mapped[str] = mapped_column(
        String(255), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    institution_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    arguments: Mapped[dict | None] = mapped_column(PGJSON, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='pending', index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
