"""Phase 10 — Institution Assistance Agent (Agent A) Service.

Provides:
- 10.1: Context built server-side from caller's own cases only (institution isolation).
- 10.2: Read-mostly, institution-scoped tools:
       get_case_state, list_required_actions, explain_discrepancy, get_deadlines,
       get_renewal_requirements, get_release_requirements.
- 10.4: Deterministic mapping table for "next action" derived from lifecycle_state.
- 10.5: Guardrails: no authenticity claims ("this FDR is genuine"), no invented values
       ("not found in document" when missing).
- 10.6: DAGMM anomaly surfaces only as "unusual pattern — review suggested", never rejection.

This service now uses the dedicated Institutional AI Assistant LangGraph
with independent INSTITUTION_* LLM configuration (separate from AICTE
Command Center command_llm_* settings).
"""
from __future__ import annotations
from datetime import date, datetime, timedelta, timezone
import json
import re
import time
import uuid
from typing import Any, Dict, List, Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.enums import LifecycleState, Role
from app.core.exceptions import NotFound, PermissionDenied
from app.models.discrepancy import Discrepancy
from app.models.fdr import FDR
from app.models.institution_tool_idempotency import InstitutionToolPendingAction
from app.models.workflow import CorrectionRequest, VerificationRun, WorkflowInstance, WorkflowNodeExecution
from app.core.clock import business_today
import logging
logger = logging.getLogger(__name__)
from app.services.audit_service import record as audit_record
from app.services.institution_agent.graph import run_institution_assistant_graph
from app.services.institution_agent import run_store
from app.services.institution_agent.budget import default_budgets, default_usage
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_conversation_guidance import (
    append_missing_information_note,
    sanitize_user_facing_reply,
)
from app.services import institution_llm_service
from app.services.institution_llm_service import generate_institution_reply
from app.services.institution_tools import dispatch
from app.services.rag_service import assemble_context
from app.services.institution_conversation import (
    save_conversation_message,
    get_conversation_messages,
)


# ---------------------------------------------------------------------------
# Step 10.4: Deterministic Lifecycle Next-Action Mapping Table
# ---------------------------------------------------------------------------

LIFECYCLE_NEXT_ACTIONS: Dict[str, str] = {
    'submitted': 'Wait for AICTE verification; extraction and automated checks are running.',
    'extraction_pending': 'Wait for AICTE verification; document extraction is pending.',
    'extracting': 'Wait for AICTE verification; document extraction is in progress.',
    'validation_pending': 'Automated validation in progress; check back shortly.',
    'validation_failed': 'Upload a corrected FDR document addressing flagged discrepancies.',
    'correction_required': 'Upload a corrected FDR document addressing flagged discrepancies.',
    'awaiting_institution': 'Submit requested corrections or clarification documents to AICTE.',
    'ready_for_scrutiny': 'Under review by AICTE Official. No institution action needed at this time.',
    'under_review': 'Under review by AICTE Official. No institution action needed at this time.',
    'awaiting_official_decision': 'Under review by AICTE Official. No institution action needed at this time.',
    'accepted': 'FDR verified and active in AICTE trust matrix. Monitor maturity date.',
    'renewal_required': 'Submit renewal request with replacement FDR scan before maturity.',
    'renewed': 'FDR successfully renewed. Retain new deposit receipt for records.',
    'release_requested': 'Release request under review by AICTE.',
    'awaiting_release_decision': 'Release request under review by AICTE.',
    'release_approved': 'FDR release approved. Follow instructions for bank encashment.',
    'release_rejected': 'Release request rejected. Review rejection reason or resubmit.',
    'escalated': 'Case escalated for AICTE Bureau review; awaiting administrative decision.',
    'expired': 'FDR has expired. Contact AICTE immediately to submit replacement or regularization.',
    'completed': 'FDR lifecycle completed. Record archived.',
}


def derive_next_action(lifecycle_state: str) -> str:
    """Deterministic lookup: answers about next action match state table 100% on test cases."""
    normalized = (lifecycle_state or 'submitted').lower().strip()
    return LIFECYCLE_NEXT_ACTIONS.get(
        normalized,
        'Wait for AICTE review; check your institution dashboard for status updates.'
    )


# ---------------------------------------------------------------------------
# Step 10.2: Institution-Scoped Tools
# ---------------------------------------------------------------------------

async def _scoped_fdr_lookup(session: AsyncSession, institution_id: int, fdr_ref: str) -> Optional[FDR]:
    """Look up FDR strictly scoped to caller's institution (adversarial IDOR protection).

    Uses the shared exact normalized matcher; partial or ambiguous references
    are never resolved to an arbitrary candidate.
    """
    from app.services.institution_tools.lookup import scoped_fdr_lookup
    return await scoped_fdr_lookup(session, institution_id, fdr_ref)


