"""Agent 1 — Supervisor / Orchestrator Agent.

Responsibilities:
- Understand the user request
- Inspect conversation context
- Identify user intent
- Determine the required outcome
- Delegate work to appropriate specialized agents
- Coordinate execution
- Handle agent failures
- Decide whether clarification is needed
- Decide whether human approval is required
- Produce a final response using verified evidence
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.services.institution_capability_context import is_capability_question
from app.services.institution_conversation_guidance import (
    DIRECT_RESPONSE_CATEGORIES,
    classify_request_scope,
)
from app.services.institution_agent.runtime import get_institution_runtime
from app.services.institution_agent.state import InstitutionAssistantState

logger = logging.getLogger(__name__)

_SIMPLE_QUERY_RE = re.compile(
    r'^(?:hi|hello|hey|greetings|good\s+(?:morning|afternoon|evening))'
    r'(?:\s+(?:there|assistant))?[\s!,.?]*$',
    re.I,
)


async def supervisor_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Supervisor / Orchestrator Agent.

    Routes the request through the appropriate agent pipeline and
    coordinates the overall execution flow.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))

    user_message = state.get('user_message', '').strip()
    if not user_message:
        return {
            **state,
            'execution_status': 'error',
            'errors': list(state.get('errors', [])) + ['Empty user message.'],
            'agent_trace': agent_trace + [{
                'agent': 'supervisor',
                'step': 'input_validation',
                'result': 'failed',
                'reason': 'empty_message',
            }],
            'current_agent': 'supervisor',
            'done': True,
        }

    agent_trace.append({
        'agent': 'supervisor',
        'step': 'request_received',
        'result': 'accepted',
        'message_length': len(user_message),
    })

    # Determine if this is a simple/conversational query or a complex workflow.
    # Simple queries: greetings, capability questions, unrelated/unsupported/
    # ambiguous/unauthorized requests that get an honest scope-aware reply
    # without running tools or document retrieval.
    # Complex workflows: supported FDR operations, policy questions, state changes.
    actor_user, _, _, _ = get_institution_runtime(state)
    request_scope = classify_request_scope(
        user_message,
        actor_user=actor_user,
        fdr_ref=state.get('fdr_ref') or (state.get('resolved_references') or {}).get('fdr_ref'),
    )
    category = request_scope.get('category')
    is_conversational = category in DIRECT_RESPONSE_CATEGORIES
    is_simple = (
        bool(_SIMPLE_QUERY_RE.fullmatch(user_message))
        or is_capability_question(user_message)
        or is_conversational
    )

    if is_simple:
        # Simple query - route directly to response generation
        return {
            **state,
            'request_scope': request_scope,
            'execution_plan': {
                'type': 'simple_query',
                'requires_tools': False,
                'requires_rag': False,
                'category': category,
            },
            'execution_status': 'completed',
            'execution_status_detail': None,
            'current_agent': 'memory_conversation',
            'agent_trace': agent_trace + [{
                'agent': 'supervisor',
                'step': 'routing_decision',
                'result': 'simple_query',
                'category': category,
            }],
        }

    # Complex request - proceed through the full pipeline
    return {
        **state,
        'request_scope': request_scope,
        'execution_plan': {'type': 'complex_request', 'requires_tools': True},
        'current_agent': 'intent_planning',
        'agent_trace': agent_trace + [{
            'agent': 'supervisor',
            'step': 'routing_decision',
            'result': 'complex_request',
            'category': category,
        }],
    }
