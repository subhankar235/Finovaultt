"""Persistent bounded-autonomy run and step models for the Institutional AI Assistant.

Runs snapshot the bounded agent state (plan, budgets, evidence, pending step)
so a conversation can pause for explicit human confirmation and later resume
the exact saved run without re-running the planner.
"""

from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class InstitutionAgentRun(Base):
    """One persisted assistant run (a single user message or a resumed run)."""

    __tablename__ = 'institution_agent_runs'
    __table_args__ = (
        UniqueConstraint('run_id', name='uq_institution_agent_runs_run_id'),
        Index('ix_institution_agent_runs_run_id', 'run_id', unique=True),
        Index('ix_institution_agent_runs_user_conv', 'user_id', 'conversation_id'),
        Index('ix_institution_agent_runs_institution_status', 'institution_id', 'status'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[int] = mapped_column(
        ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True,
    )
    institution_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    conversation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    trace_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    user_message: Mapped[str] = mapped_column(Text, nullable=False)
    fdr_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)

    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='running', index=True,
    )
    autonomy_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='legacy',
    )
    plan: Mapped[list | None] = mapped_column(JSON, nullable=True)
    state: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    step_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    tool_call_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    replan_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    rag_call_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    llm_call_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')

    pending_action_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pending_step_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    execution_status_detail: Mapped[str | None] = mapped_column(String(160), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


class InstitutionAgentStep(Base):
    """One step of a persisted assistant run (tool call or RAG retrieval)."""

    __tablename__ = 'institution_agent_steps'
    __table_args__ = (
        UniqueConstraint('run_pk', 'step_id', name='uq_institution_agent_steps_run_step'),
        Index('ix_institution_agent_steps_run_order', 'run_pk', 'step_order'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_pk: Mapped[int] = mapped_column(
        ForeignKey('institution_agent_runs.id', ondelete='CASCADE'),
        nullable=False, index=True,
    )
    step_id: Mapped[str] = mapped_column(String(64), nullable=False)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    action: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='tool',
    )
    tool_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    arguments: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    depends_on: Mapped[list | None] = mapped_column(JSON, nullable=True)
    success_criteria: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_confirmation: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false(),
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='pending', index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, server_default='1')
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=sa.func.now(),
        nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
