"""Agent F — Verification Agent (Operation Agent).

Independently verifies that recovery actions achieved their objectives.
Never marks an operation successful just because a tool returned success.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.operation_agent.state import OperationAgentState
from app.services.operation_tools import dispatch, DispatchResult

logger = logging.getLogger(__name__)


async def verification_agent(state: OperationAgentState) -> OperationAgentState:
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    verification_results: list[dict[str, Any]] = list(state.get('verification_results', []))
    verification_evidence: list[dict[str, Any]] = list(state.get('verification_evidence', []))

    tool_results = state.get('tool_execution_results', [])
    recovery_plan = state.get('recovery_plan', {})
    verification_procedure = recovery_plan.get('verification_procedure', [])

    actor_user = state.get('_actor_user')
    session = state.get('_session')
    ip = state.get('_ip', '')
    user_agent = state.get('_user_agent', '')
    trace_id = state.get('trace_id', '')
    operation_id = state.get('operation_id', '')

    if not actor_user or not session:
        errors.append('Missing actor user or session for verification.')
        return {
            **state,
            'errors': errors,
            'agent_trace': agent_trace,
            'execution_status': 'error',
            'current_agent': 'verification_agent',
        }

    # Run verification checks
    verification_checks = []

    # Check 1: Verify no new failures
    try:
        result = await dispatch(
            session=session,
            tool_name='get_failed_tasks',
            arguments={'limit': 10},
            actor_user=actor_user,
            ip=ip,
            user_agent=user_agent,
            trace_id=trace_id,
        )
        rd = result.to_dict()
        verification_checks.append({
            'name': 'no_new_failures',
            'result': 'passed' if rd.get('success') and rd.get('data', {}).get('total_count', 0) == 0 else 'failed',
            'details': {'failed_count': rd.get('data', {}).get('total_count', 0)},
        })
    except Exception as exc:
        verification_checks.append({
            'name': 'no_new_failures',
            'result': 'failed',
            'details': {'error': str(exc)},
        })
        errors.append(f'Verification check failed: {str(exc)}')

    # Check 2: Verify service health
    try:
        result = await dispatch(
            session=session,
            tool_name='verify_service_recovery',
            arguments={'service': 'api', 'check_duration_seconds': 10},
            actor_user=actor_user,
            ip=ip,
            user_agent=user_agent,
            trace_id=trace_id,
        )
        rd = result.to_dict()
        verification_checks.append({
            'name': 'service_recovery',
            'result': 'passed' if rd.get('success') and rd.get('data', {}).get('recovered') else 'failed',
            'details': rd.get('data', {}),
        })
    except Exception as exc:
        verification_checks.append({
            'name': 'service_recovery',
            'result': 'failed',
            'details': {'error': str(exc)},
        })
        errors.append(f'Verification check failed: {str(exc)}')

    # Run formal verification tool
    try:
        result = await dispatch(
            session=session,
            tool_name='verify_recovery_result',
            arguments={
                'operation_id': operation_id,
                'verification_checks': verification_checks,
            },
            actor_user=actor_user,
            ip=ip,
            user_agent=user_agent,
            trace_id=trace_id,
        )
        rd = result.to_dict()
        verification_results.append(rd)

        verified = rd.get('data', {}).get('verified', False)
        verification_evidence.append({
            'checks_passed': rd.get('data', {}).get('checks_passed', 0),
            'checks_failed': rd.get('data', {}).get('checks_failed', 0),
            'evidence': rd.get('data', {}).get('evidence', []),
        })

        agent_trace.append({
            'agent': 'verification_agent',
            'step': 'verification_complete',
            'result': 'passed' if verified else 'failed',
            'checks_passed': rd.get('data', {}).get('checks_passed', 0),
            'checks_failed': rd.get('data', {}).get('checks_failed', 0),
        })

    except Exception as exc:
        logger.exception('Verification agent failed.')
        errors.append(f'Verification agent failed: {str(exc)}')
        agent_trace.append({
            'agent': 'verification_agent',
            'step': 'verification_failed',
            'result': 'failed',
            'error': str(exc),
        })

    return {
        **state,
        'verification_results': verification_results,
        'verification_evidence': verification_evidence,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'verification_agent',
    }
