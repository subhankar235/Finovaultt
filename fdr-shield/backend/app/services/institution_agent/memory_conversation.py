"""Agent 6 — Memory and Conversation Agent.

Responsibilities:
- Load conversation history
- Retrieve relevant conversation summaries
- Understand follow-up references
- Maintain useful contextual information
- Save conversation summaries
- Retrieve user preferences
- Preserve relevant FDR references
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_conversation import (
    get_conversation_messages,
    save_conversation_message,
    save_conversation_summary,
)

logger = logging.getLogger(__name__)


async def memory_conversation_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Memory and Conversation Agent.

    Loads conversation history, resolves follow-up references, and
    maintains conversational context.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))

    user_id = state.get('user_id', '')
    conversation_id = state.get('conversation_id', '')
    user_message = state.get('user_message', '')

    conversation_history: list[dict[str, Any]] = []

    from app.services.institution_agent.runtime import get_institution_runtime

    _, runtime_session, _, _ = get_institution_runtime(state)

    try:
        # Load conversation history
        if conversation_id:
            history = await get_conversation_messages(
                user_id=int(user_id) if user_id else -1,
                conversation_id=conversation_id,
                limit=20,
                session=runtime_session,
            )
            conversation_history = history

            agent_trace.append({
                'agent': 'memory_conversation',
                'step': 'history_loaded',
                'message_count': len(conversation_history),
            })
        else:
            agent_trace.append({
                'agent': 'memory_conversation',
                'step': 'no_conversation_id',
                'result': 'new_conversation',
            })

    except Exception as exc:
        logger.exception('Memory agent failed.')
        errors.append(f'Memory retrieval failed: {str(exc)}')
        agent_trace.append({
            'agent': 'memory_conversation',
            'step': 'memory_error',
            'result': 'failed',
            'error': str(exc),
        })

    # Check for follow-up references (pronouns like "that", "it", "this FDR")
    follow_up_refs = _detect_follow_up_references(user_message, conversation_history)

    execution_status = state.get('execution_status', 'pending')
    execution_status_detail = state.get('execution_status_detail')
    if execution_status in (None, '', 'pending'):
        execution_status = 'error' if errors else 'completed'
        if execution_status == 'error':
            execution_status_detail = execution_status_detail or 'pipeline_error'

    return {
        **state,
        'conversation_history': conversation_history,
        'resolved_references': {
            **state.get('resolved_references', {}),
            'follow_up_refs': follow_up_refs,
        },
        'execution_status': execution_status,
        'execution_status_detail': execution_status_detail,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'memory_conversation',
    }


def _detect_follow_up_references(
    message: str,
    history: list[dict[str, Any]],
) -> dict[str, Any]:
    """Detect follow-up references in the user message."""
    refs: dict[str, Any] = {}

    low = message.lower()
    follow_up_words = {'that', 'it', 'this', 'these', 'those', 'the same', 'the above'}
    has_follow_up = any(w in low.split() for w in follow_up_words)

    if has_follow_up and history:
        # Look at the last assistant message for context
        for item in reversed(history):
            if item.get('role') == 'assistant':
                refs['referenced_previous_response'] = True
                refs['previous_response_excerpt'] = item.get('content', '')[:200]
                break

    return refs
