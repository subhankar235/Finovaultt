"""LangGraph assembly for the Institutional AI Assistant.

Assembles all agents into a StateGraph with conditional routing.
Uses a PostgreSQL-backed LangGraph checkpointer for persistent
conversation state across turns and restarts.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from app.agents.shared.checkpointer import postgres_connection_string
from app.core.config import get_settings
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_agent.safety_validation import safety_validation_agent
from app.services.institution_agent.supervisor import supervisor_agent
from app.services.institution_agent.intent_planning import intent_planning_agent
from app.services.institution_agent.tool_discovery import tool_discovery_agent
from app.services.institution_agent.retrieval_context import retrieval_context_agent
from app.services.institution_agent.tool_execution import tool_execution_agent
from app.services.institution_agent.memory_conversation import memory_conversation_agent

logger = logging.getLogger(__name__)

_pg_setup_done: set[str] = set()
_pg_setup_lock = asyncio.Lock()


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
    if plan.get('requires_tools') or state.get('selected_tools'):
        return 'tool_discovery'
    return 'memory_conversation'


def _route_after_discovery(state: InstitutionAssistantState) -> str:
    """Route after tool discovery."""
    selected = state.get('selected_tools', [])
    if not selected:
        return 'retrieval_context'  # No tools, just retrieve context
    return 'retrieval_context'  # Always retrieve context first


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


async def _get_postgres_checkpointer(database_url: str):
    """Create and setup a PostgreSQL LangGraph checkpointer, falling back
    to MemorySaver if PostgreSQL is unavailable."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    async with AsyncExitStack() as stack:
        checkpointer = None
        try:
            checkpointer = await stack.enter_async_context(
                AsyncPostgresSaver.from_conn_string(database_url)
            )
            if database_url not in _pg_setup_done:
                async with _pg_setup_lock:
                    if database_url not in _pg_setup_done:
                        await checkpointer.setup()
                        _pg_setup_done.add(database_url)
        except Exception as exc:
            logger.warning(
                'PostgreSQL LangGraph checkpointer unavailable (%s); continuing with in-memory checkpointer.',
                type(exc).__name__,
            )
            checkpointer = MemorySaver()
        return checkpointer


async def run_institution_assistant_graph(
    state: InstitutionAssistantState,
    *,
    checkpointer=None,
    thread_id: str | None = None,
):
    """Run the Institutional AI Assistant LangGraph.

    Returns the final state after graph execution.

    Uses a persistent PostgreSQL checkpointer by default so conversation
    and execution state survives restarts. Falls back to MemorySaver if
    PostgreSQL is unavailable.
    """
    graph = build_institution_assistant_graph()

    config = {}
    if thread_id:
        config['configurable'] = {'thread_id': thread_id}

    if checkpointer is not None:
        app = graph.compile(checkpointer=checkpointer)
    else:
        # Use PostgreSQL checkpointer by default
        database_url = postgres_connection_string(get_settings().database_url)
        cp = await _get_postgres_checkpointer(database_url)
        app = graph.compile(checkpointer=cp)

    return await app.ainvoke(state, config=config)
