"""LangGraph assembly for the Institutional AI Assistant.

Assembles all agents into a StateGraph with conditional routing.

Legacy flow (autonomy flag off, default):
safety_validation -> context_loader -> supervisor -> intent_planning ->
tool_discovery -> retrieval_context -> tool_execution -> memory_conversation -> END
(plus optional shadow_planner storing a proposal without executing it)

Autonomous bounded flow (``institution_agent_autonomy_enabled=true``):
safety_validation -> context_loader -> supervisor -> autonomous_planner ->
tool_discovery -> retrieval_context -> tool_execution -> verifier ->
(replanner -> tool_discovery ... | memory_conversation) -> END

Confirmation-resumed autonomous runs skip directly from safety_validation to
tool_execution using the saved plan/state; the planner is never re-run.
"""

from __future__ import annotations

import logging
from typing import Any

from langgraph.graph import END, StateGraph

from app.core.config import get_settings
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_agent.safety_validation import safety_validation_agent
from app.services.institution_agent.context_loader import context_loader_agent
from app.services.institution_agent.supervisor import supervisor_agent
from app.services.institution_agent.intent_planning import intent_planning_agent
from app.services.institution_agent.planner import (
    autonomous_planner_agent,
    shadow_planner_agent,
)
from app.services.institution_agent.tool_discovery import tool_discovery_agent
from app.services.institution_agent.retrieval_context import retrieval_context_agent
from app.services.institution_agent.tool_execution import tool_execution_agent
from app.services.institution_agent.verification import verifier_agent
from app.services.institution_agent.replanner import replanner_agent
from app.services.institution_agent.memory_conversation import memory_conversation_agent
from app.services.institution_agent.runtime import (
    bind_institution_runtime,
    reset_institution_runtime,
)

logger = logging.getLogger(__name__)


def _is_autonomy_enabled(state: InstitutionAssistantState) -> bool:
    value = state.get('autonomy_enabled')
    if value is None:
        return bool(get_settings().institution_agent_autonomy_enabled)
    return bool(value)


def _is_shadow_enabled(state: InstitutionAssistantState) -> bool:
    value = state.get('shadow_mode')
    if value is None:
        return bool(get_settings().institution_agent_shadow_mode)
    return bool(value)


def _route_after_safety(state: InstitutionAssistantState) -> str:
    """Route after safety validation."""
    if state.get('resume_from_confirmation'):
        return 'tool_execution'
    if state.get('errors'):
        injection_errors = [e for e in state['errors'] if 'injection' in e.lower()]
        if injection_errors:
            return 'end'
    return 'context_loader'


def _route_after_context(state: InstitutionAssistantState) -> str:
    return 'supervisor'


def _route_after_supervisor(state: InstitutionAssistantState) -> str:
    """Route after supervisor decision."""
    plan = state.get('execution_plan', {})
    if plan.get('type') == 'simple_query':
        return 'memory_conversation'
    if _is_autonomy_enabled(state):
        return 'autonomous_planner'
    return 'intent_planning'


def _route_after_intent(state: InstitutionAssistantState) -> str:
    """Route after intent planning."""
    missing = state.get('missing_information', [])
    if missing:
        return 'memory_conversation'  # Ask clarification
    plan = state.get('execution_plan', {})
    if plan.get('requires_tools') or plan.get('requires_rag') or state.get('selected_tools'):
        if _is_shadow_enabled(state) and not _is_autonomy_enabled(state):
            return 'shadow_planner'
        return 'tool_discovery'
    return 'memory_conversation'


def _route_after_shadow(state: InstitutionAssistantState) -> str:
    plan = state.get('execution_plan', {})
    if plan.get('requires_tools') or plan.get('requires_rag') or state.get('selected_tools'):
        return 'tool_discovery'
    return 'memory_conversation'


def _route_after_planner(state: InstitutionAssistantState) -> str:
    plan = state.get('execution_plan', {})
    steps = state.get('agent_plan') or []
    if not steps and not state.get('selected_tools'):
        return 'memory_conversation'
    if plan.get('requires_tools') or plan.get('requires_rag') or state.get('selected_tools'):
        return 'tool_discovery'
    return 'memory_conversation'


def _route_after_discovery(state: InstitutionAssistantState) -> str:
    """Route after tool discovery."""
    selected = state.get('selected_tools', [])
    plan = state.get('execution_plan', {})
    if not selected and not plan.get('requires_rag'):
        if _is_autonomy_enabled(state):
            return 'memory_conversation'
        return 'memory_conversation'  # No tools and no RAG needed
    return 'retrieval_context'


def _has_pending_tool_steps(state: InstitutionAssistantState) -> bool:
    return any(
        isinstance(step, dict)
        and step.get('action') == 'tool'
        and step.get('status') in {'pending', 'running', 'awaiting_confirmation'}
        for step in (state.get('agent_plan') or [])
    )


