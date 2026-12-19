"""Agent 5 — Tool Execution Agent.

Responsibilities:
- Execute approved backend tools through the central dispatcher
- Validate arguments
- Verify authorization
- Check confirmation requirements
- Track execution status
- Handle failures
- Collect structured results
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_tools import dispatch, DispatchResult

logger = logging.getLogger(__name__)


async def tool_execution_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Tool Execution Agent.

    Executes selected tools through the central dispatcher with full
    security enforcement.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    tool_results: list[dict[str, Any]] = list(state.get('tool_execution_results', []))
    citations: list[dict[str, Any]] = list(state.get('citations', []))

    selected_tools = state.get('selected_tools', [])
    execution_plan = state.get('execution_plan', {})
    fdr_ref = state.get('fdr_ref') or state.get('resolved_references', {}).get('fdr_ref')

    # Extract actor info from state
    actor_user = state.get('_actor_user')
    session = state.get('_session')
    ip = state.get('_ip', '')
    user_agent = state.get('_user_agent', '')
    trace_id = state.get('trace_id', '')

    if not actor_user or not session:
        errors.append('Missing actor user or session for tool execution.')
        return {
            **state,
            'errors': errors,
            'agent_trace': agent_trace,
            'execution_status': 'error',
            'current_agent': 'tool_execution',
        }

    if not selected_tools:
        agent_trace.append({
            'agent': 'tool_execution',
            'step': 'no_tools_selected',
            'result': 'skipped',
        })
        return {
            **state,
            'agent_trace': agent_trace,
            'current_agent': 'tool_execution',
        }

    execution_status = 'completed'

    for tool_info in selected_tools:
        tool_name = tool_info['name']
        input_schema = tool_info.get('input_schema', {})

        # Build arguments from state
        arguments: dict[str, Any] = {}

        # Map common arguments from state
        if fdr_ref:
            arguments['fdr_ref'] = fdr_ref

        # Add intent-specific arguments
        intent = state.get('intent', {})
        if intent.get('name') == 'submit_correction':
            arguments['reason'] = state.get('user_message', '')
        elif intent.get('name') == 'request_renewal':
            arguments['new_fdr_number'] = ''
            arguments['bank_name'] = ''
            arguments['amount'] = 0

        # Check confirmation requirement
        from app.services.institution_tools import is_confirmation_required
        requires_confirmation = await is_confirmation_required(tool_name)

        if requires_confirmation:
            tool_results.append({
                'tool_name': tool_name,
                'success': False,
                'status': 'confirmation_required',
                'error': f'Tool "{tool_name}" requires explicit user confirmation.',
                'data': {'confirmation_required': True, 'tool_name': tool_name},
            })
            execution_status = 'awaiting_confirmation'
            agent_trace.append({
                'agent': 'tool_execution',
                'step': f'execute_{tool_name}',
                'result': 'confirmation_required',
            })
            continue

        # Dispatch the tool
        try:
            result: DispatchResult = await dispatch(
                session=session,
                tool_name=tool_name,
                arguments=arguments,
                actor_user=actor_user,
                ip=ip,
                user_agent=user_agent,
                trace_id=trace_id,
            )

            result_dict = result.to_dict()
            tool_results.append(result_dict)

            # Collect source references as citations
            for ref in result_dict.get('source_references', []):
                if ref not in citations:
                    citations.append(ref)

            if not result_dict['success']:
                execution_status = 'partial_failure'
                errors.append(f'Tool {tool_name}: {result_dict.get("error", "failed")}')

            agent_trace.append({
                'agent': 'tool_execution',
                'step': f'execute_{tool_name}',
                'result': result_dict['status'],
                'success': result_dict['success'],
            })

        except Exception as exc:
            logger.exception('Tool execution failed for %s.', tool_name)
            tool_results.append({
                'tool_name': tool_name,
                'success': False,
                'status': 'execution_failed',
                'error': str(exc),
            })
            execution_status = 'partial_failure'
            errors.append(f'Tool {tool_name} execution failed: {str(exc)}')
            agent_trace.append({
                'agent': 'tool_execution',
                'step': f'execute_{tool_name}',
                'result': 'failed',
                'error': str(exc),
            })

    return {
        **state,
        'tool_execution_results': tool_results,
        'citations': citations,
        'execution_status': execution_status,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'tool_execution',
    }
