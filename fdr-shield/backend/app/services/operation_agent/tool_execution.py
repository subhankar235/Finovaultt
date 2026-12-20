"""Agent E — Tool Execution Agent (Operation Agent).

Executes approved backend tools through the central dispatcher with full
security enforcement.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.services.operation_agent.state import OperationAgentState
from app.services.operation_tools import dispatch, DispatchResult, is_confirmation_required

logger = logging.getLogger(__name__)


async def tool_execution_agent(state: OperationAgentState) -> OperationAgentState:
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    tool_results: list[dict[str, Any]] = list(state.get('tool_execution_results', []))
    execution_status = 'completed'

    selected_tools = state.get('selected_tools', [])
    recovery_plan = state.get('recovery_plan', {})

    actor_user = state.get('_actor_user')
    session = state.get('_session')
    ip = state.get('_ip', '')
    user_agent = state.get('_user_agent', '')
    trace_id = state.get('trace_id', '')
    operation_id = state.get('operation_id', '')

    if not actor_user or not session:
        errors.append('Missing actor user or session for tool execution.')
        return {
            **state,
            'errors': errors,
            'agent_trace': agent_trace,
            'execution_status': 'error',
            'current_agent': 'tool_execution_agent',
        }

    if not selected_tools:
        agent_trace.append({
            'agent': 'tool_execution_agent',
            'step': 'no_tools_selected',
            'result': 'skipped',
        })
        return {
            **state,
            'agent_trace': agent_trace,
            'current_agent': 'tool_execution_agent',
        }

    for tool_info in selected_tools:
        tool_name = tool_info['name']
        input_schema = tool_info.get('input_schema', {})

        # Build arguments from state and plan
        arguments: dict[str, Any] = {}

        # Map common arguments from recovery plan
        if tool_name == 'requeue_eligible_task':
            # Would need specific outbox_id from investigation
            arguments['outbox_id'] = 0  # Placeholder - would be resolved from context
        elif tool_name == 'retry_failed_task':
            arguments['task_id'] = ''
        elif tool_name == 'recover_stuck_task':
            arguments['workflow_id'] = 0
        elif tool_name == 'verify_service_recovery':
            arguments['service'] = 'api'
        elif tool_name == 'verify_database_connectivity':
            arguments = {}
        elif tool_name == 'verify_redis_connectivity':
            arguments = {}
        elif tool_name == 'verify_api_recovery':
            arguments['endpoints'] = ['/health']
        elif tool_name == 'generate_operation_report':
            arguments['operation_id'] = operation_id
            arguments['include_evidence'] = True

        # Check confirmation requirement
        requires_confirmation = await is_confirmation_required(tool_name)

        if requires_confirmation:
            confirmation_id = arguments.get('_confirmation_id')
            if not confirmation_id:
                tool_results.append({
                    'tool_name': tool_name,
                    'success': False,
                    'status': 'confirmation_required',
                    'error': f'Tool "{tool_name}" requires explicit approval.',
                    'data': {'confirmation_required': True, 'tool_name': tool_name},
                })
                execution_status = 'awaiting_confirmation'
                agent_trace.append({
                    'agent': 'tool_execution_agent',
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

            if not result_dict['success']:
                execution_status = 'partial_failure'
                errors.append(f'Tool {tool_name}: {result_dict.get("error", "failed")}')

            agent_trace.append({
                'agent': 'tool_execution_agent',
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
                'agent': 'tool_execution_agent',
                'step': f'execute_{tool_name}',
                'result': 'failed',
                'error': str(exc),
            })

    return {
        **state,
        'tool_execution_results': tool_results,
        'execution_status': execution_status,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'tool_execution_agent',
    }
