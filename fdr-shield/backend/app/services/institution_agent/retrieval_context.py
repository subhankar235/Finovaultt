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
    citations: list[dict[str, Any]] = []

    try:
        # Perform RAG hybrid search
        from app.core.database import SessionLocal
        async with SessionLocal() as session:
            rag_context = await assemble_context(
                session,
                query_text=user_message,
                institution_id=int(institution_id) if institution_id else None,
                top_k=5,
            )

            if rag_context.get('context'):
                retrieved_documents = rag_context.get('search_results', [])
                citations = rag_context.get('sources', [])

            evidence.append({
                'source': 'rag',
                'context': rag_context.get('context', ''),
                'sources': rag_context.get('sources', []),
            })

            # Also retrieve FDR records if fdr_ref is available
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
    })

    return {
        **state,
        'retrieved_documents': retrieved_documents,
        'retrieved_records': retrieved_records,
        'evidence': evidence,
        'citations': citations,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'retrieval_context',
    }
