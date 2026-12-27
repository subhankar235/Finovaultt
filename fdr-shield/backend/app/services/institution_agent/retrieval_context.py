"""Agent 4 �?" Retrieval and Context Agent.

Responsibilities:
- Retrieve relevant institutional information
- Search authorized FDR records
- Retrieve document chunks through pgvector
- Execute bounded ``rag_retrieve`` plan steps (max 2 calls/run)
- Re-rank evidence and record per-step evidence/citations
- Filter by institution and permissions (tenant filtering preserved)
- Provide source references for verifier citation checks
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.services.institution_agent.budget import (
    can_consume,
    consume,
    get_budgets,
    get_usage,
)
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.rag_service import hybrid_search, assemble_context

logger = logging.getLogger(__name__)


async def _find_fdr_candidates(session, FDR, select, institution_id, fdr_ref):
    """Return the exact institution-scoped FDR matching ``fdr_ref`` (or none)."""
    from app.services.institution_tools.lookup import normalize_fdr_ref

    if not institution_id or not isinstance(fdr_ref, str) or not fdr_ref.strip():
        return []
    norm = normalize_fdr_ref(fdr_ref)
    candidates = list((await session.scalars(
        select(FDR).where(
            FDR.institution_id == institution_id,
            FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%"),
        ).limit(10)
    )).all())
    return [f for f in candidates if normalize_fdr_ref(f.fdr_number) == norm]


def _merge_rag_payload(
    *,
    context_text: str,
    sources: list[dict[str, Any]],
    search_results: list[dict[str, Any]],
    structured_data: dict[str, Any],
    step_result: dict[str, Any],
    step_id: str,
    query: str,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """Merge one retrieval result into the run context with unique citations."""
    step_sources_raw = step_result.get('sources') if isinstance(step_result.get('sources'), list) else []
    offset = len(sources)
    mappings: list[tuple[str, str, str]] = []
    new_sources: list[dict[str, Any]] = []
    for index, source in enumerate(step_sources_raw):
        source_dict = dict(source) if isinstance(source, dict) else {}
        old_id = str(source_dict.get('citation_id') or '')
        new_id = f'[{offset + index + 1}]'
        marker = f'__CIT_{offset + index}__'
        if old_id:
            mappings.append((old_id, marker, new_id))
        source_dict['citation_id'] = new_id
        source_dict['step_id'] = step_id
        source_dict['query'] = query
        new_sources.append(source_dict)

    step_context = str(step_result.get('context') or '')
    for old_id, marker, _new_id in mappings:
        step_context = step_context.replace(old_id, marker)
    for _old_id, marker, new_id in mappings:
        step_context = step_context.replace(marker, new_id)

    combined_context = '\n\n'.join(
        part for part in (context_text, step_context) if part
    )
    merged_sources = list(sources) + new_sources
    step_search_results = step_result.get('search_results') if isinstance(step_result.get('search_results'), list) else []
    merged_results = list(search_results) + [
        dict(item) for item in step_search_results if isinstance(item, dict)
    ]
    merged_structured = dict(structured_data)
    if isinstance(step_result.get('structured_data'), dict) and step_result['structured_data']:
        merged_structured.update(step_result['structured_data'])
    return combined_context, merged_sources, merged_results, merged_structured, new_sources


async def retrieval_context_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Retrieval and Context Agent.

    Retrieves relevant context using RAG (pgvector hybrid search) and
    structured PostgreSQL queries. Results are institution-scoped. In
    autonomous mode, pending ``rag_retrieve`` plan steps are executed within
    the configured per-run RAG call budget.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    steps: list[dict[str, Any]] = [
        dict(step) for step in (state.get('agent_plan') or []) if isinstance(step, dict)
    ]
    autonomy = bool(state.get('autonomy_enabled')) or any(
        step.get('action') == 'rag_retrieve' for step in steps
    )
    budgets = get_budgets(state)
    usage = get_usage(state)

    user_message = state.get('user_message', '')
    institution_id = state.get('institution_id', '')
    fdr_ref = state.get('fdr_ref') or state.get('resolved_references', {}).get('fdr_ref')

    retrieved_documents: list[dict[str, Any]] = []
    retrieved_records: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = list(state.get('citations', []))
    rag_context: dict[str, Any] = {
        'context': '',
        'sources': [],
        'search_results': [],
    }
    retrieved_queries: list[dict[str, Any]] = list(state.get('retrieved_queries') or [])
    rag_ran = False
    pending_rag_ran = 0

    from app.services.institution_agent.runtime import get_institution_runtime

    _, runtime_session, ip, _ = get_institution_runtime(state)
    actor_user = None
    try:
        actor_user, _, _, _ = get_institution_runtime(state)
    except Exception:
        actor_user = None

    async def _assemble(query_text: str) -> dict[str, Any]:
        lookup_institution = (
            int(institution_id) if str(institution_id or '').isdigit() else None
        )
        if runtime_session is not None:
            return await assemble_context(
                runtime_session,
                query_text=query_text,
                institution_id=lookup_institution,
                top_k=5,
            )
        from app.core.database import SessionLocal
        async with SessionLocal() as session:
            return await assemble_context(
                session,
                query_text=query_text,
                institution_id=lookup_institution,
                top_k=5,
            )

    try:
        requires_rag_plan = bool(
            (state.get('execution_plan') or {}).get('requires_rag', False)
        )
        pending_rag_steps = [
            step for step in steps
            if step.get('action') == 'rag_retrieve'
            and step.get('status') in {'pending', 'running'}
        ]

        if autonomy:
            run = None
            if runtime_session is not None and state.get('run_id'):
                try:
                    from app.services.institution_agent import run_store
                    run = await run_store.find_run_by_id(runtime_session, state.get('run_id'))
                except Exception:
                    run = None

            async def _audit(action: str, delta: dict[str, Any]) -> None:
                if runtime_session is None or run is None:
                    return
                try:
                    from app.services.institution_agent import run_store
                    await run_store.record_run_audit(
                        runtime_session, run, action, ip, delta, actor_user=actor_user,
                    )
                except Exception:
                    logger.warning('Failed to audit retrieval event %s.', action, exc_info=True)

            for step in pending_rag_steps:
                step_id = str(step.get('step_id') or '')
                query = str(step.get('query') or user_message or '').strip()
                working_state = {**state, 'budget_usage': usage}
                if not can_consume(working_state, 'rag_calls'):
                    reason = 'RAG retrieval budget exhausted.'
                    step['status'] = 'skipped'
                    step['error'] = reason
                    errors.append(reason)
                    continue
                if not can_consume(working_state, 'steps_executed'):
                    reason = 'Run step budget exhausted before RAG retrieval.'
                    step['status'] = 'skipped'
                    step['error'] = reason
                    errors.append(reason)
                    continue
                new_usage, consumed = consume(working_state, 'rag_calls')
                if not consumed:
                    step['status'] = 'skipped'
                    step['error'] = 'RAG retrieval budget exhausted.'
                    continue
                working_state['budget_usage'] = new_usage
                new_usage, consumed = consume(working_state, 'steps_executed')
                if consumed:
                    working_state['budget_usage'] = new_usage
                usage = working_state['budget_usage']
                step['status'] = 'running'
                await _audit('AGENT_STEP_STARTED', {
                    'step_id': step_id,
                    'action': 'rag_retrieve',
                    'query': query[:200],
                    'trace_id': state.get('trace_id'),
                })
                try:
                    step_result = await _assemble(query)
                    rag_ran = True
                    pending_rag_ran += 1
                    context_text, sources, search_results, structured_data, step_sources = _merge_rag_payload(
                        context_text=rag_context.get('context', ''),
                        sources=list(rag_context.get('sources') or []),
                        search_results=list(rag_context.get('search_results') or []),
                        structured_data=dict(rag_context.get('structured_data') or {}),
                        step_result=step_result if isinstance(step_result, dict) else {},
                        step_id=step_id,
                        query=query,
                    )
                    rag_context = {
                        'context': context_text,
                        'sources': sources,
                        'search_results': search_results,
                        'structured_data': structured_data,
                    }
                    if isinstance(step_result, dict) and isinstance(step_result.get('search_results'), list):
                        retrieved_documents.extend(
                            dict(item) for item in step_result['search_results']
                            if isinstance(item, dict)
                        )
                    for source in step_sources:
                        if source not in citations:
                            citations.append(source)
                    source_count = len(step_sources)
                    step['status'] = 'completed'
                    step['error'] = None
                    step['result'] = {
                        'success': True,
                        'source_count': source_count,
                        'query': query,
                        'citation_ids': [source.get('citation_id') for source in step_sources],
                        'context_chars': len(str((step_result or {}).get('context') or '')),
                    }
                    evidence.append({
                        'source': 'rag',
                        'step_id': step_id,
                        'query': query,
                        'context': str((step_result or {}).get('context') or ''),
                        'sources': step_sources,
                        'source_count': source_count,
                    })
                    retrieved_queries.append({
                        'step_id': step_id,
                        'query': query,
                        'source_count': source_count,
                    })
                    await _audit('AGENT_STEP_COMPLETED', {
                        'step_id': step_id,
                        'action': 'rag_retrieve',
                        'source_count': source_count,
                        'trace_id': state.get('trace_id'),
                    })
                except Exception as exc:
                    logger.warning('RAG step retrieval unavailable: %s', type(exc).__name__)
                    errors.append(f'RAG retrieval failed: {type(exc).__name__}')
                    step['status'] = 'failed'
                    step['error'] = f'RAG retrieval failed: {type(exc).__name__}'
                    step['result'] = {
                        'success': False,
                        'status': 'retrieval_failed',
                        'source_count': 0,
                        'error': step['error'],
                    }
                    evidence.append({
                        'source': 'rag',
                        'step_id': step_id,
                        'query': query,
                        'context': '',
                        'sources': [],
                        'source_count': 0,
                        'error': step['error'],
                    })
                    retrieved_queries.append({
                        'step_id': step_id,
                        'query': query,
                        'source_count': 0,
                        'error': step['error'],
                    })
                    await _audit('AGENT_STEP_FAILED', {
                        'step_id': step_id,
                        'action': 'rag_retrieve',
                        'error': step['error'],
                        'trace_id': state.get('trace_id'),
                    })

            # Defensive fallback for an autonomy state that requested RAG but
            # has no explicit rag_retrieve steps and none completed previously.
            has_any_rag_step = any(step.get('action') == 'rag_retrieve' for step in steps)
            if requires_rag_plan and not pending_rag_steps and not has_any_rag_step:
                working_state = {**state, 'budget_usage': usage}
                if can_consume(working_state, 'rag_calls'):
                    try:
                        step_result = await _assemble(user_message)
                        rag_ran = True
                        pending_rag_ran += 1
                        context_text, sources, search_results, structured_data, step_sources = _merge_rag_payload(
                            context_text=rag_context.get('context', ''),
                            sources=list(rag_context.get('sources') or []),
                            search_results=list(rag_context.get('search_results') or []),
                            structured_data=dict(rag_context.get('structured_data') or {}),
                            step_result=step_result if isinstance(step_result, dict) else {},
                            step_id='rag',
                            query=user_message,
                        )
                        rag_context = {
                            'context': context_text,
                            'sources': sources,
                            'search_results': search_results,
                            'structured_data': structured_data,
                        }
                        for source in step_sources:
                            if source not in citations:
                                citations.append(source)
                        evidence.append({
                            'source': 'rag',
                            'step_id': 'rag',
                            'query': user_message,
                            'context': str((step_result or {}).get('context') or ''),
                            'sources': step_sources,
                            'source_count': len(step_sources),
                        })
                        new_usage, consumed = consume(working_state, 'rag_calls')
                        if consumed:
                            usage = new_usage
                    except Exception as exc:
                        logger.warning('RAG retrieval unavailable: %s', type(exc).__name__)
                        errors.append(f'RAG retrieval failed: {type(exc).__name__}')
                        agent_trace.append({
                            'agent': 'retrieval_context',
                            'step': 'rag_unavailable',
                            'error_type': type(exc).__name__,
                        })
        else:
            # Legacy pipeline: RAG only when the planner set requires_rag=true.
            if requires_rag_plan:
                try:
                    rag_context = await _assemble(user_message)
                    rag_ran = True
                except Exception as exc:
                    logger.warning('RAG retrieval unavailable: %s', type(exc).__name__)
                    errors.append(f'RAG retrieval failed: {type(exc).__name__}')
                    agent_trace.append({
                        'agent': 'retrieval_context',
                        'step': 'rag_unavailable',
                        'error_type': type(exc).__name__,
                    })
                    rag_context = {'context': '', 'sources': [], 'search_results': []}

                if rag_context.get('context'):
                    retrieved_documents = rag_context.get('search_results', [])
                    for source in rag_context.get('sources', []):
                        if source not in citations:
                            citations.append(source)

                evidence.append({
                    'source': 'rag',
                    'context': rag_context.get('context', ''),
                    'sources': rag_context.get('sources', []),
                })
            else:
                rag_context = {'context': '', 'sources': [], 'search_results': []}
                evidence.append({
                    'source': 'rag',
                    'context': '',
                    'sources': [],
                })

        # Also retrieve FDR records if fdr_ref is available (SQL lookup, not vector)
        if fdr_ref:
            from app.models.fdr import FDR
            from sqlalchemy import select

            lookup_institution_id = (
                int(institution_id) if str(institution_id or '').isdigit() else None
            )
            if runtime_session is not None:
                candidates = await _find_fdr_candidates(
                    runtime_session, FDR, select, lookup_institution_id, fdr_ref,
                )
            else:
                from app.core.database import SessionLocal
                async with SessionLocal() as session:
                    candidates = await _find_fdr_candidates(
                        session, FDR, select, lookup_institution_id, fdr_ref,
                    )
            for f in candidates:
                retrieved_records.append({
                    'fdr_number': f.fdr_number,
                    'bank_name': f.bank_name,
                    'amount': float(f.amount) if f.amount else None,
                    'maturity_date': f.maturity_date.isoformat() if f.maturity_date else None,
                    'lifecycle_state': f.lifecycle_state,
                    'trust_badge': f.trust_badge,
                    'is_synthetic': f.is_synthetic,
                })
                evidence.append({
                    'source': 'fdr_record',
                    'fdr_number': f.fdr_number,
                    'data': {
                        'lifecycle_state': f.lifecycle_state,
                        'trust_badge': f.trust_badge,
                        'maturity_date': f.maturity_date.isoformat() if f.maturity_date else None,
                    },
                })
                break

    except Exception as exc:
        logger.exception('Retrieval agent failed.')
        errors.append(f'Retrieval failed: {str(exc)}')
        agent_trace.append({
            'agent': 'retrieval_context',
            'step': 'retrieval_error',
            'result': 'failed',
            'error': str(exc),
        })

    agent_trace.append({
        'agent': 'retrieval_context',
        'step': 'retrieval_complete',
        'documents_found': len(retrieved_documents),
        'records_found': len(retrieved_records),
        'rag_skipped': not rag_ran,
        'rag_calls_this_pass': pending_rag_ran,
    })

    next_state: InstitutionAssistantState = {
        **state,
        'agent_plan': steps if autonomy else state.get('agent_plan', []),
        'retrieved_documents': retrieved_documents,
        'retrieved_records': retrieved_records,
        'evidence': evidence,
        'citations': citations,
        'rag_context': rag_context,
        'retrieved_queries': retrieved_queries,
        'budget_usage': usage,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'retrieval_context',
    }

    if autonomy and runtime_session is not None and state.get('run_id'):
        try:
            from app.services.institution_agent import run_store
            run = await run_store.find_run_by_id(runtime_session, state.get('run_id'))
            if run is not None:
                await run_store.update_run_progress(
                    runtime_session, run, next_state, ip=ip, actor_user=actor_user,
                )
        except Exception:
            logger.warning('Failed to persist RAG progress.', exc_info=True)

    return next_state
