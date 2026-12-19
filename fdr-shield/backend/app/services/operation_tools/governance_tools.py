"""Operation Agent tool handlers - governance tools.

These tools handle planning, approval, audit, and governance for operations.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ApprovalDecision, OperationStatus
from app.models.operation import (
    Operation, OperationApproval, OperationAudit,
)
from app.services.operation_tools.dispatcher import DispatchResult


# ---------------------------------------------------------------------------
# Governance tool handlers
# ---------------------------------------------------------------------------

async def handle_discover_operation_tools(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    from app.services.operation_tools.registry import get_tool_catalog

    category = arguments.get('category')
    risk_level = arguments.get('risk_level')

    catalog = get_tool_catalog()
    if category:
        catalog = [t for t in catalog if t['category'] == category]
    if risk_level:
        catalog = [t for t in catalog if t['risk_level'] == risk_level]

    return DispatchResult(
        success=True,
        tool_name='discover_operation_tools',
        status='completed',
        data={
            'tools': catalog,
            'total_count': len(catalog),
        },
    )


async def handle_validate_recovery_plan(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    plan = arguments.get('plan', {})
    errors = []
    warnings = []

    if not plan.get('problem'):
        errors.append('Plan must identify a problem')
    if not plan.get('proposed_action'):
        errors.append('Plan must specify a proposed action')
    if not plan.get('required_tools'):
        warnings.append('Plan does not specify required tools')
    if not plan.get('verification_procedure'):
        warnings.append('Plan does not specify verification procedure')

    return DispatchResult(
        success=len(errors) == 0,
        tool_name='validate_recovery_plan',
        status='completed',
        data={
            'valid': len(errors) == 0,
            'errors': errors,
            'warnings': warnings,
        },
    )


async def handle_validate_tool_arguments(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    from app.services.operation_tools.registry import get_tool_metadata

    tool_name = arguments.get('tool_name', '')
    tool_args = arguments.get('arguments', {})

    metadata = get_tool_metadata(tool_name)
    if not metadata:
        return DispatchResult(
            success=False,
            tool_name='validate_tool_arguments',
            status='completed',
            data={
                'valid': False,
                'errors': [f'Tool "{tool_name}" is not registered'],
            },
        )

    errors = []
    required = metadata.input_schema.get('required', [])
    for field_name in required:
        if field_name not in tool_args:
            errors.append(f'Missing required argument: {field_name}')

    return DispatchResult(
        success=len(errors) == 0,
        tool_name='validate_tool_arguments',
        status='completed',
        data={
            'valid': len(errors) == 0,
            'errors': errors,
        },
    )


async def handle_check_operation_permissions(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    operation_type = arguments.get('operation_type', '')
    tool_name = arguments.get('tool_name', '')

    from app.services.operation_tools.registry import get_tool_metadata

    metadata = get_tool_metadata(tool_name) if tool_name else None
    required_roles = metadata.required_roles if metadata else ['admin']
    user_role = getattr(actor, 'role', None)

    authorized = user_role in required_roles if required_roles else False

    return DispatchResult(
        success=True,
        tool_name='check_operation_permissions',
        status='completed',
        data={
            'authorized': authorized,
            'required_roles': required_roles,
            'user_roles': [user_role] if user_role else [],
        },
    )


async def handle_classify_operation_risk(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    tool_name = arguments.get('tool_name', '')
    target_scope = arguments.get('target_scope', '')
    side_effects = arguments.get('side_effects', [])

    from app.services.operation_tools.registry import get_tool_metadata

    metadata = get_tool_metadata(tool_name)
    risk_level = metadata.risk_level if metadata else 'medium'

    factors = []
    if target_scope:
        factors.append(f'Target scope: {target_scope}')
    if side_effects:
        factors.append(f'Side effects: {", ".join(side_effects)}')
    if metadata and metadata.side_effect_class == 'destructive':
        factors.append('Destructive side effect class')
    if metadata and metadata.confirmation_required:
        factors.append('Confirmation required')

    requires_approval = risk_level in ('medium', 'high')

    return DispatchResult(
        success=True,
        tool_name='classify_operation_risk',
        status='completed',
        data={
            'risk_level': risk_level,
            'factors': factors,
            'requires_approval': requires_approval,
        },
    )


async def handle_check_approval_requirement(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    tool_name = arguments.get('tool_name', '')
    risk_level = arguments.get('risk_level', '')

    from app.services.operation_tools.registry import get_tool_metadata

    metadata = get_tool_metadata(tool_name)
    required = metadata.confirmation_required if metadata else False
    if risk_level in ('medium', 'high'):
        required = True

    return DispatchResult(
        success=True,
        tool_name='check_approval_requirement',
        status='completed',
        data={
            'approval_required': required,
            'reason': 'Medium or high risk operation requires approval' if required else 'Low risk operation does not require approval',
        },
    )


async def handle_request_human_approval(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    operation_id = arguments.get('operation_id', '')
    rationale = arguments.get('rationale', '')
    plan_hash = arguments.get('plan_hash', '')
    tool_name = arguments.get('tool_name', '')
    tool_args = arguments.get('tool_args', {})

    if not operation_id:
        return DispatchResult(
            success=False,
            tool_name='request_human_approval',
            status='invalid_arguments',
            error='operation_id is required',
        )

    # Find the operation
    from app.models.operation import Operation
    op = await session.scalar(
        select(Operation).where(Operation.operation_id == operation_id)
    )
    if not op:
        return DispatchResult(
            success=False,
            tool_name='request_human_approval',
            status='not_found',
            error=f'Operation {operation_id} not found',
        )

    # Create approval record
    expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
    approval = OperationApproval(
        operation_id=op.id,
        requested_by=actor.id,
        decision=ApprovalDecision.PENDING.value,
        rationale=rationale,
        plan_hash=plan_hash or '',
        tool_name=tool_name or '',
        tool_args_hash=str(hash(str(tool_args))) if tool_args else '',
        expires_at=expires_at,
    )
    session.add(approval)

    # Update operation
    op.approval_required = True
    op.approval_decision = ApprovalDecision.PENDING.value
    op.approval_requested_at = datetime.now(timezone.utc)
    op.approval_plan_hash = plan_hash or ''
    op.status = OperationStatus.AWAITING_APPROVAL.value
    await session.flush()

    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='request_human_approval',
        status='completed',
        data={
            'approval_requested': True,
            'approval_id': approval.id,
            'expires_at': expires_at.isoformat(),
        },
    )


async def handle_get_approval_status(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    operation_id = arguments.get('operation_id', '')
    if not operation_id:
        return DispatchResult(
            success=False,
            tool_name='get_approval_status',
            status='invalid_arguments',
            error='operation_id is required',
        )

    from app.models.operation import Operation, OperationApproval

    op = await session.scalar(
        select(Operation).where(Operation.operation_id == operation_id)
    )
    if not op:
        return DispatchResult(
            success=False,
            tool_name='get_approval_status',
            status='not_found',
            error=f'Operation {operation_id} not found',
        )

    approval = await session.scalar(
        select(OperationApproval).where(OperationApproval.operation_id == op.id)
    )

    return DispatchResult(
        success=True,
        tool_name='get_approval_status',
        status='completed',
        data={
            'approved': op.approval_decision == ApprovalDecision.APPROVED.value,
            'decision': op.approval_decision,
            'decided_at': op.approval_decided_at.isoformat() if op.approval_decided_at else None,
            'decided_by': op.approval_decided_by,
        },
    )


async def handle_validate_idempotency(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    idempotency_key = arguments.get('idempotency_key', '')
    operation_type = arguments.get('operation_type', '')

    if not idempotency_key:
        return DispatchResult(
            success=False,
            tool_name='validate_idempotency',
            status='invalid_arguments',
            error='idempotency_key is required',
        )

    from app.models.operation import Operation
    existing = await session.scalar(
        select(Operation).where(Operation.operation_id == idempotency_key)
    )

    return DispatchResult(
        success=True,
        tool_name='validate_idempotency',
        status='completed',
        data={
            'unique': existing is None,
            'existing_operation_id': existing.operation_id if existing else None,
        },
    )


async def handle_get_operation_status(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    operation_id = arguments.get('operation_id', '')
    if not operation_id:
        return DispatchResult(
            success=False,
            tool_name='get_operation_status',
            status='invalid_arguments',
            error='operation_id is required',
        )

    from app.models.operation import Operation, OperationStep, OperationApproval

    op = await session.scalar(
        select(Operation).where(Operation.operation_id == operation_id)
    )
    if not op:
        return DispatchResult(
            success=False,
            tool_name='get_operation_status',
            status='not_found',
            error=f'Operation {operation_id} not found',
        )

    steps = list((await session.scalars(
        select(OperationStep).where(OperationStep.operation_id == op.id)
        .order_by(OperationStep.step_order)
    )).all())

    approval = await session.scalar(
        select(OperationApproval).where(OperationApproval.operation_id == op.id)
    )

    return DispatchResult(
        success=True,
        tool_name='get_operation_status',
        status='completed',
        data={
            'operation_id': op.operation_id,
            'status': op.status,
            'risk_level': op.risk_level,
            'root_cause': op.root_cause,
            'diagnosis_summary': op.diagnosis_summary,
            'approval_required': op.approval_required,
            'approval_decision': op.approval_decision,
            'execution_count': op.execution_count,
            'retry_count': op.retry_count,
            'progress': {
                'steps_total': len(steps),
                'steps_completed': len([s for s in steps if s.status == 'succeeded']),
                'steps_failed': len([s for s in steps if s.status == 'failed']),
            },
            'results': [
                {
                    'step_order': s.step_order,
                    'step_name': s.step_name,
                    'agent_name': s.agent_name,
                    'status': s.status,
                    'tool_name': s.tool_name,
                    'result': s.result,
                    'error': s.error,
                }
                for s in steps
            ],
            'approval': {
                'decision': approval.decision if approval else 'pending',
                'decided_by': approval.decided_by if approval else None,
                'decided_at': approval.decided_at.isoformat() if approval and approval.decided_at else None,
            } if approval else None,
        },
    )


async def handle_update_operation_status(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    operation_id = arguments.get('operation_id', '')
    new_status = arguments.get('status', '')
    details = arguments.get('details', {})

    if not operation_id or not new_status:
        return DispatchResult(
            success=False,
            tool_name='update_operation_status',
            status='invalid_arguments',
            error='operation_id and status are required',
        )

    from app.models.operation import Operation

    op = await session.scalar(
        select(Operation).where(Operation.operation_id == operation_id)
    )
    if not op:
        return DispatchResult(
            success=False,
            tool_name='update_operation_status',
            status='not_found',
            error=f'Operation {operation_id} not found',
        )

    from_status = op.status
    op.status = new_status
    op.updated_at = datetime.now(timezone.utc)

    if new_status == OperationStatus.RESOLVED.value:
        op.completed_at = datetime.now(timezone.utc)

    await session.flush()

    # Record audit
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='update_operation_status',
        status='completed',
        data={
            'updated': True,
            'operation_id': operation_id,
            'new_status': new_status,
        },
    )


async def handle_record_operation_audit(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    operation_id = arguments.get('operation_id', '')
    action = arguments.get('action', '')
    to_status = arguments.get('to_status', '')
    from_status = arguments.get('from_status')
    details = arguments.get('details', {})
    trace_id = arguments.get('trace_id', '')

    if not operation_id or not action or not to_status:
        return DispatchResult(
            success=False,
            tool_name='record_operation_audit',
            status='invalid_arguments',
            error='operation_id, action, and to_status are required',
        )

    from app.models.operation import Operation, OperationAudit

    op = await session.scalar(
        select(Operation).where(Operation.operation_id == operation_id)
    )
    if not op:
        return DispatchResult(
            success=False,
            tool_name='record_operation_audit',
            status='not_found',
            error=f'Operation {operation_id} not found',
        )

    audit = OperationAudit(
        operation_id=op.id,
        actor_id=actor.id,
        actor_type=getattr(actor, 'role', None),
        from_status=from_status,
        to_status=to_status,
        action=action,
        details=details,
        trace_id=trace_id,
    )
    session.add(audit)
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='record_operation_audit',
        status='completed',
        data={
            'recorded': True,
            'audit_id': audit.id,
        },
    )


async def handle_verify_recovery_result(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    operation_id = arguments.get('operation_id', '')
    step_id = arguments.get('step_id')
    verification_checks = arguments.get('verification_checks', [])

    from app.models.operation import Operation, OperationStep

    op = await session.scalar(
        select(Operation).where(Operation.operation_id == operation_id)
    )
    if not op:
        return DispatchResult(
            success=False,
            tool_name='verify_recovery_result',
            status='not_found',
            error=f'Operation {operation_id} not found',
        )

    checks_passed = 0
    checks_failed = 0
    evidence = []

    for check in verification_checks:
        check_name = check.get('name', 'unknown')
        check_result = check.get('result', 'passed')
        if check_result == 'passed':
            checks_passed += 1
        else:
            checks_failed += 1
        evidence.append({
            'check': check_name,
            'result': check_result,
            'details': check.get('details', {}),
        })

    verified = checks_failed == 0

    return DispatchResult(
        success=True,
        tool_name='verify_recovery_result',
        status='completed',
        data={
            'verified': verified,
            'checks_passed': checks_passed,
            'checks_failed': checks_failed,
            'evidence': evidence,
        },
    )


async def handle_generate_operation_report(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    operation_id = arguments.get('operation_id', '')
    include_evidence = arguments.get('include_evidence', True)

    from app.models.operation import Operation, OperationStep, OperationApproval, OperationAudit

    op = await session.scalar(
        select(Operation).where(Operation.operation_id == operation_id)
    )
    if not op:
        return DispatchResult(
            success=False,
            tool_name='generate_operation_report',
            status='not_found',
            error=f'Operation {operation_id} not found',
        )

    steps = list((await session.scalars(
        select(OperationStep).where(OperationStep.operation_id == op.id)
        .order_by(OperationStep.step_order)
    )).all()) if include_evidence else []

    approval = await session.scalar(
        select(OperationApproval).where(OperationApproval.operation_id == op.id)
    )

    audit_log = list((await session.scalars(
        select(OperationAudit).where(OperationAudit.operation_id == op.id)
        .order_by(OperationAudit.created_at.desc())
    )).all()) if include_evidence else []

    report = {
        'operation_id': op.operation_id,
        'status': op.status,
        'risk_level': op.risk_level,
        'root_cause': op.root_cause,
        'diagnosis_summary': op.diagnosis_summary,
        'initiator_id': op.initiator_id,
        'initiator_type': op.initiator_type,
        'incident_id': op.incident_id,
        'incident_severity': op.incident_severity,
        'approval_required': op.approval_required,
        'approval_decision': op.approval_decision,
        'execution_count': op.execution_count,
        'retry_count': op.retry_count,
        'created_at': op.created_at.isoformat() if op.created_at else None,
        'started_at': op.started_at.isoformat() if op.started_at else None,
        'completed_at': op.completed_at.isoformat() if op.completed_at else None,
        'trace_id': op.trace_id,
    }

    if include_evidence:
        report['steps'] = [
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
        ]
        report['approval'] = {
            'decision': approval.decision if approval else 'pending',
            'rationale': approval.rationale if approval else None,
            'requested_at': approval.requested_at.isoformat() if approval and approval.requested_at else None,
            'decided_at': approval.decided_at.isoformat() if approval and approval.decided_at else None,
        } if approval else None
        report['audit_trail'] = [
            {
                'action': a.action,
                'from_status': a.from_status,
                'to_status': a.to_status,
                'actor_type': a.actor_type,
                'created_at': a.created_at.isoformat() if a.created_at else None,
                'details': a.details,
            }
            for a in audit_log
        ]

    report_id = f'report-{operation_id}-{int(datetime.now(timezone.utc).timestamp())}'

    return DispatchResult(
        success=True,
        tool_name='generate_operation_report',
        status='completed',
        data={
            'report': report,
            'report_id': report_id,
        },
    )


# Register governance handlers
from app.services.operation_tools.dispatcher import register_tool_handler as _reg

_reg('discover_operation_tools', handle_discover_operation_tools)
_reg('validate_recovery_plan', handle_validate_recovery_plan)
_reg('validate_tool_arguments', handle_validate_tool_arguments)
_reg('check_operation_permissions', handle_check_operation_permissions)
_reg('classify_operation_risk', handle_classify_operation_risk)
_reg('check_approval_requirement', handle_check_approval_requirement)
_reg('request_human_approval', handle_request_human_approval)
_reg('get_approval_status', handle_get_approval_status)
_reg('validate_idempotency', handle_validate_idempotency)
_reg('get_operation_status', handle_get_operation_status)
_reg('update_operation_status', handle_update_operation_status)
_reg('record_operation_audit', handle_record_operation_audit)
_reg('verify_recovery_result', handle_verify_recovery_result)
_reg('generate_operation_report', handle_generate_operation_report)
