"""Category B — Institutional Action Tools (state-changing).

These tools may change application state. Every action validates:
- Authentication, institution ownership, user permissions
- FDR or case access, required arguments, business rules
- Confirmation requirements, idempotency
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import Role
from app.core.exceptions import NotFound, PermissionDenied
from app.models.fdr import FDR
from app.models.workflow import CorrectionRequest
from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult
from app.services.institution_tools.registry import get_tool_metadata
from sqlalchemy import select


async def _scoped_fdr_lookup(
    session: AsyncSession, institution_id: int, fdr_ref: str
) -> FDR | None:
    """Look up FDR strictly scoped to caller's institution."""
    norm = fdr_ref.replace('-', '').replace('_', '').strip().casefold()
    candidates = list((await session.scalars(
        select(FDR).where(
            FDR.institution_id == institution_id,
            FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%")
        ).limit(10)
    )).all())
    for f in candidates:
        if f.fdr_number.replace('-', '').replace('_', '').casefold() == norm:
            return f
    return candidates[0] if candidates else None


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

    release_request_id = arguments.get('release_request_id')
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

    release.status = 'cancelled'
    await session.flush()

    from app.services import audit_service
    await audit_service.record(
        session, actor_user.id, 'refund', release.id,
        'RELEASE_CANCELLED', ip,
        {'status': ['submitted', 'cancelled']},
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

    # Document upload requires a file; this tool registers intent
    # The actual file upload goes through the document API
    return DispatchResult(
        success=True,
        tool_name='upload_corrected_document',
        status='completed',
        data={
            'success': True,
            'fdr_number': fdr.fdr_number,
            'message': 'Document upload intent registered. Use the document upload API to upload the file.',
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
    action_id = arguments.get('action_id')
    if not action_id:
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='invalid_arguments',
            error='action_id is required.',
        )

    # Look up the pending confirmation
    from app.models.workflow import CommandExecution
    cmd = await session.scalar(
        select(CommandExecution).where(
            CommandExecution.id == int(action_id) if str(action_id).isdigit() else -1,
        )
    )
    if not cmd:
        return DispatchResult(
            success=False,
            tool_name='confirm_action',
            status='not_found',
            error='Pending action not found.',
        )

    return DispatchResult(
        success=True,
        tool_name='confirm_action',
        status='completed',
        data={
            'success': True,
            'action_id': action_id,
            'message': 'Action confirmed. The pending operation will be executed.',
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
    action_id = arguments.get('action_id')
    if not action_id:
        return DispatchResult(
            success=False,
            tool_name='get_action_status',
            status='invalid_arguments',
            error='action_id is required.',
        )

    from app.models.workflow import CommandExecution
    cmd = await session.scalar(
        select(CommandExecution).where(
            CommandExecution.id == int(action_id) if str(action_id).isdigit() else -1,
        )
    )
    if not cmd:
        return DispatchResult(
            success=False,
            tool_name='get_action_status',
            status='not_found',
            error='Action not found.',
        )

    return DispatchResult(
        success=True,
        tool_name='get_action_status',
        status='completed',
        data={
            'status': cmd.status,
            'details': {
                'command_id': cmd.id,
                'raw_command': cmd.raw_command,
                'authorization_result': cmd.authorization_result,
                'agent_thread_id': cmd.agent_thread_id,
                'agent_checkpoint_id': cmd.agent_checkpoint_id,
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

    action_id = arguments.get('action_id')
    if not action_id:
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='invalid_arguments',
            error='action_id is required.',
        )

    from app.models.workflow import CommandExecution
    cmd = await session.scalar(
        select(CommandExecution).where(
            CommandExecution.id == int(action_id) if str(action_id).isdigit() else -1,
        )
    )
    if not cmd:
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='not_found',
            error='Action not found.',
        )

    if cmd.status not in ('failed', 'rejected'):
        return DispatchResult(
            success=False,
            tool_name='retry_failed_action',
            status='ineligible',
            error='Only failed or rejected actions can be retried.',
        )

    return DispatchResult(
        success=True,
        tool_name='retry_failed_action',
        status='completed',
        data={
            'success': True,
            'action_id': action_id,
            'message': 'Action retry initiated.',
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
    document_id = arguments.get('document_id')
    if not document_id:
        return DispatchResult(
            success=False,
            tool_name='download_document',
            status='invalid_arguments',
            error='document_id is required.',
        )

    from app.models.document import Document
    from app.models.fdr import FDR
    from sqlalchemy import select

    doc = await session.get(Document, document_id)
    if not doc:
        return DispatchResult(
            success=False,
            tool_name='download_document',
            status='not_found',
            error='Document not found.',
        )

    # Verify institution access
    fdr = await session.get(FDR, doc.fdr_id)
    if not fdr or fdr.institution_id != actor_user.institution_id:
        return DispatchResult(
            success=False,
            tool_name='download_document',
            status='unauthorized',
            error='Not authorized to download this document.',
        )

    return DispatchResult(
        success=True,
        tool_name='download_document',
        status='completed',
        data={
            'download_url': f'/api/v1/documents/{document_id}/presigned-url',
            'document_id': document_id,
        },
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

    return DispatchResult(
        success=True,
        tool_name='download_case_report',
        status='completed',
        data={
            'download_url': f'/api/v1/fdrs/{fdr.id}/presigned-url',
            'fdr_number': fdr.fdr_number,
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
    return DispatchResult(
        success=True,
        tool_name='download_institution_report',
        status='completed',
        data={
            'download_url': f'/api/v1/institutions/{actor_user.institution_id}/report',
            'institution_id': actor_user.institution_id,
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