async def get_case_state(session: AsyncSession, institution_id: int, fdr_ref: str) -> dict:
    """Tool 1: get_case_state for an FDR belonging to the caller's institution."""
    fdr = await _scoped_fdr_lookup(session, institution_id, fdr_ref)
    if not fdr:
        return {'found': False, 'message': f'FDR reference "{fdr_ref}" not found in your institution records.'}

    wf = await session.scalar(
        select(WorkflowInstance).where(WorkflowInstance.fdr_id == fdr.id)
        .order_by(WorkflowInstance.execution_version.desc()).limit(1)
    )
    lifecycle = wf.lifecycle_state if wf else (fdr.lifecycle_state or fdr.status)
    execution = wf.execution_state if wf else fdr.execution_state
    next_action = derive_next_action(lifecycle)

    return {
        'found': True,
        'fdr_number': fdr.fdr_number,
        'bank_name': fdr.bank_name or 'not found in document',
        'amount': float(fdr.amount) if fdr.amount is not None else 'not found in document',
        'maturity_date': fdr.maturity_date.isoformat() if fdr.maturity_date else 'not found in document',
        'lifecycle_state': lifecycle,
        'execution_state': execution,
        'trust_badge': fdr.trust_badge,
        'is_synthetic': fdr.is_synthetic,
        'next_action': next_action,
    }


async def list_required_actions(session: AsyncSession, institution_id: int) -> dict:
    """Tool 2: list_required_actions for caller's institution."""
    query = (
        select(FDR, WorkflowInstance)
        .outerjoin(WorkflowInstance, WorkflowInstance.fdr_id == FDR.id)
        .where(FDR.institution_id == institution_id)
        .order_by(FDR.maturity_date)
    )
    rows = (await session.execute(query.limit(100))).all()
    actions = []
    for fdr, wf in rows:
        lifecycle = wf.lifecycle_state if wf else (fdr.lifecycle_state or fdr.status)
        if lifecycle in {'correction_required', 'validation_failed', 'awaiting_institution', 'renewal_required', 'expired'}:
            actions.append({
                'fdr_number': fdr.fdr_number,
                'is_synthetic': fdr.is_synthetic,
                'lifecycle_state': lifecycle,
                'required_action': derive_next_action(lifecycle),
                'maturity_date': fdr.maturity_date.isoformat() if fdr.maturity_date else None,
            })
    return {'action_count': len(actions), 'required_actions': actions}


async def explain_discrepancy(session: AsyncSession, institution_id: int, fdr_ref: str) -> dict:
    """Tool 3: explain_discrepancy for an FDR belonging to the caller's institution."""
    fdr = await _scoped_fdr_lookup(session, institution_id, fdr_ref)
    if not fdr:
        return {'found': False, 'message': f'FDR "{fdr_ref}" not found in your institution records.'}

    # Query discrepancies
    disc_rows = list((await session.scalars(
        select(Discrepancy).where(Discrepancy.fdr_id == fdr.id)
    )).all())

    # Query correction request
    corr = await session.scalar(
        select(CorrectionRequest).where(
            CorrectionRequest.fdr_id == fdr.id,
            CorrectionRequest.status == 'open'
        ).order_by(CorrectionRequest.id.desc()).limit(1)
    )

    items = []
    for d in disc_rows:
        items.append({
            'field': d.field,
            'declared_value': d.declared_value or 'not found in document',
            'extracted_value': d.extracted_value or 'not found in document',
            'source': d.source,
            'severity': d.severity,
            'resolved': d.resolved,
        })

    explanation = 'No discrepancies recorded.' if not items else f'Found {len(items)} discrepancy observation(s).'
    return {
        'found': True,
        'fdr_number': fdr.fdr_number,
        'is_synthetic': fdr.is_synthetic,
        'discrepancies': items,
        'explanation': explanation,
        'correction_instructions': corr.reason if corr else ('Please upload a clear scanned FDR receipt with matching details.' if items else None),
        'due_at': corr.due_at.isoformat() if corr and corr.due_at else None,
    }


