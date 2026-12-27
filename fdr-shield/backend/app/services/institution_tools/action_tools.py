"""Category B - Institutional Action Tools (state-changing).

These tools may change application state. Every action validates:
- Authentication, institution ownership, user permissions
- FDR or case access, required arguments, business rules
- Confirmation requirements, idempotency
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidStateTransition, NotFound, PermissionDenied
from app.models.fdr import FDR
from app.models.workflow import CommandExecution, CorrectionRequest
from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult
from app.services.institution_tools.lookup import scoped_fdr_lookup as _scoped_fdr_lookup


def _parse_int_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _require_confirmation(
    arguments: dict[str, Any], tool_name: str
) -> DispatchResult | None:
    """Check if explicit confirmation is provided for state-changing actions."""
    confirmation_id = arguments.get('_confirmation_id')
    if not confirmation_id:
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='confirmation_required',
            error=f'Action "{tool_name}" requires explicit user confirmation.',
            data={'confirmation_required': True, 'tool_name': tool_name},
        )
    return None


# --- submit_correction ---

async def handle_submit_correction(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    confirmation = _require_confirmation(arguments, 'submit_correction')
    if confirmation:
        return confirmation

    fdr_ref = arguments.get('fdr_ref', '')
    reason = arguments.get('reason', '')
    corrected_fields = arguments.get('corrected_fields', {})

    if not fdr_ref or not reason:
        return DispatchResult(
            success=False,
            tool_name='submit_correction',
            status='invalid_arguments',
            error='fdr_ref and reason are required.',
        )

    fdr = await _scoped_fdr_lookup(session, actor_user.institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='submit_correction',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    # Idempotency: check for existing open correction request
    existing = await session.scalar(
        select(CorrectionRequest).where(
            CorrectionRequest.fdr_id == fdr.id,
            CorrectionRequest.status == 'open',
        )
    )
    if existing:
        return DispatchResult(
            success=False,
            tool_name='submit_correction',
            status='duplicate',
            error='An open correction request already exists for this FDR.',
            data={'correction_id': existing.id},
        )

    from app.services.workflow_state_service import get_or_create_workflow
    workflow = await get_or_create_workflow(session, fdr)
    required_fields = (
        list(corrected_fields.keys()) if isinstance(corrected_fields, dict)
        else list(corrected_fields) if isinstance(corrected_fields, (list, tuple))
        else []
    )
    correction = CorrectionRequest(
        workflow_instance_id=workflow.id,
        fdr_id=fdr.id,
        requested_by=actor_user.id,
        reason=reason,
        required_fields=required_fields,
        status='open',
    )
    session.add(correction)
    await session.flush()

    from app.services import audit_service
    await audit_service.record(
        session, actor_user.id, 'correction_request', correction.id,
        'CORRECTION_SUBMITTED', ip,
        {'fdr_id': [None, fdr.id], 'reason': [None, reason]},
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='submit_correction',
        status='completed',
        data={
            'success': True,
            'correction_id': correction.id,
            'fdr_number': fdr.fdr_number,
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- request_renewal ---

async def handle_request_renewal(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    confirmation = _require_confirmation(arguments, 'request_renewal')
    if confirmation:
        return confirmation

    fdr_ref = arguments.get('fdr_ref', '')
    new_fdr_number = arguments.get('new_fdr_number', '')
    bank_name = arguments.get('bank_name', '')
    amount = arguments.get('amount')

    if not fdr_ref or not new_fdr_number or not bank_name or amount is None:
        return DispatchResult(
            success=False,
            tool_name='request_renewal',
            status='invalid_arguments',
            error='fdr_ref, new_fdr_number, bank_name, and amount are required.',
        )

    fdr = await _scoped_fdr_lookup(session, actor_user.institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='request_renewal',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    from datetime import date as _date, datetime as _datetime, timedelta as _timedelta

    def _coerce_date(value: Any) -> _date | None:
        if isinstance(value, _datetime):
            return value.date()
        if isinstance(value, _date):
            return value
        if isinstance(value, str) and value.strip():
            try:
                return _date.fromisoformat(value.strip()[:10])
            except ValueError:
                return None
        return None

    from app.core.clock import business_today
    issue_date = _coerce_date(arguments.get('issue_date')) or business_today()
    maturity_date = (
        _coerce_date(arguments.get('maturity_date'))
        or issue_date + _timedelta(days=365)
    )

    from app.models.renewal import RenewalRequest
    renewal = RenewalRequest(
        original_fdr_id=fdr.id,
        requested_by=actor_user.id,
        new_fdr_number=new_fdr_number,
        bank_name=bank_name,
        branch=arguments.get('branch', ''),
        amount=amount,
        issue_date=issue_date,
        maturity_date=maturity_date,
        holder=arguments.get('holder', ''),
        reason=arguments.get('reason', ''),
        status='submitted',
    )
    session.add(renewal)
    await session.flush()

    from app.services import audit_service
    await audit_service.record(
        session, actor_user.id, 'renewal_request', renewal.id,
        'RENEWAL_REQUESTED', ip,
        {'original_fdr_id': [None, fdr.id], 'new_fdr_number': [None, new_fdr_number]},
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='request_renewal',
        status='completed',
        data={
            'success': True,
            'renewal_id': renewal.id,
            'fdr_number': fdr.fdr_number,
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- create_release_request ---

async def handle_create_release_request(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    confirmation = _require_confirmation(arguments, 'create_release_request')
    if confirmation:
        return confirmation

    fdr_ref = arguments.get('fdr_ref', '')
    reason = arguments.get('reason', '')

    if not fdr_ref or not reason:
        return DispatchResult(
            success=False,
            tool_name='create_release_request',
            status='invalid_arguments',
            error='fdr_ref and reason are required.',
        )

    fdr = await _scoped_fdr_lookup(session, actor_user.institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='create_release_request',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    # Release requires VERIFIED status (per HLD section 1.5)
    if fdr.trust_badge != 'bank_verified' and fdr.lifecycle_state != 'verified':
        return DispatchResult(
            success=False,
            tool_name='create_release_request',
            status='ineligible',
            error='FDR must be verified before a release request can be created.',
        )

    from app.models.refund_request import RefundRequest
    release = RefundRequest(
        fdr_id=fdr.id,
        requested_by=actor_user.id,
        remarks=reason,
        status='pending',
    )
    session.add(release)
    await session.flush()

    from app.services import audit_service
    await audit_service.record(
        session, actor_user.id, 'refund', release.id,
        'RELEASE_REQUESTED', ip,
        {'fdr_id': [None, fdr.id], 'reason': [None, reason]},
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='create_release_request',
        status='completed',
        data={
            'success': True,
            'release_request_id': release.id,
            'fdr_number': fdr.fdr_number,
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- cancel_release_request ---

async def handle_cancel_release_request(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    confirmation = _require_confirmation(arguments, 'cancel_release_request')
    if confirmation:
        return confirmation

    release_request_id = _parse_int_id(arguments.get('release_request_id'))
    if not release_request_id:
        return DispatchResult(
            success=False,
            tool_name='cancel_release_request',
            status='invalid_arguments',
            error='release_request_id is required.',
        )

    from app.models.refund_request import RefundRequest
    release = await session.get(RefundRequest, release_request_id)
    if not release:
        return DispatchResult(
            success=False,
            tool_name='cancel_release_request',
            status='not_found',
            error='Release request not found.',
        )

    # Verify ownership
    fdr = await session.get(FDR, release.fdr_id)
    if not fdr or fdr.institution_id != actor_user.institution_id:
        return DispatchResult(
            success=False,
            tool_name='cancel_release_request',
            status='unauthorized',
            error='Not authorized to cancel this release request.',
        )

    if release.status not in ('pending', 'submitted', 'under_review'):
        return DispatchResult(
            success=False,
            tool_name='cancel_release_request',
            status='ineligible',
            error='Only pending or under review release requests can be cancelled.',
        )

    old_status = release.status
    release.status = 'cancelled'
    await session.flush()

    from app.services import audit_service
    await audit_service.record(
        session, actor_user.id, 'refund', release.id,
        'RELEASE_CANCELLED', ip,
        {'status': [old_status, 'cancelled']},
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='cancel_release_request',
        status='completed',
        data={'success': True},
    )


# --- upload_corrected_document ---

async def handle_upload_corrected_document(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    fdr_ref = arguments.get('fdr_ref', '')
    if not fdr_ref:
        return DispatchResult(
            success=False,
            tool_name='upload_corrected_document',
            status='invalid_arguments',
            error='fdr_ref is required.',
        )

    fdr = await _scoped_fdr_lookup(session, actor_user.institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='upload_corrected_document',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    # A binary correction file cannot be transferred through a JSON tool call.
    # Do not fabricate a successful upload; direct the caller to the real
    # multipart document endpoint with the resolved server-side identifiers.
    document_type = arguments.get('document_type') or 'fdr_scan'
    return DispatchResult(
        success=False,
        tool_name='upload_corrected_document',
        status='manual_upload_required',
        error=(
            'Corrected document files must be uploaded through the multipart '
            'document API so the scan can be validated and stored.'
        ),
        data={
            'success': False,
            'manual_upload_required': True,
            'fdr_number': fdr.fdr_number,
            'fdr_id': fdr.id,
            'document_type': document_type,
            'upload_endpoint': f'/api/v1/documents/{fdr.id}?doc_type={document_type}',
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- resubmit_case ---

async def handle_resubmit_case(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    confirmation = _require_confirmation(arguments, 'resubmit_case')
    if confirmation:
        return confirmation

    fdr_ref = arguments.get('fdr_ref', '')
    if not fdr_ref:
        return DispatchResult(
            success=False,
            tool_name='resubmit_case',
            status='invalid_arguments',
            error='fdr_ref is required.',
        )

    fdr = await _scoped_fdr_lookup(session, actor_user.institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='resubmit_case',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    # Resubmission moves the FDR back to submitted state for re-verification
    old_state = fdr.lifecycle_state
    fdr.lifecycle_state = 'submitted'
    await session.flush()

    from app.services import audit_service
    await audit_service.record(
        session, actor_user.id, 'fdr', fdr.id,
        'CASE_RESUBMITTED', ip,
        {'lifecycle_state': [old_state, 'submitted']},
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='resubmit_case',
        status='completed',
        data={
            'success': True,
            'fdr_number': fdr.fdr_number,
            'previous_state': old_state,
            'current_state': 'submitted',
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- confirm_action ---

async def handle_confirm_action(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    action_id = _parse_int_id(arguments.get('action_id'))
    if not action_id:
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='invalid_arguments',
            error='action_id must be an integer identifier.',
        )

    cmd = await session.scalar(
        select(CommandExecution).where(
            CommandExecution.id == action_id,
            CommandExecution.user_id == actor_user.id,
        )
    )
    if not cmd:
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='not_found',
            error='Pending action not found.',
        )

    if cmd.status != 'planned':
        if cmd.status in {
            'confirmed', 'scheduled', 'running', 'succeeded',
            'partially_completed', 'blocked',
        }:
            return DispatchResult(
                success=True,
                tool_name='confirm_action',
                status='completed',
                data={
                    'success': True,
                    'action_id': action_id,
                    'status': cmd.status,
                    'already_confirmed': True,
                },
            )
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='ineligible',
            error=f'Action in status "{cmd.status}" cannot be confirmed.',
            data={'action_id': action_id, 'status': cmd.status},
        )

    requested_plan_hash = arguments.get('plan_hash')
    stored_plan_hash = cmd.plan_hash or (cmd.interpreted_plan or {}).get('plan_hash')
    if requested_plan_hash and stored_plan_hash and requested_plan_hash != stored_plan_hash:
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='plan_changed',
            error='The supplied plan_hash does not match the stored plan; re-plan before confirming.',
        )
    plan_hash = requested_plan_hash or stored_plan_hash
    if not plan_hash:
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='invalid_arguments',
            error='Pending action has no plan hash and cannot be confirmed.',
        )

    from app.services import audit_service, command_service
    try:
        await command_service.confirm(session, actor_user, cmd.id, plan_hash)
    except NotFound:
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='not_found',
            error='Pending action not found.',
        )
    except PermissionDenied as exc:
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='unauthorized',
            error=str(exc) or 'Not authorized to confirm this action.',
        )
    except InvalidStateTransition as exc:
        await session.rollback()
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='plan_changed',
            error=str(exc) or 'The action plan changed; re-plan before confirming.',
        )

    await audit_service.record(
        session, actor_user.id, 'command', cmd.id,
        'ACTION_CONFIRMED_VIA_ASSISTANT', ip,
        {'status': ['planned', cmd.status], 'plan_hash': [None, plan_hash]},
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    from app.core.config import get_settings
    if get_settings().celery_task_always_eager:
        from app.services.local_execution_service import run_inline_command_if_enabled
        await run_inline_command_if_enabled(session, cmd.id)
        await session.refresh(cmd)

    return DispatchResult(
        success=True,
        tool_name='confirm_action',
        status='completed',
        data={
            'success': True,
            'action_id': action_id,
            'status': cmd.status,
            'execution_stage': cmd.execution_stage,
            'queued': cmd.status in {'confirmed', 'scheduled', 'running'},
        },
    )


# --- get_action_status ---

async def handle_get_action_status(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    action_id = _parse_int_id(arguments.get('action_id'))
    if not action_id:
        return DispatchResult(
            success=False,
            tool_name='get_action_status',
            status='invalid_arguments',
            error='action_id must be an integer identifier.',
        )

    cmd = await session.scalar(
        select(CommandExecution).where(
            CommandExecution.id == action_id,
            CommandExecution.user_id == actor_user.id,
        )
    )
    if not cmd:
        return DispatchResult(
            success=False,
            tool_name='get_action_status',
            status='not_found',
            error='Action not found.',
        )

    steps_summary = []
    for step in cmd.steps or []:
        if not isinstance(step, dict):
            continue
        steps_summary.append({
            'step': step.get('step'),
            'tool': step.get('tool'),
            'status': step.get('status'),
            'error': step.get('error'),
        })

    return DispatchResult(
        success=True,
        tool_name='get_action_status',
        status='completed',
        data={
            'status': cmd.status,
            'details': {
                'command_id': cmd.id,
                'status': cmd.status,
                'execution_stage': cmd.execution_stage,
                'requires_confirmation': bool(cmd.requires_confirmation),
                'confirmed_at': cmd.confirmed_at.isoformat() if cmd.confirmed_at else None,
                'scheduled_at': cmd.scheduled_at.isoformat() if cmd.scheduled_at else None,
                'queued_at': cmd.queued_at.isoformat() if cmd.queued_at else None,
                'created_at': cmd.created_at.isoformat() if cmd.created_at else None,
                'updated_at': cmd.updated_at.isoformat() if cmd.updated_at else None,
                'result_summary': (cmd.result_summary or '')[:1000],
                'steps': steps_summary,
            },
        },
    )


# --- retry_failed_action ---

async def handle_retry_failed_action(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    confirmation = _require_confirmation(arguments, 'retry_failed_action')
    if confirmation:
        return confirmation

    action_id = _parse_int_id(arguments.get('action_id'))
    if not action_id:
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='invalid_arguments',
            error='action_id must be an integer identifier.',
        )

    cmd = await session.scalar(
        select(CommandExecution).where(
            CommandExecution.id == action_id,
            CommandExecution.user_id == actor_user.id,
        )
    )
    if not cmd:
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='not_found',
            error='Action not found.',
        )

    if cmd.status != 'failed':
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='ineligible',
            error='Only failed actions can be retried.',
            data={'action_id': action_id, 'status': cmd.status},
        )

    stored_plan_hash = cmd.plan_hash or (cmd.interpreted_plan or {}).get('plan_hash')
    if not stored_plan_hash:
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='ineligible',
            error='This failed action has no stored executable plan to retry.',
        )

    # Reset persisted execution state so the real command executor re-runs the
    # approved plan from scratch (no already-completed step is duplicated).
    from datetime import datetime, timezone
    cmd.status = 'planned'
    cmd.execution_stage = 'planned'
    cmd.confirmed_by = None
    cmd.confirmed_at = None
    cmd.queue_name = None
    cmd.queued_at = None
    cmd.claimed_at = None
    cmd.last_heartbeat_at = None
    cmd.worker_identity = None
    cmd.worker_lease_until = None
    cmd.result_summary = None
    cmd.steps = []
    cmd.updated_at = datetime.now(timezone.utc)
    await session.flush()

    from app.services import audit_service, command_service
    try:
        await command_service.confirm(session, actor_user, cmd.id, stored_plan_hash)
    except NotFound:
        await session.rollback()
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='not_found',
            error='Action not found.',
        )
    except PermissionDenied as exc:
        await session.rollback()
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='unauthorized',
            error=str(exc) or 'Not authorized to retry this action.',
        )
    except InvalidStateTransition as exc:
        await session.rollback()
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='plan_changed',
            error=str(exc) or 'The action plan changed; re-plan before retrying.',
        )

    # The original outbox row used the initial execution key; use a distinct
    # key per retry attempt so the transactional outbox dispatches the retry.
    attempt = int(cmd.dispatch_recovery_attempts or 0) + 1
    cmd.dispatch_recovery_attempts = attempt
    retry_key = f'command:{cmd.id}:retry:{attempt}:{stored_plan_hash}'
    from app.services.outbox_service import enqueue as enqueue_outbox
    await enqueue_outbox(
        session, str(cmd.id), 'COMMAND_EXECUTE', {'command_id': cmd.id},
        retry_key,
    )
    await audit_service.record(
        session, actor_user.id, 'command', cmd.id,
        'ACTION_RETRY_QUEUED', ip,
        {'status': ['failed', cmd.status], 'attempt': [attempt - 1, attempt]},
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    from app.core.config import get_settings
    if get_settings().celery_task_always_eager:
        from app.services.local_execution_service import run_inline_command_if_enabled
        await run_inline_command_if_enabled(session, cmd.id)
        await session.refresh(cmd)

    return DispatchResult(
        success=True,
        tool_name='retry_failed_action',
        status='completed',
        data={
            'success': True,
            'action_id': action_id,
            'status': cmd.status,
            'execution_stage': cmd.execution_stage,
            'retry_attempt': attempt,
        },
    )


# --- download_document ---

async def handle_download_document(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    document_id = _parse_int_id(arguments.get('document_id'))
    if not document_id:
        return DispatchResult(
            success=False,
            tool_name='download_document',
            status='invalid_arguments',
            error='document_id must be an integer identifier.',
        )

    from app.models.document import Document
    doc = await session.get(Document, document_id)
    if not doc:
        return DispatchResult(
            success=False,
            tool_name='download_document',
            status='not_found',
            error='Document not found.',
        )

    # Verify institution access through the owning FDR
    fdr = await session.get(FDR, doc.fdr_id)
    if not fdr or fdr.institution_id != actor_user.institution_id:
        return DispatchResult(
            success=False,
            tool_name='download_document',
            status='unauthorized',
            error='Not authorized to download this document.',
        )

    from app.integrations import storage_client
    import asyncio
    try:
        download_url = await asyncio.to_thread(storage_client.presign, doc.s3_key, 300)
    except Exception:
        return DispatchResult(
            success=False,
            tool_name='download_document',
            status='unavailable',
            error='Document storage is currently unavailable.',
        )

    return DispatchResult(
        success=True,
        tool_name='download_document',
        status='completed',
        data={
            'download_url': download_url,
            'document_id': doc.id,
            'doc_type': doc.doc_type,
            'fdr_number': fdr.fdr_number,
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- download_case_report ---

async def handle_download_case_report(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    fdr_ref = arguments.get('fdr_ref', '')
    if not fdr_ref:
        return DispatchResult(
            success=False,
            tool_name='download_case_report',
            status='invalid_arguments',
            error='fdr_ref is required.',
        )

    fdr = await _scoped_fdr_lookup(session, actor_user.institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='download_case_report',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    from app.services import verification_service
    try:
        report = await verification_service.get_report(
            session, fdr.id, institution_id=actor_user.institution_id,
            include_review_assessment=False,
        )
    except NotFound:
        return DispatchResult(
            success=False,
            tool_name='download_case_report',
            status='not_found',
            error='Verification report not found.',
        )

    return DispatchResult(
        success=True,
        tool_name='download_case_report',
        status='completed',
        data={
            'download_url': f'/api/v1/verification/{fdr.id}/report',
            'report_available': True,
            'fdr_number': fdr.fdr_number,
            'trust_badge': report.get('trust_badge'),
            'discrepancy_count': len(report.get('discrepancies') or []),
            'processing': report.get('processing'),
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- download_institution_report ---

async def handle_download_institution_report(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services import dashboard_service
    try:
        metrics = await dashboard_service.institution_metrics(
            session, actor_user.institution_id,
        )
    except Exception:
        return DispatchResult(
            success=False,
            tool_name='download_institution_report',
            status='unavailable',
            error='Institution report data is currently unavailable.',
        )

    return DispatchResult(
        success=True,
        tool_name='download_institution_report',
        status='completed',
        data={
            'download_url': '/api/v1/dashboard/institution',
            'institution_id': actor_user.institution_id,
            'metrics': metrics.model_dump(mode='json') if hasattr(metrics, 'model_dump') else metrics,
        },
    )


# Register all Category B handlers
register_tool_handler('submit_correction', handle_submit_correction)
register_tool_handler('request_renewal', handle_request_renewal)
register_tool_handler('create_release_request', handle_create_release_request)
register_tool_handler('cancel_release_request', handle_cancel_release_request)
register_tool_handler('upload_corrected_document', handle_upload_corrected_document)
register_tool_handler('resubmit_case', handle_resubmit_case)
register_tool_handler('confirm_action', handle_confirm_action)
register_tool_handler('get_action_status', handle_get_action_status)
register_tool_handler('retry_failed_action', handle_retry_failed_action)
register_tool_handler('download_document', handle_download_document)
register_tool_handler('download_case_report', handle_download_case_report)
register_tool_handler('download_institution_report', handle_download_institution_report)