def _route_after_retrieval(state: InstitutionAssistantState) -> str:
    """Route after retrieval."""
    plan = state.get('execution_plan', {})
    selected_tools = state.get('selected_tools', [])
    if _is_autonomy_enabled(state) or state.get('agent_plan'):
        if _has_pending_tool_steps(state):
            return 'tool_execution'
        return 'verifier'
    if plan.get('requires_tools') or selected_tools:
        return 'tool_execution'
    return 'memory_conversation'  # Skip execution, go to response


def _route_after_execution(state: InstitutionAssistantState) -> str:
    """Route after tool execution."""
    if _is_autonomy_enabled(state) or state.get('agent_plan'):
        return 'verifier'
    status = state.get('execution_status', '')
    if status == 'awaiting_confirmation':
        return 'memory_conversation'  # Ask for confirmation
    if status == 'partial_failure':
        return 'memory_conversation'  # Report partial results
    return 'memory_conversation'  # Generate response


def _route_after_verifier(state: InstitutionAssistantState) -> str:
    decision = state.get('replan_decision')
    if not decision:
        verification = state.get('verification') or {}
        decision = verification.get('decision') if isinstance(verification, dict) else None
    if decision == 'replan':
        return 'replanner'
    return 'memory_conversation'


def _route_after_replanner(state: InstitutionAssistantState) -> str:
    if state.get('replan_applied') and state.get('replan_decision') == 'replan':
        return 'tool_discovery'
    return 'memory_conversation'


def _route_after_memory(state: InstitutionAssistantState) -> str:
    """Route after memory/conversation agent."""
    if state.get('done'):
        return 'end'
    return 'end'


def build_institution_assistant_graph():
    """Build the Institutional AI Assistant LangGraph.

    Both the legacy single-tool pipeline and the bounded autonomous pipeline
    are assembled from the same agents; conditional edges select the active
    path based on state/settings flags. Confirmation-resumed runs jump from
    safety validation directly to tool execution with the saved plan.
    """
    graph = StateGraph(InstitutionAssistantState)

    # Register all agent nodes
    graph.add_node('safety_validation', safety_validation_agent)
    graph.add_node('context_loader', context_loader_agent)
    graph.add_node('supervisor', supervisor_agent)
    graph.add_node('intent_planning', intent_planning_agent)
    graph.add_node('shadow_planner', shadow_planner_agent)
    graph.add_node('autonomous_planner', autonomous_planner_agent)
    graph.add_node('tool_discovery', tool_discovery_agent)
    graph.add_node('retrieval_context', retrieval_context_agent)
    graph.add_node('tool_execution', tool_execution_agent)
    graph.add_node('verifier', verifier_agent)
    graph.add_node('replanner', replanner_agent)
    graph.add_node('memory_conversation', memory_conversation_agent)

    # Entry point
    graph.set_entry_point('safety_validation')

    # Safety -> (resume execution) / context_loader / End
    graph.add_conditional_edges(
        'safety_validation',
        _route_after_safety,
        {
            'tool_execution': 'tool_execution',
            'context_loader': 'context_loader',
            'end': END,
        },
    )

    # Context -> Supervisor
    graph.add_conditional_edges(
        'context_loader',
        _route_after_context,
        {
            'supervisor': 'supervisor',
        },
    )

    # Supervisor -> Planner (legacy or autonomous) or Memory (simple query)
    graph.add_conditional_edges(
        'supervisor',
        _route_after_supervisor,
        {
            'intent_planning': 'intent_planning',
            'autonomous_planner': 'autonomous_planner',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Legacy intent planning -> shadow planner / tool discovery / memory
    graph.add_conditional_edges(
        'intent_planning',
        _route_after_intent,
        {
            'shadow_planner': 'shadow_planner',
            'tool_discovery': 'tool_discovery',
            'memory_conversation': 'memory_conversation',
        },
    )

    graph.add_conditional_edges(
        'shadow_planner',
        _route_after_shadow,
        {
            'tool_discovery': 'tool_discovery',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Autonomous planner -> tool discovery / memory
    graph.add_conditional_edges(
        'autonomous_planner',
        _route_after_planner,
        {
            'tool_discovery': 'tool_discovery',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Tool Discovery -> Retrieval (or Memory when nothing to do)
    graph.add_conditional_edges(
        'tool_discovery',
        _route_after_discovery,
        {
            'retrieval_context': 'retrieval_context',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Retrieval -> Tool Execution or Verifier or Memory
    graph.add_conditional_edges(
        'retrieval_context',
        _route_after_retrieval,
        {
            'tool_execution': 'tool_execution',
            'verifier': 'verifier',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Tool Execution -> Verifier (autonomous) or Memory (legacy)
    graph.add_conditional_edges(
        'tool_execution',
        _route_after_execution,
        {
            'verifier': 'verifier',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Verifier -> Replanner or Memory
    graph.add_conditional_edges(
        'verifier',
        _route_after_verifier,
        {
            'replanner': 'replanner',
            'memory_conversation': 'memory_conversation',
        },
    )

    # Replanner -> Tool Discovery (corrective loop) or Memory
    graph.add_conditional_edges(
        'replanner',
        _route_after_replanner,
        {
            'tool_discovery': 'tool_discovery',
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