async def get_deadlines(session: AsyncSession, institution_id: int) -> dict:
    """Tool 4: get_deadlines for caller's institution."""
    today = business_today()
    soon = today + timedelta(days=90)
    
    # 1. Maturing FDRs
    fdr_query = select(FDR).where(
        FDR.institution_id == institution_id,
        FDR.maturity_date >= today,
        FDR.maturity_date <= soon
    ).order_by(FDR.maturity_date)
    maturing = list((await session.scalars(fdr_query.limit(50))).all())

    # 2. Open correction requests
    now = datetime.now(timezone.utc)
    corr_query = select(CorrectionRequest, FDR).join(FDR, FDR.id == CorrectionRequest.fdr_id).where(
        FDR.institution_id == institution_id,
        CorrectionRequest.status == 'open',
        CorrectionRequest.due_at.is_not(None)
    ).order_by(CorrectionRequest.due_at)
    corrs = (await session.execute(corr_query.limit(50))).all()

    deadlines = []
    for f in maturing:
        days_left = (f.maturity_date - today).days
        deadlines.append({
            'type': 'maturity',
            'fdr_number': f.fdr_number,
            'is_synthetic': f.is_synthetic,
            'due_date': f.maturity_date.isoformat(),
            'days_remaining': days_left,
            'action': 'Submit renewal request if extending program approval.'
        })
    for c, f in corrs:
        due = c.due_at
        deadlines.append({
            'type': 'correction_sla',
            'fdr_number': f.fdr_number,
            'is_synthetic': f.is_synthetic,
            'due_date': due.isoformat(),
            'action': f'Submit corrected FDR receipt ({c.reason})'
        })

    return {'total_deadlines': len(deadlines), 'deadlines': deadlines}


def get_renewal_requirements() -> dict:
    """Tool 5: AICTE policy on FDR renewals."""
    return {
        'policy_summary': 'AICTE requires FDRs to remain valid throughout program tenure. Renewal must be requested before maturity.',
        'requirements': [
            'Replacement FDR scan issued by a scheduled commercial bank',
            'Joint lien created in favor of the Regional Officer, AICTE',
            'Amount must match or exceed the minimum prescribed corpus',
            'Tenure minimum 5 years or remaining program duration',
            'Bank verification certificate or confirmation letter',
        ],
        'procedure': 'Go to Institution Portal -> FDRs -> Select maturing FDR -> Request Renewal -> Upload new receipt scan.'
    }


def get_release_requirements() -> dict:
    """Tool 6: AICTE policy on FDR release/refund."""
    return {
        'policy_summary': 'Release/refund of FDR corpus is permissible after completion of the statutory lock-in period and regulatory compliance.',
        'requirements': [
            'Mandatory lock-in period (typically 8–10 years) fulfilled',
            'No pending complaints or non-compliance notices from AICTE',
            'Submission of AICTE Approval Bureau clearance',
            'Formal refund application with original bank account details',
        ],
        'procedure': 'Submit Release/Refund Claim in the Portal -> Bureau Review -> Bureau Chief authorized release decision.'
    }


# ---------------------------------------------------------------------------
# Step 10.1 & 10.5: Context Builder & Guardrails
# ---------------------------------------------------------------------------

async def build_institution_context(session: AsyncSession, institution_id: int) -> dict:
    """Context built server-side from the caller's own cases only."""
    cases = list((await session.scalars(
        select(FDR).where(FDR.institution_id == institution_id).order_by(FDR.created_at.desc()).limit(20)
    )).all())

    summaries = []
    for c in cases:
        wf = await session.scalar(
            select(WorkflowInstance).where(WorkflowInstance.fdr_id == c.id)
            .order_by(WorkflowInstance.execution_version.desc()).limit(1)
        )
        lifecycle = wf.lifecycle_state if wf else (c.lifecycle_state or c.status)
        summaries.append({
            'fdr_number': c.fdr_number,
            'bank': c.bank_name or 'not found in document',
            'amount': float(c.amount) if c.amount else 0.0,
            'maturity_date': c.maturity_date.isoformat() if c.maturity_date else 'not found in document',
            'lifecycle_state': lifecycle,
            'next_action': derive_next_action(lifecycle),
            'is_synthetic': c.is_synthetic,
        })

    return {'institution_id': institution_id, 'cases': summaries}


def enforce_guardrails(text: str) -> str:
    """Step 10.5 & 10.6 Guardrails:
    - No authenticity claims: never say 'this FDR is genuine'
    - No invented values: say 'not found in document'
    - DAGMM surfaces only as 'unusual pattern — review suggested', never rejection.
    """
    out = text
    # Guardrail 1: Authenticity claims filter
    out = re.sub(
        r'\b(this\s+(fdr|receipt|document)\s+is\s+(genuine|authentic|valid|verified\s+authentic))\b',
        'the records do not establish authenticity; review the submitted details',
        out,
        flags=re.I
    )
    out = re.sub(
        r'\b100%\s+(genuine|authentic)\b',
        'authenticity is not established by these records',
        out,
        flags=re.I
    )

    # Guardrail 2: Missing fields
    out = re.sub(r'\b(N/A|null|None|unknown)\b', 'not found in document', out)

    # Guardrail 3: DAGMM anomaly note
    out = re.sub(
        r'\b(rejected\s+due\s+to\s+anomaly|fraud\s+detected)\b',
        'unusual pattern — review suggested',
        out,
        flags=re.I
    )

    # Guardrail 4: Never expose internal mechanics (tool/agent/API/JSON/etc.).
    out = sanitize_user_facing_reply(out)
    return out


