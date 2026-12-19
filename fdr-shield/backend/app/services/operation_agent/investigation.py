"""Agent B — Incident Investigation Agent (Operation Agent).

Retrieves incident context, monitoring evidence, and affected component
information. Provides evidence-based diagnosis.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.operation_agent.state import OperationAgentState
from app.services.operation_tools import dispatch, DispatchResult

logger = logging.getLogger(__name__)


async def investigation_agent(state: OperationAgentState) -> OperationAgentState:
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    investigation_results: list[dict[str, Any]] = list(state.get('investigation_results', []))

    incident_description = state.get('incident_description', '')
    incident_id = state.get('incident_id')
    actor_user = state.get('_actor_user')
    session = state.get('_session')
    ip = state.get('_ip', '')
    user_agent = state.get('_user_agent', '')
    trace_id = state.get('trace_id', '')

    if not actor_user or not session:
        errors.append('Missing actor user or session for investigation.')
        return {
            **state,
            'errors': errors,
            'agent_trace': agent_trace,
            'execution_status': 'error',
            'current_agent': 'investigation_agent',
        }

    # Run investigation tools
    investigation_tools = [
        {'name': 'get_service_health', 'arguments': {'service': 'api'}},
        {'name': 'get_database_health', 'arguments': {}},
        {'name': 'get_redis_health', 'arguments': {}},
        {'name': 'get_worker_health', 'arguments': {}},
        {'name': 'get_celery_queue_status', 'arguments': {'queue_name': 'celery'}},
        {'name': 'get_failed_tasks', 'arguments': {'limit': 50}},
        {'name': 'get_stuck_tasks', 'arguments': {'sla_hours': 2}},
    ]

    for tool_info in investigation_tools:
        tool_name = tool_info['name']
        try:
            result: DispatchResult = await dispatch(
                session=session,
                tool_name=tool_name,
                arguments=tool_info['arguments'],
                actor_user=actor_user,
                ip=ip,
                user_agent=user_agent,
                trace_id=trace_id,
            )
            result_dict = result.to_dict()
            investigation_results.append(result_dict)

            if not result_dict['success']:
                errors.append(f'Investigation tool {tool_name}: {result_dict.get("error", "failed")}')

            agent_trace.append({
                'agent': 'investigation_agent',
                'step': f'investigate_{tool_name}',
                'result': result_dict['status'],
                'success': result_dict['success'],
            })

        except Exception as exc:
            logger.exception('Investigation tool %s failed.', tool_name)
            investigation_results.append({
                'tool_name': tool_name,
                'success': False,
                'status': 'execution_failed',
                'error': str(exc),
            })
            errors.append(f'Investigation tool {tool_name} execution failed: {str(exc)}')
            agent_trace.append({
                'agent': 'investigation_agent',
                'step': f'investigate_{tool_name}',
                'result': 'failed',
                'error': str(exc),
            })

    # Determine root cause from investigation results
    root_cause = _derive_root_cause(investigation_results)

    return {
        **state,
        'investigation_results': investigation_results,
        'root_cause': root_cause,
        'diagnosis_summary': _build_diagnosis(investigation_results, root_cause),
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'investigation_agent',
    }


def _derive_root_cause(results: list[dict[str, Any]]) -> Optional[str]:
    """Derive likely root cause from investigation results."""
    for result in results:
        if not result.get('success'):
            continue
        data = result.get('data', {})
        tool_name = result.get('tool_name', '')

        if tool_name == 'get_failed_tasks':
            failed = data.get('failed_tasks', [])
            dead = data.get('dead_outbox_events', [])
            if failed or dead:
                return f'Failed tasks ({len(failed)}) and dead letters ({len(dead)}) detected'

        if tool_name == 'get_stuck_tasks':
            stuck = data.get('stuck_tasks', [])
            if stuck:
                return f'Stuck tasks ({len(stuck)}) past SLA detected'

        if tool_name == 'get_service_health':
            if not data.get('healthy'):
                return f'Service {data.get("service")} unhealthy'

    return None


def _build_diagnosis(results: list[dict[str, Any]], root_cause: Optional[str]) -> str:
    if not root_cause:
        return 'No clear root cause identified from available evidence.'
    return f'Root cause: {root_cause}. Based on investigation of {len(results)} system components.'
