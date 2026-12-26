"""Agent 4 — Retrieval and Context Agent.

Responsibilities:
- Retrieve relevant institutional information
- Search authorized FDR records
- Retrieve document chunks through pgvector
- Search applicable policies and guidelines
- Retrieve historical verification context
- Combine semantic and structured retrieval
- Filter by institution and permissions
- Rank retrieved evidence
- Provide source references
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.institution_agent.state import InstitutionAssistantState
from app.services.rag_service import hybrid_search, assemble_context

logger = logging.getLogger(__name__)


async def retrieval_context_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Retrieval and Context Agent.

    Retrieves relevant context using RAG (pgvector hybrid search) and
    structured PostgreSQL queries. Results are institution-scoped.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))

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

    try:
        # Check if semantic/RAG search is needed for this request
        requires_rag = state.get('execution_plan', {}).get('requires_rag', False)

        from app.core.database import SessionLocal
        async with SessionLocal() as session:
            # Only run vector/semantic search when the plan says RAG is needed
            if requires_rag:
                rag_context = await assemble_context(
                    session,
                    query_text=user_message,
                    institution_id=int(institution_id) if institution_id else None,
                    top_k=5,
                )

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

                norm = fdr_ref.replace('-', '').replace('_', '').strip().casefold()
                candidates = list((await session.scalars(
                    select(FDR).where(
                        FDR.institution_id == int(institution_id) if institution_id else -1,
                        FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%")
                    ).limit(10)
                )).all())

                for f in candidates:
                    if f.fdr_number.replace('-', '').replace('_', '').casefold() == norm:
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
        'rag_skipped': not state.get('execution_plan', {}).get('requires_rag', False),
    })

    return {
        **state,
        'retrieved_documents': retrieved_documents,
        'retrieved_records': retrieved_records,
        'evidence': evidence,
        'citations': citations,
        'rag_context': rag_context,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'retrieval_context',
    }