# ---------------------------------------------------------------------------
# Message Handler Pipeline (LangGraph-based)
# ---------------------------------------------------------------------------

def _is_expired_timestamp(value: Any) -> bool:
    if not value:
        return False
    if getattr(value, 'tzinfo', None) is None:
        value = value.replace(tzinfo=timezone.utc)
    return value < datetime.now(timezone.utc)


def _rag_context_from_state(final_state: dict[str, Any]) -> dict[str, Any]:
    rag_context = final_state.get('rag_context') or {
        'context': '',
        'sources': final_state.get('citations', []),
        'search_results': final_state.get('retrieved_documents', []),
    }
    if not isinstance(rag_context, dict):
        rag_context = {'context': '', 'sources': [], 'search_results': []}
    if not rag_context.get('sources') and final_state.get('citations'):
        rag_context = {**rag_context, 'sources': final_state.get('citations', [])}
    return rag_context


def _next_action_from_results(tool_results: list[dict]) -> Optional[str]:
    for result in tool_results or []:
        if not isinstance(result, dict):
            continue
        data = result.get('data', {})
        if isinstance(data, dict) and data.get('next_action'):
            return data['next_action']
    return None


async def _find_pending_for_token(session: AsyncSession, token: str) -> Optional[InstitutionToolPendingAction]:
    if not token:
        return None
    return await session.scalar(
        select(InstitutionToolPendingAction).where(
            InstitutionToolPendingAction.confirmation_token == token
        )
    )


async def _find_linked_run(session: AsyncSession, pending: InstitutionToolPendingAction, actor_user: Any):
    from app.models.agent_run import InstitutionAgentRun
    if pending is None or pending.id is None:
        return None
    return await session.scalar(
        select(InstitutionAgentRun)
        .where(InstitutionAgentRun.pending_action_id == pending.id)
        .where(InstitutionAgentRun.institution_id == actor_user.institution_id)
        .order_by(InstitutionAgentRun.id.desc())
        .limit(1)
    )


