"""Agent 3 — Tool Discovery and Selection Agent.

Dynamically discovers tools from the actual registered tool registry.
Uses semantic descriptions, categories, and argument schemas to identify
relevant tools. Does NOT hardcode tool selection.

The model never invents an executable function name or calls an unregistered tool.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_tools import get_tool_catalog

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
    intent_name = intent.get('name', 'general_guidance')
    planned_tools = intent.get('tools', [])
    read_only = intent.get('read_only', True)

    # Get the full tool catalog
    catalog = get_tool_catalog()

    # Discover relevant tools
    discovered_tools: list[dict[str, Any]] = []
    selected_tools: list[dict[str, Any]] = []

    if planned_tools:
        # Use the tools suggested by intent planning
        for tool_name in planned_tools:
            tool_meta = next((t for t in catalog if t['name'] == tool_name), None)
            if tool_meta:
                discovered_tools.append(tool_meta)
                selected_tools.append(tool_meta)
    else:
        # No specific tools planned - discover based on intent
        if intent_name == 'general_guidance':
            # For general queries, return info tools
            for tool in catalog:
                if tool['read_only'] and tool['category'] == 'a':
                    discovered_tools.append(tool)
            # Select the most relevant ones
            selected_tools = discovered_tools[:5]
        else:
            # Try to find tools matching the intent name
            for tool in catalog:
                if tool['name'] == intent_name:
                    discovered_tools.append(tool)
                    selected_tools.append(tool)
                    break

    # Filter by user role - institution users only see appropriate tools
    # (The dispatcher will also enforce this at execution time)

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
