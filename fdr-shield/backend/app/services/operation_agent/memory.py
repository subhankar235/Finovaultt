"""Agent G — Memory and Context Agent (Operation Agent).

Loads conversation history, retrieves previous operation outcomes,
and maintains operational context for the current operation.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.operation_agent.state import OperationAgentState

logger = logging.getLogger(__name__)


async def memory_agent(state: OperationAgentState) -> OperationAgentState:
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))

    operation_id = state.get('operation_id', '')
    initiator_id = state.get('initiator_id', '')

    # Load previous operations for pattern matching
    previous_operations = []
    try:
        from app.models.operation import Operation
        from sqlalchemy import select
        session = state.get('_session')
        if session:
            rows = list((await session.scalars(
                select(Operation).where(Operation.initiator_id == int(initiator_id))
                .order_by(Operation.created_at.desc()).limit(10)
            )).all())
            previous_operations = [
                {
                    'operation_id': o.operation_id,
                    'status': o.status,
                    'root_cause': o.root_cause,
                    'risk_level': o.risk_level,
                    'created_at': o.created_at.isoformat() if o.created_at else None,
                }
                for o in rows
            ]
    except Exception as exc:
        logger.exception('Memory agent failed to load previous operations.')
        errors.append(f'Memory retrieval failed: {str(exc)}')

    agent_trace.append({
        'agent': 'memory_agent',
        'step': 'history_loaded',
        'previous_operations': len(previous_operations),
    })

    # Check for similar previous incidents
    similar_incidents = [
        op for op in previous_operations
        if op.get('root_cause') == state.get('root_cause')
    ]

    return {
        **state,
        'conversation_history': state.get('conversation_history', []),
        'resolved_references': {
            'previous_operations': previous_operations,
            'similar_incidents': similar_incidents,
        },
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'memory_agent',
    }