async def _process_confirmation_message(
    session: AsyncSession,
    actor_user: Any,
    message: str,
    conv_id: str,
    trace_id: str,
    confirmation_token: str,
    approved: Optional[bool],
    idempotency_key: Optional[str],
    ip: str,
    user_agent: str = '',
) -> dict:
    """Handle an explicit approve/reject action for a pending tool call.

    Approval executes the exact pending tool/arguments through the central
    dispatcher with the single-use confirmation token. For an autonomous run,
    the saved run state is loaded and resumed from the paused step without
    re-running the planner; remaining steps then continue through the verifier
    and bounded replanner. The planner is never re-invoked for confirmation.
    """
    settings = get_settings()
    pending = await session.scalar(
        select(InstitutionToolPendingAction).where(
            InstitutionToolPendingAction.confirmation_token == confirmation_token
        )
    )
    linked_run = await _find_linked_run(session, pending, actor_user) if pending else None

    tool_results: list[dict] = []
    next_action = None
    fdr_ref = None
    tool_used = pending.tool_name if pending else None
    execution_status_detail = None
    source_tag = 'deterministic-institution-fallback'
    execution_status = 'failed'
    final_state: Optional[dict[str, Any]] = None
    run = linked_run
    reason = None
    requires_confirmation = False
    citations: list[dict] = []

    if pending is None:
        reply = (
            'That confirmation request could not be found or is no longer valid. '
            'Please start the action again.'
        )
        execution_status = 'confirmation_invalid'
        execution_status_detail = 'not_found'
    elif pending.user_id != int(actor_user.id) or pending.institution_id != actor_user.institution_id:
        reply = 'That confirmation request is not valid for your account.'
        execution_status = 'confirmation_unauthorized'
        execution_status_detail = 'not_authorized'
    elif pending.status != 'pending':
        reply = f'That confirmation request has already been {pending.status}.'
        execution_status = 'confirmation_consumed'
        execution_status_detail = pending.status
    elif _is_expired_timestamp(pending.expires_at):
        pending.status = 'expired'
        await session.flush()
        if linked_run is not None:
            try:
                run = await run_store.cancel_run(session, actor_user, linked_run.run_id, ip=ip)
            except Exception:
                logger.warning('Failed to expire linked run.', exc_info=True)
        reply = 'This confirmation request has expired. Please start the action again.'
        execution_status = 'confirmation_expired'
        execution_status_detail = 'expired'
    elif approved is False:
        pending.status = 'rejected'
        pending.consumed_at = datetime.now(timezone.utc)
        await session.flush()
        await audit_record(
            session,
            int(actor_user.id),
            'institution',
            int(actor_user.institution_id),
            'TOOL_CONFIRMATION_REJECTED',
            ip,
            {'tool_name': [None, pending.tool_name]},
            institution_id=actor_user.institution_id,
        )
        if linked_run is not None:
            try:
                run = await run_store.cancel_run(session, actor_user, linked_run.run_id, ip=ip)
            except Exception:
                logger.warning('Failed to cancel linked run after rejection.', exc_info=True)
        reply = (
            f'The requested action "{pending.tool_name}" was rejected and was not executed.'
        )
        execution_status = 'cancelled'
        execution_status_detail = 'rejected'
    elif linked_run is not None and linked_run.autonomy_mode == 'autonomous':
        # --- Resume the exact saved autonomous run without re-planning ---
        saved_state = run_store.state_for_resume(linked_run)
        saved_state.update({
            'autonomy_enabled': True,
            'shadow_mode': False,
            'run_id': linked_run.run_id,
            'run_started_at': time.time(),
            'user_id': str(actor_user.id),
            'institution_id': str(actor_user.institution_id) if actor_user.institution_id else '',
            'conversation_id': conv_id,
            'trace_id': linked_run.trace_id or trace_id,
            'confirmation_message': message,
            'resume_from_confirmation': True,
            'execution_status': 'pending',
            'execution_status_detail': None,
            'pending_confirmation': None,
            'human_approval': {
                'approved': True,
                'confirmation_token': confirmation_token,
                'tool_name': pending.tool_name,
                'arguments': dict(pending.arguments or {}),
                'step_id': linked_run.pending_step_id,
                'pending_action_id': pending.id,
            },
            'budgets': saved_state.get('budgets') or default_budgets(settings),
            '_actor_user': actor_user,
            '_session': session,
            '_ip': ip,
            '_user_agent': user_agent,
            '_idempotency_key': idempotency_key,
            '_trace_id': linked_run.trace_id or trace_id,
        })
        try:
            final_state = await run_institution_assistant_graph(
                saved_state, thread_id=conv_id,
            )
        except Exception as exc:
            logger.exception('Autonomous run resume failed.')
            final_state = {
                **saved_state,
                'errors': list(saved_state.get('errors') or []) + [
                    f'Graph execution failed: {str(exc)}'
                ],
                'execution_status': 'error',
            }
        run = await run_store.find_run_by_id(session, linked_run.run_id) or linked_run
        tool_results = list(final_state.get('tool_execution_results') or [])
        citations = list(final_state.get('citations') or [])
        fdr_ref = final_state.get('fdr_ref') or linked_run.fdr_ref or fdr_ref
        execution_status = final_state.get('execution_status') or ''
        if execution_status in ('', 'pending', 'replanning'):
            execution_status = 'error' if final_state.get('errors') else 'completed'
        execution_status_detail = final_state.get('execution_status_detail')
        requires_confirmation = execution_status == 'awaiting_confirmation'
        next_action = _next_action_from_results(tool_results)
        rag_context = _rag_context_from_state(final_state)
        missing_information = list(final_state.get('missing_information') or [])
        plan_summary_for_reply = run_store.plan_step_summaries(
            final_state.get('agent_plan') or []
        )
        try:
            reply, source_tag = await institution_llm_service.generate_final_grounded_reply(
                question=final_state.get('user_message') or message,
                tool_results=tool_results,
                rag_context=rag_context,
                conversation_history=final_state.get('conversation_history') or [],
                plan_summary=plan_summary_for_reply,
                verification=final_state.get('verification') or None,
                settings=settings,
                capability_context=final_state.get('capability_catalog') or None,
                request_scope=final_state.get('request_scope') or None,
                missing_information=missing_information or None,
            )
        except Exception:
            logger.warning('Final grounded reply generation failed on resume.', exc_info=True)
            reply, source_tag = await generate_institution_reply(
                question=final_state.get('user_message') or message,
                tool_results=tool_results,
                rag_context=rag_context,
                conversation_history=final_state.get('conversation_history') or [],
                capability_context=final_state.get('capability_catalog') or None,
                request_scope=final_state.get('request_scope') or None,
                missing_information=missing_information or None,
            )
        reply = enforce_guardrails(reply)
        if missing_information and not requires_confirmation:
            reply = append_missing_information_note(reply, missing_information)
        final_state['final_answer'] = reply
    else:
        # --- Legacy single-tool confirmation path (unchanged semantics) ---
        stored_args = dict(pending.arguments or {})
        fdr_ref = stored_args.get('fdr_ref')
        dispatch_args = {
            key: value for key, value in stored_args.items()
            if not str(key).startswith('_')
        }
        dispatch_args['_confirmation_id'] = confirmation_token
        if idempotency_key:
            dispatch_args['_idempotency_key'] = idempotency_key

        result = await dispatch(
            session=session,
            tool_name=pending.tool_name,
            arguments=dispatch_args,
            actor_user=actor_user,
            ip=ip,
            trace_id=trace_id,
        )
        tool_results = [result.to_dict()]
        data = result.data if isinstance(result.data, dict) else {}
        next_action = data.get('next_action')
        reply, source_tag = await generate_institution_reply(
            question=message,
            tool_results=tool_results,
        )
        reply = enforce_guardrails(reply)
        if result.success:
            execution_status = 'completed'
            execution_status_detail = None
        else:
            execution_status = 'failed'
            execution_status_detail = result.status
        if linked_run is not None:
            try:
                legacy_state = run_store.state_for_resume(linked_run)
                legacy_state.update({
                    'tool_execution_results': tool_results,
                    'execution_status': execution_status,
                    'execution_status_detail': execution_status_detail,
                    'pending_confirmation': None,
                    'final_answer': reply,
                })
                run = await run_store.finalize_run_state(
                    session,
                    linked_run,
                    legacy_state,
                    final_answer=reply,
                    result={
                        'execution_status': execution_status,
                        'tool_used': tool_used,
                        'tool_results': tool_results,
                    },
                    ip=ip,
                    actor_user=actor_user,
                )
            except Exception:
                logger.warning('Failed to finalize legacy run after confirmation.', exc_info=True)

    reply = enforce_guardrails(reply)

    plan_summary: list[dict[str, Any]] = []
    if final_state is not None and run is not None:
        try:
            run = await run_store.finalize_run_state(
                session,
                run,
                final_state,
                final_answer=reply,
                result={
                    'execution_status': execution_status,
                    'execution_status_detail': execution_status_detail,
                    'tool_used': tool_used,
                    'requires_confirmation': requires_confirmation,
                },
                ip=ip,
                actor_user=actor_user,
            )
        except Exception:
            logger.warning('Failed to finalize autonomous run after confirmation.', exc_info=True)

    if run is not None:
        try:
            plan_summary = run_store.run_to_dict(run).get('plan_summary') or []
        except Exception:
            plan_summary = []

    await save_conversation_message(
        user_id=actor_user.id,
        conversation_id=conv_id,
        role='assistant',
        content=reply,
        metadata={
            'source_tag': source_tag,
            'tool_used': tool_used,
            'execution_status': execution_status,
            'run_id': run.run_id if run is not None else None,
        },
        session=session,
        institution_id=actor_user.institution_id,
        ip=ip,
    )

    return {
        'reply': reply,
        'source_tag': source_tag,
        'tool_used': tool_used,
        'tool_results': tool_results,
        'next_action': next_action,
        'fdr_ref': fdr_ref,
        'execution_status': execution_status,
        'execution_status_detail': execution_status_detail,
        'citations': citations,
        'trace_id': trace_id,
        'conversation_id': conv_id,
        'requires_confirmation': requires_confirmation,
        'run_id': run.run_id if run is not None else None,
        'run_status': run.status if run is not None else None,
        'plan_summary': plan_summary,
    }


