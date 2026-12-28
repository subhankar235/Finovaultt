"""Context loader node for the Institutional AI Assistant.

Loads user-scoped conversation history, conversation summaries, explicit user
preferences, and the institution/FDR context before any planning happens.
All queries are strictly scoped to the authenticated actor's institution.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select

from app.services.institution_agent.argument_builder import extract_fdr_ref
from app.services.institution_capability_context import build_capability_catalog
from app.services.institution_agent.runtime import get_institution_runtime
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_conversation import (
    get_conversation_messages,
    get_conversation_summary,
)

logger = logging.getLogger(__name__)


async def context_loader_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Load conversation, preference, institution and FDR context before planning."""
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    actor_user, session, _, _ = get_institution_runtime(state)

    user_id = getattr(actor_user, 'id', None) or state.get('user_id')
    institution_id = getattr(actor_user, 'institution_id', None)
    if institution_id is None and str(state.get('institution_id') or '').isdigit():
        institution_id = int(state['institution_id'])
    conversation_id = state.get('conversation_id') or ''

    history: list[dict[str, Any]] = list(state.get('conversation_history') or [])
    summary_text = state.get('conversation_summary') or ''
    preference_text = state.get('user_preferences') or ''
    institution_context: dict[str, Any] = dict(state.get('institution_context') or {})
    capability_catalog: dict[str, Any] = dict(state.get('capability_catalog') or {})
    fdr_ref = (
        state.get('fdr_ref')
        or (state.get('resolved_references') or {}).get('fdr_ref')
        or extract_fdr_ref(state.get('user_message', ''))
    )

    context_errors: list[str] = []
    # 0. Live permission-filtered capability catalog derived from the
    # registered tool metadata (never hardcoded Q&A).
    if not capability_catalog:
        try:
            capability_catalog = await build_capability_catalog(actor_user)
        except Exception as exc:
            logger.warning('Context loader could not build capability catalog: %s', type(exc).__name__)
            context_errors.append('capability_catalog')

    if session is not None and actor_user is not None:
        # 1. Conversation history (user-scoped)
        if conversation_id and not history:
            try:
                loaded = await get_conversation_messages(
                    user_id=int(user_id),
                    conversation_id=conversation_id,
                    limit=20,
                    session=session,
                )
                # The current user message is typically persisted just before
                # the graph runs; keep it once, in order.
                history = loaded
            except Exception as exc:
                logger.warning('Context loader could not load conversation history: %s', type(exc).__name__)
                context_errors.append('conversation_history')

        # 2. Conversation summary (user-scoped)
        if conversation_id and not summary_text:
            try:
                summary_row = await get_conversation_summary(
                    user_id=int(user_id),
                    conversation_id=conversation_id,
                    session=session,
                )
                if summary_row:
                    summary_text = summary_row.get('summary') or ''
            except Exception as exc:
                logger.warning('Context loader could not load conversation summary: %s', type(exc).__name__)
                context_errors.append('conversation_summary')

        # 3. Explicit user preference (AgentPreference, user-scoped)
        if not preference_text:
            try:
                from app.models.agent_memory import AgentPreference
                pref = await session.scalar(
                    select(AgentPreference).where(AgentPreference.user_id == int(user_id))
                )
                if pref is not None:
                    preference_text = pref.preference_text or ''
            except Exception as exc:
                logger.warning('Context loader could not load user preferences: %s', type(exc).__name__)
                context_errors.append('user_preferences')

        # 4. Institution and scoped FDR context
        if institution_id is not None and not institution_context:
            try:
                from app.models.institution import Institution
                institution = await session.get(Institution, int(institution_id))
                if institution is not None:
                    institution_context = {
                        'institution_id': int(institution_id),
                        'institution_name': institution.name,
                        'state': institution.state,
                    }
            except Exception as exc:
                logger.warning('Context loader could not load institution context: %s', type(exc).__name__)
                context_errors.append('institution')

        if fdr_ref and institution_id is not None:
            try:
                from app.services.institution_tools.lookup import scoped_fdr_lookup
                fdr = await scoped_fdr_lookup(session, int(institution_id), fdr_ref)
                if fdr is not None:
                    institution_context['fdr'] = {
                        'fdr_id': fdr.id,
                        'fdr_number': fdr.fdr_number,
                        'bank_name': fdr.bank_name,
                        'amount': float(fdr.amount) if fdr.amount is not None else None,
                        'maturity_date': fdr.maturity_date.isoformat() if fdr.maturity_date else None,
                        'lifecycle_state': fdr.lifecycle_state,
                        'trust_badge': fdr.trust_badge,
                        'is_synthetic': fdr.is_synthetic,
                    }
                    institution_context['fdr_found'] = True
                else:
                    institution_context['fdr_found'] = False
            except Exception as exc:
                logger.warning('Context loader could not load FDR context: %s', type(exc).__name__)
                context_errors.append('fdr')

    resolved_references = dict(state.get('resolved_references') or {})
    if fdr_ref:
        resolved_references['fdr_ref'] = fdr_ref

    agent_trace.append({
        'agent': 'context_loader',
        'step': 'context_loaded',
        'history_count': len(history),
        'has_summary': bool(summary_text),
        'has_preferences': bool(preference_text),
        'capability_tool_count': capability_catalog.get('tool_count', 0),
        'fdr_ref': fdr_ref,
        'partial_errors': context_errors,
    })

    return {
        **state,
        'conversation_history': history,
        'conversation_summary': summary_text,
        'user_preferences': preference_text,
        'institution_context': institution_context,
        'capability_catalog': capability_catalog,
        'fdr_ref': fdr_ref,
        'resolved_references': resolved_references,
        'context_loaded': True,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'context_loader',
    }
