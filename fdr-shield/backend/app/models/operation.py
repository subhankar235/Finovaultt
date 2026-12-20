"""Operation Agent persistence models.

Operation, OperationStep, and OperationApproval record the full lifecycle
of operational recovery actions performed by the Operation Agent.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer,
    JSON, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class OperationStatus(str, Enum):
    CREATED = 'created'
    INVESTIGATING = 'investigating'
    DIAGNOSING = 'diagnosing'
    PLANNING = 'planning'
    AWAITING_APPROVAL = 'awaiting_approval'
    APPROVED = 'approved'
    EXECUTING = 'executing'
    VERIFYING = 'verifying'
    RESOLVED = 'resolved'
    PARTIALLY_RESOLVED = 'partially_resolved'
    FAILED = 'failed'
    ESCALATED = 'escalated'
    CANCELLED = 'cancelled'


class OperationRiskLevel(str, Enum):
    READ_ONLY = 'read_only'
    LOW = 'low'
    MEDIUM = 'medium'
    HIGH = 'high'


class OperationStepStatus(str, Enum):
    PENDING = 'pending'
    RUNNING = 'running'
    SUCCEEDED = 'succeeded'
    FAILED = 'failed'
    SKIPPED = 'skipped'
    BLOCKED = 'blocked'


class ApprovalDecision(str, Enum):
    PENDING = 'pending'
    APPROVED = 'approved'
    REJECTED = 'rejected'
    EXPIRED = 'expired'


class Operation(Base):
    """Top-level operation record for the Operation Agent."""

    __tablename__ = 'operations'
    __table_args__ = (
        CheckConstraint(
            "status IN ('created','investigating','diagnosing','planning',"
            "'awaiting_approval','approved','executing','verifying',"
            "'resolved','partially_resolved','failed','escalated','cancelled')",
            name='ck_operation_status',
        ),
        Index('ix_operation_status_created', 'status', 'created_at'),
        Index('ix_operation_incident', 'incident_id'),
        Index('ix_operation_initiator', 'initiator_id', 'initiator_type'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operation_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)

    # Incident reference
    incident_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    incident_severity: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    incident_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Initiator
    initiator_id: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False, index=True)
    initiator_type: Mapped[str] = mapped_column(String(32), nullable=False)  # 'admin' | 'monitoring_agent'

    # Lifecycle
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=OperationStatus.CREATED.value)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default=OperationRiskLevel.LOW.value)
    root_cause: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    diagnosis_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Approval
    approval_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_decision: Mapped[str] = mapped_column(String(16), nullable=False, default=ApprovalDecision.PENDING.value)
    approval_requested_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_decided_by: Mapped[Optional[int]] = mapped_column(ForeignKey('users.id'), nullable=True)
    approval_rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approval_plan_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Execution
    execution_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_executions: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)

    # Timing
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=3600)

    # Observability
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    error_details: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class OperationStep(Base):
    """Individual step within an operation (investigate, plan, execute, verify)."""

    __tablename__ = 'operation_steps'
    __table_args__ = (
        Index('ix_operation_step_operation', 'operation_id', 'step_order'),
        Index('ix_operation_step_status', 'status'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operation_id: Mapped[int] = mapped_column(
        ForeignKey('operations.id', ondelete='CASCADE'), nullable=False, index=True
    )
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    step_name: Mapped[str] = mapped_column(String(100), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default=OperationStepStatus.PENDING.value)
    tool_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    tool_args: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    result: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_class: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class OperationApproval(Base):
    """Approval record for medium/high-risk operations."""

    __tablename__ = 'operation_approvals'
    __table_args__ = (
        UniqueConstraint('operation_id', name='uq_operation_approval'),
        Index('ix_operation_approval_decision', 'decision'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operation_id: Mapped[int] = mapped_column(
        ForeignKey('operations.id', ondelete='CASCADE'), nullable=False, index=True
    )

    requested_by: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False)
    decided_by: Mapped[Optional[int]] = mapped_column(ForeignKey('users.id'), nullable=True)

    decision: Mapped[str] = mapped_column(String(16), nullable=False, default=ApprovalDecision.PENDING.value)
    rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    plan_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    tool_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    tool_args_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class OperationAudit(Base):
    """Append-only audit trail for operation state transitions."""

    __tablename__ = 'operation_audit'
    __table_args__ = (
        Index('ix_operation_audit_operation', 'operation_id', 'created_at'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operation_id: Mapped[int] = mapped_column(
        ForeignKey('operations.id', ondelete='CASCADE'), nullable=False, index=True
    )
    actor_id: Mapped[Optional[int]] = mapped_column(ForeignKey('users.id'), nullable=True)
    actor_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    from_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    details: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    trace_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
