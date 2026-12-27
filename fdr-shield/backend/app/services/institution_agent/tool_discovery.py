"""Agent 3 — Tool Discovery and Selection Agent.

Dynamically discovers tools from the actual registered tool registry.
Uses semantic descriptions, categories, and argument schemas to identify
relevant tools. Does NOT hardcode tool selection.

The model never invents an executable function name or calls an unregistered tool.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.institution_agent.runtime import get_institution_runtime
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_tools import get_tool_catalog
from app.services.institution_tools.dispatcher import list_available_tools

logger = logging.getLogger(__name__)


async def tool_discovery_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Tool Discovery and Selection Agent.

    Discovers relevant tools from the registry based on the detected intent
    and request context. Returns structured tool information for the
    execution agent.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))

    intent = state.get('intent', {})
    plan = state.get('execution_plan', {})
    planned_tools = intent.get('tools', []) or plan.get('tools', [])
    requires_tools = bool(plan.get('requires_tools')) or bool(planned_tools)

    # Get the available tool catalog (enabled, available, and permitted for
    # the authenticated actor). The dispatcher also enforces permissions at
    # execution time, but filtering here prevents unavailable tools from ever
    # being surfaced or selected.
    actor_user, _, _, _ = get_institution_runtime(state)
    if actor_user is not None:
        catalog = await list_available_tools(actor_user)
    else:
        catalog = get_tool_catalog()
    by_name = {tool['name']: tool for tool in catalog}

    # Discover only the tools explicitly selected by the planner. General
    # guidance/RAG-only requests must NOT cause arbitrary tools to execute.
    discovered_tools: list[dict[str, Any]] = []
    selected_tools: list[dict[str, Any]] = []

    if requires_tools:
        for tool_name in planned_tools:
            tool_meta = by_name.get(tool_name)
            if tool_meta is None:
                logger.warning('Tool discovery skipped unavailable tool: %s', tool_name)
                continue
            if tool_meta in discovered_tools:
                continue
            discovered_tools.append(tool_meta)
            selected_tools.append(tool_meta)

    agent_trace.append({
        'agent': 'tool_discovery',
        'step': 'discovery_complete',
        'discovered_count': len(discovered_tools),
        'selected_count': len(selected_tools),
    })

    return {
        **state,
        'discovered_tools': discovered_tools,
        'selected_tools': selected_tools,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'tool_discovery',
    }
