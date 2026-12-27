"""Category A — FDR and Case Information Tools (read-only).

These tools provide accurate, institution-scoped information using existing
business services. All operations are read-only and scoped to the caller's
institution.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult
from app.services.institution_tools.lookup import scoped_fdr_lookup
from app.services.institution_tools.registry import get_tool_metadata


async def _run_tool(
    *,
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
    tool_name: str,
    fn,
    **extra_kwargs,
) -> DispatchResult:
    """Common wrapper for Category A tools."""
    metadata = get_tool_metadata(tool_name)
    result = await fn(
        session=session,
        institution_id=actor_user.institution_id,
        **extra_kwargs,
        **arguments,
    )
    return DispatchResult(
        success=True,
        tool_name=tool_name,
        status='completed',
        data=result,
        source_references=_extract_sources(result),
    )


def _extract_sources(result: dict) -> list[dict]:
    """Extract source references from a tool result."""
    sources = []
    if isinstance(result, dict):
        if result.get('fdr_number'):
            sources.append({
                'type': 'fdr',
                'reference': result['fdr_number'],
            })
        if result.get('discrepancies'):
            for d in result['discrepancies']:
                sources.append({
                    'type': 'discrepancy',
                    'field': d.get('field', ''),
                    'severity': d.get('severity', ''),
                })
    return sources


# --- Tool 1: get_case_state ---

async def handle_get_case_state(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_assistant_service import get_case_state as _get_case_state
    fdr_ref = arguments.get('fdr_ref', '')
    result = await _get_case_state(session, actor_user.institution_id, fdr_ref)
    return DispatchResult(
        success=result.get('found', False),
        tool_name='get_case_state',
        status='completed' if result.get('found') else 'not_found',
        data=result,
        source_references=[{'type': 'fdr', 'reference': fdr_ref}] if result.get('found') else [],
    )


# --- Tool 2: search_institution_fdrs ---

async def handle_search_institution_fdrs(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.fdr import FDR
    from sqlalchemy import select

    institution_id = actor_user.institution_id
    stmt = select(FDR).where(FDR.institution_id == institution_id)

    if arguments.get('status'):
        stmt = stmt.where(FDR.lifecycle_state == arguments['status'])
    if arguments.get('bank_name'):
        stmt = stmt.where(FDR.bank_name.ilike(f"%{arguments['bank_name']}%"))
    if arguments.get('min_amount') is not None:
        stmt = stmt.where(FDR.amount >= arguments['min_amount'])
    if arguments.get('max_amount') is not None:
        stmt = stmt.where(FDR.amount <= arguments['max_amount'])

    limit = min(arguments.get('limit', 50), 100)
    stmt = stmt.limit(limit)

    rows = list((await session.scalars(stmt)).all())
    records = []
    for fdr in rows:
        records.append({
            'fdr_number': fdr.fdr_number,
            'bank_name': fdr.bank_name,
            'amount': float(fdr.amount) if fdr.amount else None,
            'issue_date': fdr.issue_date.isoformat() if fdr.issue_date else None,
            'maturity_date': fdr.maturity_date.isoformat() if fdr.maturity_date else None,
            'lifecycle_state': fdr.lifecycle_state,
            'trust_badge': fdr.trust_badge,
            'is_synthetic': fdr.is_synthetic,
        })

    return DispatchResult(
        success=True,
        tool_name='search_institution_fdrs',
        status='completed',
        data={
            'total_count': len(records),
            'records': records,
        },
        source_references=[{'type': 'fdr', 'reference': r['fdr_number']} for r in records[:10]],
    )


# --- Tool 3: list_required_actions ---

async def handle_list_required_actions(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_assistant_service import list_required_actions as _list_required_actions
    result = await _list_required_actions(session, actor_user.institution_id)
    return DispatchResult(
        success=True,
        tool_name='list_required_actions',
        status='completed',
        data=result,
    )


# --- Tool 4: get_fdr_timeline ---

async def handle_get_fdr_timeline(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.workflow import WorkflowEvent, WorkflowInstance
    from app.models.fdr import FDR
    from sqlalchemy import select

    fdr_ref = arguments.get('fdr_ref', '')
    institution_id = actor_user.institution_id

    # Find the FDR using an exact normalized, institution-scoped match.
    fdr = await scoped_fdr_lookup(session, institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='get_fdr_timeline',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )
    wf = await session.scalar(
        select(WorkflowInstance).where(WorkflowInstance.fdr_id == fdr.id)
        .order_by(WorkflowInstance.execution_version.desc()).limit(1)
    )

    events = []
    if wf:
        event_rows = list((await session.scalars(
            select(WorkflowEvent).where(WorkflowEvent.workflow_instance_id == wf.id)
            .order_by(WorkflowEvent.received_at.desc()).limit(50)
        )).all())
        for e in event_rows:
            events.append({
                'event_type': e.event_type,
                'received_at': e.received_at.isoformat() if e.received_at else None,
                'payload': e.payload,
            })

    return DispatchResult(
        success=True,
        tool_name='get_fdr_timeline',
        status='completed',
        data={
            'found': True,
            'fdr_number': fdr.fdr_number,
            'events': events,
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- Tool 5: get_fdr_document_summary ---

async def handle_get_fdr_document_summary(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.document import Document
    from app.models.fdr import FDR
    from sqlalchemy import select

    fdr_ref = arguments.get('fdr_ref', '')
    institution_id = actor_user.institution_id

    fdr = await scoped_fdr_lookup(session, institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='get_fdr_document_summary',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )
    docs = list((await session.scalars(
        select(Document).where(Document.fdr_id == fdr.id).order_by(Document.version_no.desc())
    )).all())

    documents = []
    for d in docs:
        documents.append({
            'document_id': d.id,
            'doc_type': d.doc_type,
            'version_no': d.version_no,
            'uploaded_by': d.uploaded_by,
            'content_type': d.content_type,
        })

    return DispatchResult(
        success=True,
        tool_name='get_fdr_document_summary',
        status='completed',
        data={
            'found': True,
            'fdr_number': fdr.fdr_number,
            'documents': documents,
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- Tool 6: explain_discrepancy ---

async def handle_explain_discrepancy(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_assistant_service import explain_discrepancy as _explain_discrepancy
    fdr_ref = arguments.get('fdr_ref', '')
    result = await _explain_discrepancy(session, actor_user.institution_id, fdr_ref)
    return DispatchResult(
        success=result.get('found', False),
        tool_name='explain_discrepancy',
        status='completed' if result.get('found') else 'not_found',
        data=result,
        source_references=[{'type': 'fdr', 'reference': fdr_ref}] if result.get('found') else [],
    )


# --- Tool 7: get_correction_request ---

async def handle_get_correction_request(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.workflow import CorrectionRequest
    from app.models.fdr import FDR
    from sqlalchemy import select

    fdr_ref = arguments.get('fdr_ref', '')
    institution_id = actor_user.institution_id

    fdr = await scoped_fdr_lookup(session, institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='get_correction_request',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )
    corr = await session.scalar(
        select(CorrectionRequest).where(CorrectionRequest.fdr_id == fdr.id)
        .order_by(CorrectionRequest.id.desc()).limit(1)
    )

    if not corr:
        return DispatchResult(
            success=True,
            tool_name='get_correction_request',
            status='completed',
            data={
                'found': False,
                'fdr_number': fdr.fdr_number,
                'message': 'No correction request found for this FDR.',
            },
        )

    return DispatchResult(
        success=True,
        tool_name='get_correction_request',
        status='completed',
        data={
            'found': True,
            'fdr_number': fdr.fdr_number,
            'correction_request': {
                'id': corr.id,
                'reason': corr.reason,
                'status': corr.status,
                'due_at': corr.due_at.isoformat() if corr.due_at else None,
                'required_fields': corr.required_fields,
            },
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- Tool 8: get_deadlines ---

async def handle_get_deadlines(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_assistant_service import get_deadlines as _get_deadlines
    result = await _get_deadlines(session, actor_user.institution_id)
    return DispatchResult(
        success=True,
        tool_name='get_deadlines',
        status='completed',
        data=result,
    )


# --- Tool 9: get_institution_action_summary ---

async def handle_get_institution_action_summary(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.fdr import FDR
    from sqlalchemy import select, func

    institution_id = actor_user.institution_id
    total = await session.scalar(
        select(func.count(FDR.id)).where(FDR.institution_id == institution_id)
    )

    # Group by lifecycle state
    state_counts = {}
    rows = (await session.execute(
        select(FDR.lifecycle_state, func.count(FDR.id))
        .where(FDR.institution_id == institution_id)
        .group_by(FDR.lifecycle_state)
    )).all()
    for state, count in rows:
        state_counts[state or 'unknown'] = count

    return DispatchResult(
        success=True,
        tool_name='get_institution_action_summary',
        status='completed',
        data={
            'summary': {
                'total_fdrs': total or 0,
                'by_lifecycle_state': state_counts,
                'institution_id': institution_id,
            },
        },
    )


# --- Tool 10: get_case_exceptions ---

async def handle_get_case_exceptions(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.workflow import ExceptionItem, WorkflowInstance
    from app.models.fdr import FDR
    from sqlalchemy import select

    institution_id = actor_user.institution_id
    rows = (await session.execute(
        select(ExceptionItem, FDR.fdr_number)
        .join(WorkflowInstance, WorkflowInstance.id == ExceptionItem.workflow_instance_id)
        .join(FDR, FDR.id == WorkflowInstance.fdr_id)
        .where(FDR.institution_id == institution_id)
        .order_by(ExceptionItem.created_at.desc()).limit(50)
    )).all()

    exceptions = []
    for e, fdr_number in rows:
        exceptions.append({
            'id': e.id,
            'fdr_number': fdr_number,
            'reason_code': e.reason_code,
            'priority': e.priority,
            'status': e.status,
            'due_at': e.due_at.isoformat() if e.due_at else None,
        })

    return DispatchResult(
        success=True,
        tool_name='get_case_exceptions',
        status='completed',
        data={
            'exceptions': exceptions,
        },
    )


# --- Tool 11: get_fdr_risk_summary ---

async def handle_get_fdr_risk_summary(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.discrepancy import Discrepancy
    from app.models.fdr import FDR
    from sqlalchemy import func, select

    fdr_ref = arguments.get('fdr_ref', '')
    institution_id = actor_user.institution_id

    fdr = await scoped_fdr_lookup(session, institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='get_fdr_risk_summary',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    disc_count = await session.scalar(
        select(func.count(Discrepancy.id))
        .where(Discrepancy.fdr_id == fdr.id)
    )

    high_severity = await session.scalar(
        select(func.count(Discrepancy.id))
        .where(Discrepancy.fdr_id == fdr.id)
        .where(Discrepancy.severity == 'high')
    )

    return DispatchResult(
        success=True,
        tool_name='get_fdr_risk_summary',
        status='completed',
        data={
            'found': True,
            'fdr_number': fdr.fdr_number,
            'risk_summary': {
                'trust_badge': fdr.trust_badge,
                'lifecycle_state': fdr.lifecycle_state,
                'discrepancy_count': disc_count or 0,
                'high_severity_count': high_severity or 0,
                'is_synthetic': fdr.is_synthetic,
            },
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- Tool 12: get_fdr_trust_summary ---

async def handle_get_fdr_trust_summary(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.fdr import FDR
    from sqlalchemy import select

    fdr_ref = arguments.get('fdr_ref', '')
    institution_id = actor_user.institution_id

    fdr = await scoped_fdr_lookup(session, institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='get_fdr_trust_summary',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )
    return DispatchResult(
        success=True,
        tool_name='get_fdr_trust_summary',
        status='completed',
        data={
            'found': True,
            'fdr_number': fdr.fdr_number,
            'trust_summary': {
                'trust_badge': fdr.trust_badge,
                'verification_level': fdr.verification_level,
                'lifecycle_state': fdr.lifecycle_state,
                'is_synthetic': fdr.is_synthetic,
            },
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- Tool 13: get_maturity_forecast ---

async def handle_get_maturity_forecast(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.fdr import FDR
    from app.core.clock import business_today
    from datetime import timedelta
    from sqlalchemy import select

    institution_id = actor_user.institution_id
    days_ahead = min(arguments.get('days_ahead', 90), 365)

    today = business_today()
    soon = today + timedelta(days=days_ahead)

    rows = list((await session.scalars(
        select(FDR).where(
            FDR.institution_id == institution_id,
            FDR.maturity_date >= today,
            FDR.maturity_date <= soon,
        ).order_by(FDR.maturity_date).limit(100)
    )).all())

    forecast = []
    for f in rows:
        days_left = (f.maturity_date - today).days
        forecast.append({
            'fdr_number': f.fdr_number,
            'maturity_date': f.maturity_date.isoformat(),
            'days_remaining': days_left,
            'amount': float(f.amount) if f.amount else None,
            'bank_name': f.bank_name,
            'lifecycle_state': f.lifecycle_state or f.status,
        })

    return DispatchResult(
        success=True,
        tool_name='get_maturity_forecast',
        status='completed',
        data={
            'forecast': forecast,
        },
    )


# --- Tool 14: get_institution_dashboard_summary ---

async def handle_get_institution_dashboard_summary(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.fdr import FDR
    from sqlalchemy import select, func

    institution_id = actor_user.institution_id
    total = await session.scalar(
        select(func.count(FDR.id)).where(FDR.institution_id == institution_id)
    )

    verified = await session.scalar(
        select(func.count(FDR.id))
        .where(FDR.institution_id == institution_id)
        .where(FDR.trust_badge == 'bank_verified')
    )

    mismatch = await session.scalar(
        select(func.count(FDR.id))
        .where(FDR.institution_id == institution_id)
        .where(FDR.trust_badge == 'mismatch')
    )

    return DispatchResult(
        success=True,
        tool_name='get_institution_dashboard_summary',
        status='completed',
        data={
            'dashboard': {
                'total_fdrs': total or 0,
                'verified_count': verified or 0,
                'mismatch_count': mismatch or 0,
                'institution_id': institution_id,
            },
        },
    )


# --- Tool 15: get_renewal_requirements ---

async def handle_get_renewal_requirements(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_assistant_service import get_renewal_requirements as _get_renewal_requirements
    result = _get_renewal_requirements()
    return DispatchResult(
        success=True,
        tool_name='get_renewal_requirements',
        status='completed',
        data=result,
    )


# --- Tool 16: get_release_requirements ---

async def handle_get_release_requirements(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_assistant_service import get_release_requirements as _get_release_requirements
    result = _get_release_requirements()
    return DispatchResult(
        success=True,
        tool_name='get_release_requirements',
        status='completed',
        data=result,
    )


async def _policy_semantic_search(session, **kwargs) -> tuple[list[dict], str | None]:
    """Run policy semantic search, turning configuration/runtime errors into an
    honest unavailable signal instead of crashing the request."""
    import logging

    from app.services.rag_service import semantic_search

    try:
        results = await semantic_search(session, **kwargs)
        return list(results or []), None
    except Exception as exc:
        logging.getLogger(__name__).warning(
            'Policy RAG search unavailable: %s', type(exc).__name__,
        )
        return [], 'RAG policy retrieval is currently unavailable.'

# --- Tool 17: get_policy_document ---

async def handle_get_policy_document(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    policy_ref = arguments.get('policy_ref', '')
    results, retrieval_error = await _policy_semantic_search(
        session,
        query_text=policy_ref,
        document_type='policy',
        source_type='policy',
        top_k=5,
    )

    if retrieval_error:
        return DispatchResult(
            success=False,
            tool_name='get_policy_document',
            status='unavailable',
            error=retrieval_error,
            data={'found': False, 'policy_ref': policy_ref},
        )

    return DispatchResult(
        success=len(results) > 0,
        tool_name='get_policy_document',
        status='completed' if results else 'not_found',
        data={
            'found': len(results) > 0,
            'policy_ref': policy_ref,
            'content': '\n'.join(r['content'] for r in results[:3]) if results else '',
        },
        source_references=[{'type': 'policy', 'reference': r.get('source_reference', '')} for r in results],
    )


# --- Tool 18: get_policy_clause ---

async def handle_get_policy_clause(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    policy_ref = arguments.get('policy_ref', '')
    clause_id = arguments.get('clause_id', '')
    results, retrieval_error = await _policy_semantic_search(
        session,
        query_text=f'{policy_ref} {clause_id}',
        document_type='policy',
        source_type='policy',
        top_k=5,
    )

    if retrieval_error:
        return DispatchResult(
            success=False,
            tool_name='get_policy_clause',
            status='unavailable',
            error=retrieval_error,
            data={'found': False, 'policy_ref': policy_ref, 'clause_id': clause_id},
        )

    return DispatchResult(
        success=len(results) > 0,
        tool_name='get_policy_clause',
        status='completed' if results else 'not_found',
        data={
            'found': len(results) > 0,
            'policy_ref': policy_ref,
            'clause_id': clause_id,
            'clause': {'content': results[0]['content']} if results else None,
        },
        source_references=[{'type': 'policy_clause', 'reference': clause_id}] if results else [],
    )


# --- Tool 19: get_submission_requirements ---

async def handle_get_submission_requirements(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    results, retrieval_error = await _policy_semantic_search(
        session,
        query_text='submission requirements FDR documents',
        document_type='policy',
        source_type='policy',
        top_k=5,
    )

    if results:
        return DispatchResult(
            success=True,
            tool_name='get_submission_requirements',
            status='completed',
            data={
                'retrieval_status': 'rag',
                'requirements': [r['content'] for r in results],
            },
            source_references=[{'type': 'policy', 'reference': r.get('source_reference', '')} for r in results],
        )

    return DispatchResult(
        success=True,
        tool_name='get_submission_requirements',
        status='completed',
        data={
            'retrieval_status': 'deterministic_fallback',
            'retrieval_note': retrieval_error or 'No policy documents are indexed yet.',
            'requirements': [
                'FDR scan issued by a scheduled commercial bank',
                'Joint lien in favor of Regional Officer, AICTE',
                'Amount matching minimum prescribed corpus',
                'Bank verification certificate',
            ],
        },
        source_references=[],
    )


# --- Tool 20: get_institution_profile ---

async def handle_get_institution_profile(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.institution import Institution
    from sqlalchemy import select

    institution_id = actor_user.institution_id
    inst = await session.get(Institution, institution_id)

    if not inst:
        return DispatchResult(
            success=False,
            tool_name='get_institution_profile',
            status='not_found',
            error='Institution not found.',
        )

    return DispatchResult(
        success=True,
        tool_name='get_institution_profile',
        status='completed',
        data={
            'profile': {
                'id': inst.id,
                'aicte_id': inst.aicte_id,
                'name': inst.name,
                'state': inst.state,
                'head_name': inst.head_name,
                'contact_email': inst.contact_email,
                'contact_phone': inst.contact_phone,
            },
        },
    )


# Register all Category A handlers
register_tool_handler('get_case_state', handle_get_case_state)
register_tool_handler('search_institution_fdrs', handle_search_institution_fdrs)
register_tool_handler('list_required_actions', handle_list_required_actions)
register_tool_handler('get_fdr_timeline', handle_get_fdr_timeline)
register_tool_handler('get_fdr_document_summary', handle_get_fdr_document_summary)
register_tool_handler('explain_discrepancy', handle_explain_discrepancy)
register_tool_handler('get_correction_request', handle_get_correction_request)
register_tool_handler('get_deadlines', handle_get_deadlines)
register_tool_handler('get_institution_action_summary', handle_get_institution_action_summary)
register_tool_handler('get_case_exceptions', handle_get_case_exceptions)
register_tool_handler('get_fdr_risk_summary', handle_get_fdr_risk_summary)
register_tool_handler('get_fdr_trust_summary', handle_get_fdr_trust_summary)
register_tool_handler('get_maturity_forecast', handle_get_maturity_forecast)
register_tool_handler('get_institution_dashboard_summary', handle_get_institution_dashboard_summary)
register_tool_handler('get_renewal_requirements', handle_get_renewal_requirements)
register_tool_handler('get_release_requirements', handle_get_release_requirements)
register_tool_handler('get_policy_document', handle_get_policy_document)
register_tool_handler('get_policy_clause', handle_get_policy_clause)
register_tool_handler('get_submission_requirements', handle_get_submission_requirements)
register_tool_handler('get_institution_profile', handle_get_institution_profile)
