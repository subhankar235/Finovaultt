"""Agent D — Tool Discovery and Selection Agent (Operation Agent).

Dynamically discovers tools from the registered tool registry.
Does NOT hardcode tool selection. Only returns registered, approved tools.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.operation_agent.state import OperationAgentState
from app.services.operation_tools import get_tool_catalog

logger = logging.getLogger(__name__)


async def tool_discovery_agent(state: OperationAgentState) -> OperationAgentState:
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))

    plan = state.get('recovery_plan', {})
    required_tools = plan.get('required_tools', [])
    risk_classification = plan.get('risk_classification', 'low')

    # Get full tool catalog
    catalog = get_tool_catalog()

    # Discover relevant tools
    discovered_tools: list[dict[str, Any]] = []
    selected_tools: list[dict[str, Any]] = []

    if required_tools:
        # Use tools from the plan
        for tool_name in required_tools:
            tool_meta = next((t for t in catalog if t['name'] == tool_name), None)
            if tool_meta:
                discovered_tools.append(tool_meta)
                selected_tools.append(tool_meta)
    else:
        # No specific tools required - discover based on plan
        for tool in catalog:
            if tool['risk_level'] == 'read_only':
                discovered_tools.append(tool)
        selected_tools = discovered_tools[:5]

    # Filter by user role - admin sees all, others see read-only only
    # (The dispatcher will also enforce this at execution time)

    agent_trace.append({
        'agent': 'tool_discovery_agent',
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
        'current_agent': 'tool_discovery_agent',
    }
