"""LangGraph assembly for the Institutional AI Assistant.

Assembles all agents into a StateGraph with conditional routing.
"""

from __future__ import annotations

import logging
from typing import Any

from langgraph.graph import END, StateGraph

from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_agent.safety_validation import safety_validation_agent
from app.services.institution_agent.supervisor import supervisor_agent
from app.services.institution_agent.intent_planning import intent_planning_agent
from app.services.institution_agent.tool_discovery import tool_discovery_agent
from app.services.institution_agent.retrieval_context import retrieval_context_agent
from app.services.institution_agent.tool_execution import tool_execution_agent
from app.services.institution_agent.memory_conversation import memory_conversation_agent
from app.services.institution_agent.runtime import (
    bind_institution_runtime,
    reset_institution_runtime,
)

logger = logging.getLogger(__name__)


def _route_after_safety(state: InstitutionAssistantState) -> str:
    """Route after safety validation."""
    if state.get('errors'):
        injection_errors = [e for e in state['errors'] if 'injection' in e.lower()]
        if injection_errors:
            return 'end'
    return 'supervisor'


def _route_after_supervisor(state: InstitutionAssistantState) -> str:
    """Route after supervisor decision."""
    plan = state.get('execution_plan', {})
    if plan.get('type') == 'simple_query':
        return 'memory_conversation'
    return 'intent_planning'


def _route_after_intent(state: InstitutionAssistantState) -> str:
    """Route after intent planning."""
    missing = state.get('missing_information', [])
    if missing:
        return 'memory_conversation'  # Ask clarification
    plan = state.get('execution_plan', {})
    if plan.get('requires_tools') or plan.get('requires_rag') or state.get('selected_tools'):
        return 'tool_discovery'
    return 'memory_conversation'


def _route_after_discovery(state: InstitutionAssistantState) -> str:
    """Route after tool discovery."""
    selected = state.get('selected_tools', [])
    plan = state.get('execution_plan', {})
    if not selected and not plan.get('requires_rag'):
        return 'memory_conversation'  # No tools and no RAG needed
    return 'retrieval_context'


def _route_after_retrieval(state: InstitutionAssistantState) -> str:
    """Route after retrieval."""
    plan = state.get('execution_plan', {})
    selected_tools = state.get('selected_tools', [])
    if plan.get('requires_tools') or selected_tools:
        return 'tool_execution'
    return 'memory_conversation'  # Skip execution, go to response


def _route_after_execution(state: InstitutionAssistantState) -> str:
    """Route after tool execution."""
    status = state.get('execution_status', '')
    if status == 'awaiting_confirmation':
        return 'memory_conversation'  # Ask for confirmation
    if status == 'partial_failure':
        return 'memory_conversation'  # Report partial results
    return 'memory_conversation'  # Generate response


def _route_after_memory(state: InstitutionAssistantState) -> str:
    """Route after memory/conversation agent."""
    if state.get('done'):
        return 'end'
    return 'end'


def build_institution_assistant_graph():
    """Build the Institutional AI Assistant LangGraph.

    Graph flow:
    START -> safety_validation -> supervisor -> intent_planning ->
             tool_discovery -> retrieval_context -> tool_execution ->
             memory_conversation -> END

    Conditional edges handle:
    - Simple queries (skip tools)
    - Missing information (ask clarification)
    - Confirmation required (pause for user)
    - Tool failures (report partial results)
    """
    graph = StateGraph(InstitutionAssistantState)

    # Register all agent nodes
    graph.add_node('safety_validation', safety_validation_agent)
    graph.add_node('supervisor', supervisor_agent)
    graph.add_node('intent_planning', intent_planning_agent)
    graph.add_node('tool_discovery', tool_discovery_agent)
    graph.add_node('retrieval_context', retrieval_context_agent)
    graph.add_node('tool_execution', tool_execution_agent)
    graph.add_node('memory_conversation', memory_conversation_agent)

    # Entry point
    graph.set_entry_point('safety_validation')

    # Safety -> Supervisor or End
    graph.add_conditional_edges(
        'safety_validation',
        _route_after_safety,
        {
            'supervisor': 'supervisor',
            'end': END,
        },
    )

    # Supervisor -> Intent or Memory (simple query)
    graph.add_conditional_edges(
        'supervisor',
        _route_after_supervisor,
        {
            'intent_planning': 'intent_planning',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Intent -> Tool Discovery or Memory (missing info)
    graph.add_conditional_edges(
        'intent_planning',
        _route_after_intent,
        {
            'tool_discovery': 'tool_discovery',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Tool Discovery -> Retrieval
    graph.add_conditional_edges(
        'tool_discovery',
        _route_after_discovery,
        {
            'retrieval_context': 'retrieval_context',
        },
    )

    # Retrieval -> Tool Execution or Memory
    graph.add_conditional_edges(
        'retrieval_context',
        _route_after_retrieval,
        {
            'tool_execution': 'tool_execution',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Tool Execution -> Memory
    graph.add_conditional_edges(
        'tool_execution',
        _route_after_execution,
        {
            'memory_conversation': 'memory_conversation',
        },
    )

    # Memory -> End
    graph.add_conditional_edges(
        'memory_conversation',
        _route_after_memory,
        {
            'end': END,
        },
    )

    return graph


async def run_institution_assistant_graph(
    state: InstitutionAssistantState,
    *,
    checkpointer=None,
    thread_id: str | None = None,
):
    """Run the Institutional AI Assistant LangGraph.

    Returns the final state after graph execution.

    Conversation persistence is handled by the separate conversation service
    (institution_conversation.py). No LangGraph checkpointer is used by default,
    which avoids database connection issues with the Neon pooler URL.

    Runtime-only objects (actor_user, SQLAlchemy session, request metadata) are
    bound through contextvars instead of graph state so they survive LangGraph's
    state-schema filtering and never need to be serialized by a checkpointer.
    """
    graph = build_institution_assistant_graph()

    config = {}
    if thread_id:
        config['configurable'] = {'thread_id': thread_id}

    graph_input = {
        key: value for key, value in state.items()
        if not isinstance(key, str) or not key.startswith('_')
    }

    tokens = bind_institution_runtime(state)
    try:
        if checkpointer is not None:
            app = graph.compile(checkpointer=checkpointer)
        else:
            app = graph.compile()

        return await app.ainvoke(graph_input, config=config)
    finally:
        reset_institution_runtime(tokens)
