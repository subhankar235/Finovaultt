"""Agent A — Supervisor / Orchestrator Agent (Operation Agent).

Routes the operation request through the appropriate agent pipeline and
coordinates the overall execution flow.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.operation_agent.state import OperationAgentState

logger = logging.getLogger(__name__)


async def supervisor_agent(state: OperationAgentState) -> OperationAgentState:
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))

    incident_description = state.get('incident_description', '').strip()
    if not incident_description:
        return {
            **state,
            'execution_status': 'error',
            'errors': list(state.get('errors', [])) + ['Empty incident description.'],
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
        'step': 'incident_received',
        'result': 'accepted',
        'description_length': len(incident_description),
    })

    # Determine if this is a simple inquiry or complex recovery operation
    low = incident_description.lower()
    simple_keywords = {'health', 'status', 'hello', 'help', 'what can you do'}
    is_simple = any(k in low for k in simple_keywords) and len(incident_description.split()) <= 5

    if is_simple:
        return {
            **state,
            'recovery_plan': {'type': 'simple_inquiry', 'requires_tools': False},
            'current_agent': 'memory_agent',
            'agent_trace': agent_trace + [{
                'agent': 'supervisor',
                'step': 'routing_decision',
                'result': 'simple_inquiry',
            }],
        }

    return {
        **state,
        'recovery_plan': {'type': 'complex_recovery', 'requires_tools': True},
        'current_agent': 'investigation_agent',
        'agent_trace': agent_trace + [{
            'agent': 'supervisor',
            'step': 'routing_decision',
            'result': 'complex_recovery',
        }],
    }
