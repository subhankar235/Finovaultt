"""LangGraph assembly for the Operation Agent.

Assembles all agents into a StateGraph with conditional routing.
Graph flow:

START -> safety_validation -> supervisor ->
         investigation -> planning -> tool_discovery ->
         tool_execution -> verification -> memory -> END

Conditional edges handle:
- Simple inquiries (skip tools, go to memory)
- Approval required (pause for human)
- Tool failures (report partial results, still verify)
- Verification failures (replan or escalate)
"""

from __future__ import annotations

import logging
from typing import Any

from langgraph.graph import END, StateGraph

from app.services.operation_agent.state import OperationAgentState
from app.services.operation_agent.safety_validation import safety_validation_agent
from app.services.operation_agent.supervisor import supervisor_agent
from app.services.operation_agent.investigation import investigation_agent
from app.services.operation_agent.planning import planning_agent
from app.services.operation_agent.tool_discovery import tool_discovery_agent
from app.services.operation_agent.tool_execution import tool_execution_agent
from app.services.operation_agent.verification import verification_agent
from app.services.operation_agent.memory import memory_agent

logger = logging.getLogger(__name__)


def _route_after_safety(state: OperationAgentState) -> str:
    if state.get('errors'):
        injection_errors = [e for e in state['errors'] if 'injection' in e.lower()]
        if injection_errors:
            return 'end'
    return 'supervisor'


def _route_after_supervisor(state: OperationAgentState) -> str:
    plan = state.get('recovery_plan', {})
    if plan.get('type') == 'simple_inquiry':
        return 'memory'
    return 'investigation'


def _route_after_investigation(state: OperationAgentState) -> str:
    root_cause = state.get('root_cause')
    if not root_cause:
        return 'memory'  # No clear cause, just report findings
    return 'planning'


def _route_after_planning(state: OperationAgentState) -> str:
    plan = state.get('recovery_plan', {})
    if plan.get('human_approval_required'):
        return 'memory'  # Will request approval via memory/governance
    return 'tool_discovery'


def _route_after_discovery(state: OperationAgentState) -> str:
    selected = state.get('selected_tools', [])
    if not selected:
        return 'verification'  # No tools to execute, just verify
    return 'tool_execution'


def _route_after_execution(state: OperationAgentState) -> str:
    status = state.get('execution_status', '')
    if status == 'awaiting_confirmation':
        return 'memory'  # Pause for approval
    return 'verification'  # Always verify


def _route_after_verification(state: OperationAgentState) -> str:
    # Check if verification passed
    verification_results = state.get('verification_results', [])
    all_verified = all(
        r.get('data', {}).get('verified', False)
        for r in verification_results
        if r.get('success')
    )

    if all_verified:
        return 'memory'  # Resolve
    else:
        return 'memory'  # Report partial failure, still go to memory for report


def _route_after_memory(state: OperationAgentState) -> str:
    if state.get('done'):
        return 'end'
    return 'end'


def build_operation_agent_graph():
    """Build the Operation Agent LangGraph."""
    graph = StateGraph(OperationAgentState)

    graph.add_node('safety_validation', safety_validation_agent)
    graph.add_node('supervisor', supervisor_agent)
    graph.add_node('investigation', investigation_agent)
    graph.add_node('planning', planning_agent)
    graph.add_node('tool_discovery', tool_discovery_agent)
    graph.add_node('tool_execution', tool_execution_agent)
    graph.add_node('verification', verification_agent)
    graph.add_node('memory', memory_agent)

    graph.set_entry_point('safety_validation')

    graph.add_conditional_edges(
        'safety_validation',
        _route_after_safety,
        {
            'supervisor': 'supervisor',
            'end': END,
        },
    )

    graph.add_conditional_edges(
        'supervisor',
        _route_after_supervisor,
        {
            'investigation': 'investigation',
            'memory': 'memory',
        },
    )

    graph.add_conditional_edges(
        'investigation',
        _route_after_investigation,
        {
            'planning': 'planning',
            'memory': 'memory',
        },
    )

    graph.add_conditional_edges(
        'planning',
        _route_after_planning,
        {
            'tool_discovery': 'tool_discovery',
            'memory': 'memory',
        },
    )

    graph.add_conditional_edges(
        'tool_discovery',
        _route_after_discovery,
        {
            'tool_execution': 'tool_execution',
            'verification': 'verification',
        },
    )

    graph.add_conditional_edges(
        'tool_execution',
        _route_after_execution,
        {
            'verification': 'verification',
            'memory': 'memory',
        },
    )

    graph.add_conditional_edges(
        'verification',
        _route_after_verification,
        {
            'memory': 'memory',
        },
    )

    graph.add_conditional_edges(
        'memory',
        _route_after_memory,
        {
            'end': END,
        },
    )

    return graph


async def run_operation_agent_graph(
    state: OperationAgentState,
    *,
    checkpointer=None,
    thread_id: str | None = None,
):
    """Run the Operation Agent LangGraph."""
    graph = build_operation_agent_graph()

    config = {}
    if thread_id:
        config['configurable'] = {'thread_id': thread_id}

    if checkpointer:
        app = graph.compile(checkpointer=checkpointer)
    else:
        app = graph.compile()

    return await app.ainvoke(state, config=config)
