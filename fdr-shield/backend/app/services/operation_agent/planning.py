"""Agent C — Recovery Planning Agent (Operation Agent).

Converts diagnosis into a structured recovery plan with tool selection,
arguments, preconditions, risk classification, and verification procedure.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.operation_agent.state import OperationAgentState
from app.services.operation_tools import get_tool_catalog

logger = logging.getLogger(__name__)


async def planning_agent(state: OperationAgentState) -> OperationAgentState:
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))

    root_cause = state.get('root_cause')
    investigation_results = state.get('investigation_results', [])
    incident_description = state.get('incident_description', '')

    # Build structured recovery plan
    plan = {
        'incident_description': incident_description,
        'problem': root_cause or 'No clear root cause identified',
        'confirmed_evidence': [
            r for r in investigation_results if r.get('success')
        ],
        'probable_root_cause': root_cause,
        'affected_component': _identify_affected_component(investigation_results),
        'proposed_action': _determine_proposed_action(root_cause, investigation_results),
        'required_tools': _select_required_tools(root_cause, investigation_results),
        'preconditions': _identify_preconditions(root_cause),
        'expected_outcome': _determine_expected_outcome(root_cause),
        'risk_classification': _classify_risk(root_cause),
        'required_permissions': ['admin'],
        'human_approval_required': _requires_approval(root_cause),
        'timeout_seconds': 600,
        'retry_policy': 'bounded',
        'rollback_strategy': _determine_rollback(root_cause),
        'verification_procedure': _determine_verification(root_cause),
    }

    agent_trace.append({
        'agent': 'planning_agent',
        'step': 'plan_created',
        'result': 'completed',
        'proposed_action': plan['proposed_action'],
        'risk_level': plan['risk_classification'],
        'approval_required': plan['human_approval_required'],
    })

    return {
        **state,
        'recovery_plan': plan,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'planning_agent',
    }


def _identify_affected_component(results: list[dict[str, Any]]) -> str:
    for r in results:
        if r.get('tool_name') == 'get_service_health':
            return r.get('data', {}).get('service', 'unknown')
    return 'unknown'


def _determine_proposed_action(root_cause: Optional[str], results: list[dict[str, Any]]) -> str:
    if not root_cause:
        return 'Investigate further; no clear action identified.'
    if 'dead letter' in (root_cause or '').lower():
        return 'Requeue dead-letter outbox events'
    if 'stuck' in (root_cause or '').lower():
        return 'Recover stuck tasks by releasing expired leases'
    if 'failed task' in (root_cause or '').lower():
        return 'Retry failed task executions'
    if 'unhealthy' in (root_cause or '').lower():
        return 'Recover unhealthy service'
    return f'Address: {root_cause}'


def _select_required_tools(root_cause: Optional[str], results: list[dict[str, Any]]) -> list[str]:
    tools = []
    rc = (root_cause or '').lower()

    if 'dead letter' in rc:
        tools.extend(['requeue_eligible_task', 'recover_queue_processing'])
    if 'stuck' in rc:
        tools.extend(['recover_stuck_task', 'recover_expired_task_lease'])
    if 'failed task' in rc:
        tools.extend(['retry_failed_task'])
    if 'unhealthy' in rc:
        tools.extend(['verify_service_recovery'])

    # Always include verification
    tools.append('verify_recovery_result')
    tools.append('generate_operation_report')

    # Deduplicate
    return list(dict.fromkeys(tools))


def _identify_preconditions(root_cause: Optional[str]) -> list[str]:
    preconditions = ['Admin authorization verified']
    if root_cause:
        if 'dead letter' in root_cause.lower():
            preconditions.append('Outbox event must be in dead status')
        if 'stuck' in root_cause.lower():
            preconditions.append('Worker lease must be expired')
    return preconditions


def _determine_expected_outcome(root_cause: Optional[str]) -> str:
    if not root_cause:
        return 'Investigation completed; no recovery action taken.'
    if 'dead letter' in root_cause.lower():
        return 'Dead-letter events requeued and processed successfully'
    if 'stuck' in root_cause.lower():
        return 'Stuck tasks recovered and resumed processing'
    if 'failed task' in root_cause.lower():
        return 'Failed tasks retried and completed successfully'
    return 'Service recovered and operational'


def _classify_risk(root_cause: Optional[str]) -> str:
    if not root_cause:
        return 'low'
    rc = root_cause.lower()
    if 'dead letter' in rc or 'stuck' in rc:
        return 'medium'
    if 'service restart' in rc or 'database' in rc:
        return 'high'
    return 'low'


def _requires_approval(root_cause: Optional[str]) -> bool:
    if not root_cause:
        return False
    rc = root_cause.lower()
    return 'dead letter' in rc or 'stuck' in rc or 'failed task' in rc or 'service' in rc


def _determine_rollback(root_cause: Optional[str]) -> Optional[str]:
    if 'dead letter' in (root_cause or '').lower():
        return 'Requeue can be reversed by setting status back to dead'
    if 'stuck' in (root_cause or '').lower():
        return 'Lease recovery can be reversed by re-assigning lease'
    return None


def _determine_verification(root_cause: Optional[str]) -> list[str]:
    checks = ['Verify affected service health']
    if root_cause:
        if 'dead letter' in root_cause.lower():
            checks.append('Verify outbox events are processing')
        if 'stuck' in root_cause.lower():
            checks.append('Verify tasks are no longer stuck')
    checks.append('Verify no new failures in last 5 minutes')
    return checks