async def process_institution_message(
    session: AsyncSession,
    actor_user,
    message: str,
    fdr_ref: Optional[str] = None,
    conversation_id: Optional[str] = None,
    *,
    confirmation_token: Optional[str] = None,
    approved: Optional[bool] = None,
    idempotency_key: Optional[str] = None,
    ip: str = '',
    user_agent: str = '',
) -> dict:
    """Step 10.1: POST /institution/assistant/messages handler.

    Routes the message through the Institutional AI Assistant LangGraph
    with dedicated institutional LLM configuration (separate from AICTE
    Command Center credentials). Every message creates a persisted run; the
    bounded autonomous planner/verifier/replanner pipeline is enabled only
    when ``INSTITUTION_AGENT_AUTONOMY_ENABLED=true``. Shadow mode records a
    proposed autonomous plan alongside the legacy run without executing it.

    All state changes are audited via audit_service.record in the same
    transaction where applicable.
    """
    institution_id = actor_user.institution_id
    if not institution_id:
        raise PermissionDenied('User is not associated with an institution.')

    settings = get_settings()
    trace_id = str(uuid.uuid4())
    user_id = str(actor_user.id)
    conv_id = conversation_id or str(uuid.uuid4())
    autonomy_enabled = bool(getattr(settings, 'institution_agent_autonomy_enabled', False))
    shadow_mode = bool(getattr(settings, 'institution_agent_shadow_mode', False)) and not autonomy_enabled
    autonomy_mode = 'autonomous' if autonomy_enabled else ('legacy_shadow' if shadow_mode else 'legacy')

    # Save the user message to conversation history
    await save_conversation_message(
        user_id=actor_user.id,
        conversation_id=conv_id,
        role='user',
        content=message,
        session=session,
        institution_id=institution_id,
        ip=ip,
    )

    # Explicit approval/rejection of a prepared state-changing action.
    if confirmation_token:
        return await _process_confirmation_message(
            session=session,
            actor_user=actor_user,
            message=message,
            conv_id=conv_id,
            trace_id=trace_id,
            confirmation_token=confirmation_token,
            approved=approved,
            idempotency_key=idempotency_key,
            ip=ip,
            user_agent=user_agent,
        )

    run = await run_store.create_run(
        session,
        actor_user=actor_user,
        conversation_id=conv_id,
        trace_id=trace_id,
        user_message=message,
        fdr_ref=fdr_ref,
        autonomy_mode=autonomy_mode,
        ip=ip,
    )

    budgets = default_budgets(settings)
    # Build initial state for the LangGraph
    state: InstitutionAssistantState = {
        'user_id': user_id,
        'institution_id': str(institution_id),
        'conversation_id': conv_id,
        'trace_id': trace_id,
        'run_id': run.run_id,
        'run_started_at': time.time(),
        'user_message': message,
        'confirmation_message': None,
        'fdr_ref': fdr_ref,
        'conversation_history': [],
        'conversation_summary': '',
        'user_preferences': '',
        'institution_context': {},
        'context_loaded': False,
        'intent': {},
        'resolved_references': {},
        'missing_information': [],
        'execution_plan': {},
        'autonomy_enabled': autonomy_enabled,
        'shadow_mode': shadow_mode,
        'autonomy_shadow_plan': [],
        'agent_plan': [],
        'current_step_index': 0,
        'budgets': budgets,
        'budget_usage': default_usage(),
        'verification': {},
        'replan_decision': None,
        'replan_reason': '',
        'replan_applied': False,
        'clarification_question': None,
        'seen_step_signatures': [],
        'loop_detected': False,
        'loop_reason': None,
        'retrieved_queries': [],
        'discovered_tools': [],
        'selected_tools': [],
        'retrieved_documents': [],
        'retrieved_records': [],
        'evidence': [],
        'rag_context': {'context': '', 'sources': [], 'search_results': []},
        'pending_confirmation': None,
        'human_approval': None,
        'pending_action_id': None,
        'confirmation_step_id': None,
        'resume_from_confirmation': False,
        'tool_execution_results': [],
        'execution_status': 'pending',
        'step_outputs': {},
        'step_results': [],
        'final_answer': '',
        'citations': [],
        'errors': [],
        'agent_trace': [],
        'current_agent': 'safety_validation',
        'step_count': 0,
        'max_steps': budgets['max_steps'],
        'done': False,
        # Internal request context (bound to contextvars by the graph runner)
        '_actor_user': actor_user,
        '_session': session,
        '_ip': ip,
        '_user_agent': user_agent,
        '_idempotency_key': idempotency_key,
    }

    # Run the LangGraph
    try:
        final_state = await run_institution_assistant_graph(state, thread_id=conv_id)
    except Exception as exc:
        logger.exception('LangGraph execution failed.')
        final_state = {**state}
        final_state['errors'] = list(state.get('errors', [])) + [f'Graph execution failed: {str(exc)}']
        final_state['execution_status'] = 'error'

    # Extract results from final state
    tool_results = final_state.get('tool_execution_results', [])
    rag_context = _rag_context_from_state(final_state)
    missing_information = list(final_state.get('missing_information', []) or [])
    requires_confirmation = final_state.get('execution_status') == 'awaiting_confirmation'

    # Link any pending confirmation action created by the legacy path so the
    # run can be inspected/cancelled and exposes pending metadata.
    if requires_confirmation and not final_state.get('pending_action_id'):
        for result in tool_results:
            data = result.get('data') if isinstance(result, dict) else None
            if isinstance(data, dict) and data.get('confirmation_token'):
                pending = await _find_pending_for_token(session, str(data['confirmation_token']))
                if pending is not None:
                    final_state['pending_action_id'] = pending.id
                    plan_steps = final_state.get('agent_plan') or []
                    final_state['confirmation_step_id'] = (
                        run_store._plan_steps_from_state(final_state, run)[0].get('step_id')
                        if not plan_steps and run_store._plan_steps_from_state(final_state, run)
                        else (plan_steps[0].get('step_id') if plan_steps else 's1')
                    )
                    final_state['pending_confirmation'] = {
                        'step_id': final_state['confirmation_step_id'],
                        'tool_name': pending.tool_name,
                        'expires_at': pending.expires_at.isoformat() if pending.expires_at else None,
                    }
                    run.pending_action_id = pending.id
                    run.pending_step_id = final_state['confirmation_step_id']
                break

    # Generate the final answer using the dedicated institutional LLM
    if autonomy_enabled:
        plan_summary_for_reply = run_store.plan_step_summaries(
            final_state.get('agent_plan') or []
        )
        try:
            reply, source_tag = await institution_llm_service.generate_final_grounded_reply(
                question=message,
                tool_results=tool_results,
                rag_context=rag_context,
                conversation_history=final_state.get('conversation_history', []),
                plan_summary=plan_summary_for_reply,
                verification=final_state.get('verification') or None,
                settings=settings,
                capability_context=final_state.get('capability_catalog') or None,
                request_scope=final_state.get('request_scope') or None,
                missing_information=missing_information or None,
            )
        except Exception:
            logger.warning('Final grounded reply generation failed.', exc_info=True)
            reply, source_tag = await generate_institution_reply(
                question=message,
                tool_results=tool_results,
                rag_context=rag_context,
                conversation_history=final_state.get('conversation_history', []),
                capability_context=final_state.get('capability_catalog') or None,
                request_scope=final_state.get('request_scope') or None,
                missing_information=missing_information or None,
            )
    else:
        reply, source_tag = await generate_institution_reply(
            question=message,
            tool_results=tool_results,
            rag_context=rag_context,
            conversation_history=final_state.get('conversation_history', []),
            capability_context=final_state.get('capability_catalog') or None,
            request_scope=final_state.get('request_scope') or None,
            missing_information=missing_information or None,
        )

    # Apply guardrails
    reply = enforce_guardrails(reply)

    if missing_information and not requires_confirmation:
        reply = append_missing_information_note(reply, missing_information)

    next_action = _next_action_from_results(tool_results)

    execution_status = final_state.get('execution_status')
    if execution_status in (None, '', 'pending'):
        execution_status = 'error' if final_state.get('errors') else 'completed'
    final_state['execution_status'] = execution_status
    final_state['final_answer'] = reply
    requires_confirmation = execution_status == 'awaiting_confirmation'

    tool_used = (final_state.get('intent') or {}).get('name')
    response_payload = {
        'reply': reply,
        'source_tag': source_tag,
        'tool_used': tool_used,
        'tool_results': tool_results,
        'next_action': next_action,
        'fdr_ref': final_state.get('resolved_references', {}).get('fdr_ref') or fdr_ref,
        'execution_status': execution_status,
        'execution_status_detail': final_state.get('execution_status_detail'),
        'citations': final_state.get('citations', []),
        'trace_id': trace_id,
        'conversation_id': conv_id,
        'requires_confirmation': requires_confirmation,
    }

    # Save assistant response to conversation history
    await save_conversation_message(
        user_id=actor_user.id,
        conversation_id=conv_id,
        role='assistant',
        content=reply,
        metadata={
            'source_tag': source_tag,
            'tool_used': tool_used,
            'execution_status': execution_status,
            'run_id': run.run_id,
        },
        session=session,
        institution_id=institution_id,
        ip=ip,
    )

    # Persist final run snapshot, terminal status and audit events.
    try:
        run = await run_store.finalize_run_state(
            session,
            run,
            final_state,
            final_answer=reply,
            result=response_payload,
            ip=ip,
            actor_user=actor_user,
        )
        run_dict = run_store.run_to_dict(run)
    except Exception:
        logger.warning('Failed to finalize agent run.', exc_info=True)
        run_dict = {'run_id': run.run_id, 'status': run.status, 'plan_summary': []}

    response_payload.update({
        'run_id': run_dict.get('run_id', run.run_id),
        'run_status': run_dict.get('status', run.status),
        'plan_summary': run_dict.get('plan_summary', []),
    })
    return response_payload


async def cancel_institution_run(
    session: AsyncSession,
    actor_user,
    run_id: str,
    *,
    ip: str = '',
) -> dict:
    """Cancel a run owned by the actor (or an official/admin in the same institution)."""
    try:
        run = await run_store.cancel_run(session, actor_user, run_id, ip=ip)
    except ValueError as exc:
        raise PermissionDenied(str(exc)) from exc
    return run_store.run_to_dict(run)


async def get_institution_run(
    session: AsyncSession,
    actor_user,
    run_id: str,
) -> dict:
    """Return a run visible to the actor (owner or same-institution official/admin)."""
    run = await run_store.get_run_for_actor(session, actor_user, run_id)
    return run_store.run_to_dict(run)
