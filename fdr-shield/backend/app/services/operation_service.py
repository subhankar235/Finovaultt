"""Operation Agent service layer.

Manages the complete operation lifecycle:
- Create operations from incidents or admin requests
- Run the LangGraph orchestration
- Handle approval workflows
- Persist operation state and audit trail
- Provide status and results to the Admin Portal
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import get_client_ip
from app.core.enums import Role
from app.models.user import User
from app.models.operation import (
    Operation, OperationStep, OperationApproval, OperationAudit,
    OperationStatus, OperationRiskLevel, OperationStepStatus, ApprovalDecision,
)
from app.services.audit_service import record as audit_record
from app.services.operation_agent.graph import run_operation_agent_graph
from app.services.operation_agent.state import OperationAgentState

logger = logging.getLogger(__name__)


async def create_operation(
    session: AsyncSession,
    *,
    incident_id: Optional[str] = None,
    incident_severity: Optional[str] = None,
    initiator: User,
    incident_description: str,
    trace_id: Optional[str] = None,
) -> Operation:
    """Create a new operation record."""

    operation_id = f'op-{uuid.uuid4().hex[:12]}'
    if not trace_id:
        trace_id = f'trace-{uuid.uuid4().hex[:16]}'

    # Determine risk level from description keywords
    risk_level = _assess_initial_risk(incident_description)

    op = Operation(
        operation_id=operation_id,
        incident_id=incident_id,
        incident_severity=incident_severity,
        incident_description=incident_description,
        initiator_id=initiator.id,
        initiator_type=initiator.role,
        status=OperationStatus.CREATED.value,
        risk_level=risk_level,
        trace_id=trace_id,
        timeout_seconds=3600,
    )
    session.add(op)
    await session.flush()

    # Create initial audit record
    audit = OperationAudit(
        operation_id=op.id,
        actor_id=initiator.id,
        actor_type=initiator.role,
        from_status=None,
        to_status=OperationStatus.CREATED.value,
        action='OPERATION_CREATED',
        details={'incident_description': incident_description[:500]},
        trace_id=trace_id,
    )
    session.add(audit)
    await session.commit()
    await session.refresh(op)

    logger.info('Operation created: %s (trace=%s)', operation_id, trace_id)
    return op


async def run_operation(
    session: AsyncSession,
    *,
    operation: Operation,
    actor_user: User,
    ip: str = '',
    user_agent: str = '',
) -> dict[str, Any]:
    """Run the Operation Agent LangGraph for the given operation."""

    trace_id = operation.trace_id

    # Build initial state
    state: OperationAgentState = {
        'operation_id': operation.operation_id,
        'incident_id': operation.incident_id,
        'initiator_id': str(actor_user.id),
        'initiator_type': actor_user.role,
        'trace_id': trace_id,
        'incident_description': operation.incident_description or '',
        'requested_action': None,
        'conversation_history': [],
        'incident_context': {},
        'monitoring_evidence': {},
        'investigation_results': [],
        'root_cause': None,
        'diagnosis_summary': None,
        'recovery_plan': {},
        'discovered_tools': [],
        'selected_tools': [],
        'pending_approval': None,
        'human_approval': None,
        'approval_required': False,
        'approval_granted': False,
        'tool_execution_results': [],
        'execution_status': 'pending',
        'verification_results': [],
        'verification_evidence': [],
        'final_report': None,
        'citations': [],
        'errors': [],
        'agent_trace': [],
        'current_agent': 'safety_validation',
        'step_count': 0,
        'max_steps': 20,
        'done': False,
        # Internal context passed to agents
        '_actor_user': actor_user,
        '_session': session,
        '_ip': ip,
        '_user_agent': user_agent,
    }

    # Update operation status to investigating
    operation.status = OperationStatus.INVESTIGATING.value
    operation.started_at = datetime.now(timezone.utc)
    await session.flush()

    # Record audit
    await audit_record(
        session, actor_user.id, 'operation', operation.id,
        'OPERATION_STARTED', ip,
        {'status': [OperationStatus.CREATED.value, OperationStatus.INVESTIGATING.value]},
    )
    await session.commit()

    try:
        # Run the LangGraph
        final_state = await run_operation_agent_graph(
            state,
            thread_id=operation.operation_id,
        )

        # Extract results from final state
        execution_status = final_state.get('execution_status', 'pending')
        tool_results = final_state.get('tool_execution_results', [])
        verification_results = final_state.get('verification_results', [])
        agent_trace = final_state.get('agent_trace', [])
        errors = final_state.get('errors', [])

        # Determine final operation status
        if errors and any('injection' in e.lower() for e in errors):
            final_op_status = OperationStatus.FAILED.value
        elif execution_status == 'awaiting_confirmation':
            final_op_status = OperationStatus.AWAITING_APPROVAL.value
        elif execution_status == 'error':
            final_op_status = OperationStatus.FAILED.value
        elif execution_status == 'partial_failure':
            final_op_status = OperationStatus.PARTIALLY_RESOLVED.value
        else:
            # Check verification results
            verification_passed = all(
                r.get('data', {}).get('verified', False)
                for r in verification_results
                if r.get('success')
            )
            if verification_passed and tool_results:
                final_op_status = OperationStatus.RESOLVED.value
            elif tool_results:
                final_op_status = OperationStatus.PARTIALLY_RESOLVED.value
            else:
                final_op_status = OperationStatus.FAILED.value

        # Update operation
        operation.status = final_op_status
        operation.completed_at = datetime.now(timezone.utc)
        operation.execution_count = (operation.execution_count or 0) + 1
        operation.root_cause = final_state.get('root_cause')
        operation.diagnosis_summary = final_state.get('diagnosis_summary')
        if errors:
            operation.error_details = {'errors': errors}

        # Record final audit
        await audit_record(
            session, actor_user.id, 'operation', operation.id,
            'OPERATION_COMPLETED', ip,
            {
                'status': [operation.status, final_op_status],
                'execution_status': execution_status,
                'tool_results_count': len(tool_results),
                'verification_results_count': len(verification_results),
            },
        )
        await session.commit()
        await session.refresh(operation)

        return {
            'operation_id': operation.operation_id,
            'status': final_op_status,
            'execution_status': execution_status,
            'root_cause': operation.root_cause,
            'diagnosis_summary': operation.diagnosis_summary,
            'tool_results': tool_results,
            'verification_results': verification_results,
            'agent_trace': agent_trace,
            'errors': errors,
            'trace_id': trace_id,
        }

    except Exception as exc:
        logger.exception('Operation agent graph failed.')
        operation.status = OperationStatus.FAILED.value
        operation.completed_at = datetime.now(timezone.utc)
        operation.error_details = {'error': str(exc), 'error_class': type(exc).__name__}
        await session.commit()

        return {
            'operation_id': operation.operation_id,
            'status': OperationStatus.FAILED.value,
            'execution_status': 'error',
            'error': str(exc),
            'error_class': type(exc).__name__,
            'trace_id': trace_id,
        }


async def request_approval(
    session: AsyncSession,
    *,
    operation: Operation,
    actor_user: User,
    plan_hash: str,
    tool_name: str,
    tool_args: dict[str, Any],
    rationale: str,
) -> dict[str, Any]:
    """Request human approval for a medium/high-risk operation."""

    expires_at = datetime.now(timezone.utc) + timedelta(hours=24)

    approval = OperationApproval(
        operation_id=operation.id,
        requested_by=actor_user.id,
        decision=ApprovalDecision.PENDING.value,
        rationale=rationale,
        plan_hash=plan_hash,
        tool_name=tool_name,
        tool_args_hash=str(hash(str(tool_args))) if tool_args else '',
        expires_at=expires_at,
    )
    session.add(approval)

    operation.approval_required = True
    operation.approval_decision = ApprovalDecision.PENDING.value
    operation.approval_requested_at = datetime.now(timezone.utc)
    operation.approval_plan_hash = plan_hash
    operation.status = OperationStatus.AWAITING_APPROVAL.value

    await session.flush()

    await audit_record(
        session, actor_user.id, 'operation_approval', approval.id,
        'APPROVAL_REQUESTED', '',
        {
            'operation_id': operation.operation_id,
            'tool_name': tool_name,
            'rationale': rationale,
        },
    )
    await session.commit()
    await session.refresh(approval)

    return {
        'approval_requested': True,
        'approval_id': approval.id,
        'operation_id': operation.operation_id,
        'expires_at': expires_at.isoformat(),
        'status': OperationStatus.AWAITING_APPROVAL.value,
    }


async def decide_approval(
    session: AsyncSession,
    *,
    operation: Operation,
    approver: User,
    decision: str,
    rationale: Optional[str] = None,
) -> dict[str, Any]:
    """Approve or reject a pending operation approval."""

    if decision not in ('approve', 'reject'):
        raise ValueError('Decision must be "approve" or "reject"')

    approval = await session.scalar(
        select(OperationApproval).where(OperationApproval.operation_id == operation.id)
    )
    if not approval:
        raise ValueError('No pending approval found for this operation')

    if approval.decision != ApprovalDecision.PENDING.value:
        raise ValueError(f'Approval already {approval.decision}')

    if approval.expires_at and approval.expires_at < datetime.now(timezone.utc):
        approval.decision = ApprovalDecision.EXPIRED.value
        approval.decided_at = datetime.now(timezone.utc)
        approval.decided_by = approver.id
        await session.commit()
        return {
            'approved': False,
            'decision': ApprovalDecision.EXPIRED.value,
            'message': 'Approval has expired',
        }

    approval.decision = ApprovalDecision.APPROVED.value if decision == 'approve' else ApprovalDecision.REJECTED.value
    approval.decided_at = datetime.now(timezone.utc)
    approval.decided_by = approver.id
    approval.rationale = rationale or approval.rationale

    operation.approval_decision = approval.decision
    operation.approval_decided_at = datetime.now(timezone.utc)
    operation.approval_decided_by = approver.id

    if decision == 'approve':
        operation.status = OperationStatus.APPROVED.value
    else:
        operation.status = OperationStatus.FAILED.value

    await session.flush()

    await audit_record(
        session, approver.id, 'operation_approval', approval.id,
        f'APPROVAL_{decision.upper()}', '',
        {
            'operation_id': operation.operation_id,
            'decision': decision,
            'rationale': rationale,
        },
    )
    await session.commit()

    return {
        'approved': decision == 'approve',
        'decision': approval.decision,
        'operation_id': operation.operation_id,
        'status': operation.status,
        'decided_at': approval.decided_at.isoformat() if approval.decided_at else None,
    }


async def get_operation_details(
    session: AsyncSession,
    *,
    operation_id: str,
) -> Optional[dict[str, Any]]:
    """Get complete operation details including steps, approval, and audit."""

    op = await session.scalar(
        select(Operation).where(Operation.operation_id == operation_id)
    )
    if not op:
        return None

    # Get steps
    steps = list((await session.scalars(
        select(OperationStep).where(OperationStep.operation_id == op.id)
        .order_by(OperationStep.step_order)
    )).all())

    # Get approval
    approval = await session.scalar(
        select(OperationApproval).where(OperationApproval.operation_id == op.id)
    )

    # Get audit trail
    audit_log = list((await session.scalars(
        select(OperationAudit).where(OperationAudit.operation_id == op.id)
        .order_by(OperationAudit.created_at.desc())
    )).all())

    return {
        'operation_id': op.operation_id,
        'status': op.status,
        'risk_level': op.risk_level,
        'root_cause': op.root_cause,
        'diagnosis_summary': op.diagnosis_summary,
        'incident_id': op.incident_id,
        'incident_severity': op.incident_severity,
        'initiator_id': op.initiator_id,
        'initiator_type': op.initiator_type,
        'approval_required': op.approval_required,
        'approval_decision': op.approval_decision,
        'execution_count': op.execution_count,
        'retry_count': op.retry_count,
        'created_at': op.created_at.isoformat() if op.created_at else None,
        'started_at': op.started_at.isoformat() if op.started_at else None,
        'completed_at': op.completed_at.isoformat() if op.completed_at else None,
        'trace_id': op.trace_id,
        'error_details': op.error_details,
        'steps': [
            {
                'step_order': s.step_order,
                'step_name': s.step_name,
                'agent_name': s.agent_name,
                'status': s.status,
                'tool_name': s.tool_name,
                'result': s.result,
                'error': s.error,
                'started_at': s.started_at.isoformat() if s.started_at else None,
                'completed_at': s.completed_at.isoformat() if s.completed_at else None,
                'duration_ms': s.duration_ms,
            }
            for s in steps
        ],
        'approval': {
            'decision': approval.decision if approval else 'pending',
            'rationale': approval.rationale if approval else None,
            'requested_at': approval.requested_at.isoformat() if approval and approval.requested_at else None,
            'decided_at': approval.decided_at.isoformat() if approval and approval.decided_at else None,
            'decided_by': approval.decided_by if approval else None,
        } if approval else None,
        'audit_trail': [
            {
                'action': a.action,
                'from_status': a.from_status,
                'to_status': a.to_status,
                'actor_type': a.actor_type,
                'created_at': a.created_at.isoformat() if a.created_at else None,
                'details': a.details,
            }
            for a in audit_log
        ],
    }


async def list_operations(
    session: AsyncSession,
    *,
    status: Optional[str] = None,
    initiator_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List operations with optional filtering."""

    query = select(Operation).order_by(Operation.created_at.desc())

    if status:
        query = query.where(Operation.status == status)
    if initiator_id:
        query = query.where(Operation.initiator_id == initiator_id)

    query = query.offset(offset).limit(limit)
    rows = list((await session.scalars(query)).all())

    return [
        {
            'operation_id': op.operation_id,
            'status': op.status,
            'risk_level': op.risk_level,
            'root_cause': op.root_cause,
            'incident_id': op.incident_id,
            'initiator_type': op.initiator_type,
            'approval_decision': op.approval_decision,
            'created_at': op.created_at.isoformat() if op.created_at else None,
            'completed_at': op.completed_at.isoformat() if op.completed_at else None,
        }
        for op in rows
    ]


def _assess_initial_risk(description: str) -> str:
    """Assess initial risk level from incident description."""
    low_desc = description.lower()
    if any(k in low_desc for k in ('restart', 'database', 'production', 'delete', 'modify')):
        return OperationRiskLevel.HIGH.value
    if any(k in low_desc for k in ('requeue', 'retry', 'recover', 'fail', 'stuck')):
        return OperationRiskLevel.MEDIUM.value
    return OperationRiskLevel.LOW.value
