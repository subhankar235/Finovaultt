"""Agent 5 �?" Tool Execution Agent.

Supports dependency-aware multi-step execution:
- Legacy single/multi-tool pipeline (feature flag off)
- Bounded autonomous step-driven execution from a saved ``AgentPlan``
- Budget enforcement, per-tool retries and loop detection
- Confirmation pause/resume for state-changing tools (exact stored arguments)
- Partial failure handling and result verification against authoritative records
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_agent.argument_builder import build_tool_arguments
from app.services.institution_agent.budget import (
    can_consume,
    consume,
    get_budgets,
    get_usage,
    is_timed_out,
    normalize_arguments,
    stable_hash,
    step_signature,
)
from app.services.institution_agent.runtime import (
    get_idempotency_key,
    get_institution_runtime,
)
from app.services.institution_tools import (
    dispatch, DispatchResult, get_tool_metadata, create_pending_action,
    is_confirmation_required,
)

logger = logging.getLogger(__name__)

_NON_RETRYABLE_STATUSES = {
    'missing_arguments', 'unauthorized', 'invalid_arguments', 'rejected',
    'disabled', 'unavailable', 'unauthenticated', 'confirmation_invalid',
    'confirmation_consumed', 'confirmation_unauthorized', 'confirmation_mismatch',
    'confirmation_expired', 'confirmation_required', 'conflict', 'no_handler',
    'audit_failed',
}


def _build_tool_arguments(
    tool_info: dict[str, Any],
    state: InstitutionAssistantState,
    actor_user: Any,
    fdr_ref: str | None,
    trace_id: str,
    step_outputs: dict[str, dict[str, Any]],
    explicit_arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build validated arguments for a tool from its schema and state context."""
    return build_tool_arguments(
        tool_info,
        state,
        actor_user=actor_user,
        fdr_ref=fdr_ref,
        trace_id=trace_id,
        step_outputs=step_outputs,
        explicit_arguments=explicit_arguments,
    )


def _is_read_only(tool_name: str) -> bool:
    meta = get_tool_metadata(tool_name)
    return meta.read_only if meta else True


async def _execute_single_tool(
    tool_info: dict[str, Any],
    state: InstitutionAssistantState,
    actor_user: Any,
    session,
    ip: str,
    user_agent: str,
    trace_id: str,
    step_outputs: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Execute one tool through the dispatcher with full security enforcement.

    Returns a result dict with tool_name, status, data, error, etc.
    """
    tool_name = tool_info['name']

    # Build schema-driven arguments, merging planner-provided arguments with
    # authenticated runtime context and dependency outputs.
    explicit_args = (
        state.get('execution_plan', {})
        .get('arguments', {})
        .get(tool_name, {})
    )
    if not isinstance(explicit_args, dict):
        explicit_args = {}
    effective_fdr_ref = state.get('fdr_ref') or state.get('resolved_references', {}).get('fdr_ref')
    arg_result = _build_tool_arguments(
        tool_info, state, actor_user, effective_fdr_ref, trace_id,
        step_outputs, explicit_arguments=explicit_args,
    )
    arguments = arg_result['arguments']
    missing = arg_result['missing_required']

    if missing:
        return {
            'tool_name': tool_name,
            'success': False,
            'status': 'missing_arguments',
            'error': f'Missing required arguments for {tool_name}: {", ".join(missing)}',
            'data': {'missing_required': missing, 'tool_name': tool_name, 'arguments': arguments},
        }

    # Check confirmation requirement
    requires_confirmation = await is_confirmation_required(tool_name)

    if requires_confirmation:
        stored_arguments = {
            key: value for key, value in arguments.items()
            if not str(key).startswith('_')
        }
        pending_result = await create_pending_action(
            tool_name=tool_name,
            arguments=stored_arguments,
            actor_user=actor_user,
        )
        pending_action = pending_result['pending_action']
        session.add(pending_action)
        await session.flush()
        return {
            'tool_name': tool_name,
            'success': False,
            'status': 'confirmation_required',
            'error': f'Tool "{tool_name}" requires explicit user confirmation.',
            'data': {
                'confirmation_required': True,
                'tool_name': tool_name,
                'confirmation_token': pending_result['confirmation_token'],
                'expires_at': pending_result['expires_at'].isoformat(),
                'arguments': stored_arguments,
            },
        }

    idempotency_key = get_idempotency_key(state)
    if idempotency_key:
        arguments['_idempotency_key'] = idempotency_key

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
        return result_dict

    except Exception as exc:
        logger.exception('Tool execution failed for %s.', tool_name)
        return {
            'tool_name': tool_name,
            'success': False,
            'status': 'execution_failed',
            'error': str(exc),
        }


def _observation_hash(result: dict[str, Any] | None) -> str:
    result = result if isinstance(result, dict) else {}
    return stable_hash({
        'status': result.get('status'),
        'success': bool(result.get('success')),
        'data': result.get('data'),
        'error': result.get('error'),
    })


def _pair_hash(tool_name: str, arguments: Any) -> str:
    return stable_hash({
        'tool': tool_name or '',
        'arguments': normalize_arguments(arguments or {}),
    })


async def _audit_step_event(
    session,
    run,
    action: str,
    ip: str,
    actor_user: Any,
    delta: dict[str, Any],
) -> None:
    if session is None or run is None:
        return
    from app.services.institution_agent import run_store
    try:
        await run_store.record_run_audit(
            session, run, action, ip, delta, actor_user=actor_user,
        )
    except Exception:
        logger.warning('Failed to audit step event %s.', action, exc_info=True)


async def _execute_autonomous_plan(
    state: InstitutionAssistantState,
    actor_user: Any,
    session,
    ip: str,
    user_agent: str,
) -> InstitutionAssistantState:
    """Execute pending tool steps from the persisted ``agent_plan``."""
    from app.services.institution_agent import run_store

    errors: list[str] = list(state.get('errors') or [])
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace') or [])
    tool_results: list[dict[str, Any]] = list(state.get('tool_execution_results') or [])
    citations: list[dict[str, Any]] = list(state.get('citations') or [])
    step_outputs: dict[str, dict[str, Any]] = dict(state.get('step_outputs') or {})
    seen_signatures: list[str] = list(state.get('seen_step_signatures') or [])
    steps: list[dict[str, Any]] = [
        dict(step) for step in (state.get('agent_plan') or []) if isinstance(step, dict)
    ]
    trace_id = state.get('trace_id', '') or ''
    fdr_ref = state.get('fdr_ref') or (state.get('resolved_references') or {}).get('fdr_ref')
    budgets = get_budgets(state)
    usage = get_usage(state)
    working_state: dict[str, Any] = {**state, 'budget_usage': usage}

    run_id = state.get('run_id')
    run = None
    if session is not None and run_id:
        try:
            run = await run_store.find_run_by_id(session, run_id)
        except Exception:
            logger.warning('Tool execution could not load run.', exc_info=True)

    tool_steps = [step for step in steps if step.get('action') == 'tool']
    if not tool_steps:
        return {
            **state,
            'agent_plan': steps,
            'errors': errors,
            'agent_trace': agent_trace,
            'current_agent': 'tool_execution',
        }

    human_approval = state.get('human_approval') if isinstance(state.get('human_approval'), dict) else {}
    approved_token = (
        str(human_approval.get('confirmation_token') or '')
        if human_approval.get('approved') else ''
    )
    approved_step_id = str(human_approval.get('step_id') or '')
    approved_tool_name = str(human_approval.get('tool_name') or '')
    approved_arguments = human_approval.get('arguments')
    handled_approval = False
    pending_confirmation = state.get('pending_confirmation')
    pending_action_id = state.get('pending_action_id')
    confirmation_step_id = state.get('confirmation_step_id')

    if approved_token:
        # Remove the redacted prior confirmation result so the final result list
        # contains the executed result only.
        tool_results = [
            result for result in tool_results
            if not (
                isinstance(result, dict)
                and result.get('tool_name') == approved_tool_name
                and result.get('status') == 'confirmation_required'
            )
        ]
        pending_confirmation = None
        pending_action_id = None
        confirmation_step_id = None

    missing_arguments: list[str] = []
    confirmation_needed = False
    loop_detected = bool(state.get('loop_detected'))
    loop_reason = state.get('loop_reason')
    timed_out = is_timed_out(working_state)
    new_pending_action = None

    # Build pair -> observation map from earlier persisted steps to catch
    # repeated identical calls against unchanged observations before dispatch.
    executed_pairs: dict[str, str] = {}
    for prior in steps:
        if (
            prior.get('action') == 'tool'
            and prior.get('status') in {'completed', 'failed'}
            and isinstance(prior.get('result'), dict)
        ):
            executed_pairs[_pair_hash(
                str(prior.get('tool_name') or ''), prior.get('arguments') or {},
            )] = _observation_hash(prior.get('result'))

    def _skip_remaining(reason: str) -> None:
        for candidate in steps:
            if candidate.get('action') == 'tool' and candidate.get('status') in {'pending', 'running'}:
                candidate['status'] = 'skipped'
                candidate['error'] = reason
                candidate['completed_at'] = None

    def _last_observation_hash() -> str:
        if not tool_results:
            return ''
        return _observation_hash(tool_results[-1])

    agent_trace.append({
        'agent': 'tool_execution',
        'step': 'autonomous_execution_started',
        'plan_steps': len(steps),
        'tool_steps': len(tool_steps),
    })

    for step in steps:
        if step.get('action') != 'tool':
            continue
        if step.get('status') not in {'pending', 'awaiting_confirmation', 'running'}:
            continue
        if confirmation_needed or loop_detected:
            break
        if is_timed_out(working_state):
            timed_out = True
            break

        step_id = str(step.get('step_id') or '')
        tool_name = str(step.get('tool_name') or '')
        metadata = get_tool_metadata(tool_name) if tool_name else None
        if metadata is None or not metadata.enabled or not metadata.available_to_institution_users:
            reason = f'Tool "{tool_name}" is not available.'
            step['status'] = 'failed'
            step['error'] = reason
            result_dict = {
                'tool_name': tool_name,
                'success': False,
                'status': 'unavailable',
                'error': reason,
                'data': {},
            }
            step['result'] = {
                'success': False,
                'status': 'unavailable',
                'error': reason,
            }
            tool_results.append(result_dict)
            errors.append(f'Tool {tool_name}: {reason}')
            loop_or_budget_stop = False
            continue

        # Dependencies must have completed first.
        dep_issue = None
        status_by_id = {str(s.get('step_id')): s.get('status') for s in steps}
        for dep in step.get('depends_on') or []:
            if status_by_id.get(str(dep)) != 'completed':
                dep_issue = f'Dependency {dep} did not complete successfully.'
                break
        if dep_issue:
            step['status'] = 'skipped'
            step['error'] = dep_issue
            continue

        is_approved_step = bool(
            approved_token
            and not handled_approval
            and (
                (approved_step_id and step_id == approved_step_id)
                or (not approved_step_id and tool_name == approved_tool_name)
            )
        )

        if is_approved_step:
            if approved_tool_name and tool_name != approved_tool_name:
                reason = 'Confirmation token does not match the saved plan step.'
                step['status'] = 'failed'
                step['error'] = reason
                tool_results.append({
                    'tool_name': tool_name,
                    'success': False,
                    'status': 'confirmation_mismatch',
                    'error': reason,
                    'data': {},
                })
                errors.append(reason)
                handled_approval = True
                _skip_remaining('Confirmation mismatch; execution stopped.')
                break
            stored_args = approved_arguments if isinstance(approved_arguments, dict) else {}
            if not stored_args and isinstance(step.get('arguments'), dict):
                stored_args = step.get('arguments') or {}
            dispatch_args = {
                key: value for key, value in stored_args.items()
                if not str(key).startswith('_')
            }
            dispatch_args['_confirmation_id'] = approved_token
            if get_idempotency_key(state) and '_idempotency_key' not in dispatch_args:
                base_key = get_idempotency_key(state)
                dispatch_args['_idempotency_key'] = (
                    f'{base_key}:{step_id}' if len(tool_steps) > 1 else base_key
                )
            # Budget checks occur before dispatch. Check both limits before
            # consuming either so a skipped step does not distort usage.
            if not can_consume(working_state, 'steps_executed', settings=None):
                reason = 'Run step budget exhausted before confirmation could execute.'
                step['status'] = 'skipped'
                step['error'] = reason
                errors.append(reason)
                _skip_remaining('Run step budget exhausted.')
                break
            if not can_consume(working_state, 'tool_calls', settings=None):
                reason = 'Run tool-call budget exhausted before confirmation could execute.'
                step['status'] = 'skipped'
                step['error'] = reason
                errors.append(reason)
                _skip_remaining('Run tool-call budget exhausted.')
                break
            new_usage, ok_steps = consume(working_state, 'steps_executed', settings=None)
            if not ok_steps:
                reason = 'Run step budget exhausted before confirmation could execute.'
                step['status'] = 'skipped'
                step['error'] = reason
                errors.append(reason)
                _skip_remaining('Run step budget exhausted.')
                break
            working_state['budget_usage'] = new_usage
            new_usage, ok_calls = consume(working_state, 'tool_calls', settings=None)
            if not ok_calls:
                reason = 'Run tool-call budget exhausted before confirmation could execute.'
                step['status'] = 'skipped'
                step['error'] = reason
                errors.append(reason)
                _skip_remaining('Run tool-call budget exhausted.')
                break
            working_state['budget_usage'] = new_usage
            usage = new_usage
            step['attempts'] = int(step.get('attempts') or 0) + 1
            step['status'] = 'running'
            handled_approval = True
            await _audit_step_event(
                session, run, 'AGENT_STEP_STARTED', ip, actor_user,
                {
                    'step_id': step_id,
                    'tool_name': tool_name,
                    'attempt': step['attempts'],
                    'resumed_from_confirmation': True,
                    'trace_id': trace_id,
                },
            )
            try:
                result: DispatchResult = await dispatch(
                    session=session,
                    tool_name=tool_name,
                    arguments=dispatch_args,
                    actor_user=actor_user,
                    ip=ip,
                    user_agent=user_agent,
                    trace_id=trace_id,
                )
                result_dict = result.to_dict()
            except Exception as exc:
                logger.exception('Confirmed tool execution failed for %s.', tool_name)
                result_dict = {
                    'tool_name': tool_name,
                    'success': False,
                    'status': 'execution_failed',
                    'error': str(exc),
                    'data': {},
                }
            result_success = bool(result_dict.get('success'))
            step['result'] = {
                'success': result_success,
                'status': result_dict.get('status'),
                'error': result_dict.get('error'),
                'data': result_dict.get('data') if result_success else None,
            }
            tool_results.append(result_dict)
            if result_success:
                step['status'] = 'completed'
                step['error'] = None
                data = result_dict.get('data') if isinstance(result_dict.get('data'), dict) else {}
                if data:
                    step_outputs[step_id] = data
                    step_outputs[tool_name] = data
                for ref in result_dict.get('source_references') or []:
                    if ref not in citations:
                        citations.append(ref)
                await _audit_step_event(
                    session, run, 'AGENT_STEP_COMPLETED', ip, actor_user,
                    {
                        'step_id': step_id,
                        'tool_name': tool_name,
                        'attempts': step['attempts'],
                        'trace_id': trace_id,
                    },
                )
            else:
                step['status'] = 'failed'
                step['error'] = str(result_dict.get('error') or 'Tool execution failed.')
                errors.append(f'Tool {tool_name}: {step["error"]}')
                await _audit_step_event(
                    session, run, 'AGENT_STEP_FAILED', ip, actor_user,
                    {
                        'step_id': step_id,
                        'tool_name': tool_name,
                        'status': result_dict.get('status'),
                        'error': step['error'][:300],
                        'trace_id': trace_id,
                    },
                )
            # Loop signature for the resumed execution too.
            observation_hash = _observation_hash(result_dict)
            signature = step_signature(tool_name, stored_args, observation_hash)
            if signature in seen_signatures:
                loop_detected = True
                loop_reason = (
                    f'Repeated identical observation for tool {tool_name} '
                    'with the same arguments.'
                )
                step['status'] = 'failed'
                step['error'] = loop_reason
                errors.append(loop_reason)
                step['result'] = {
                    'success': False,
                    'status': 'loop_detected',
                    'error': loop_reason,
                }
                break
            seen_signatures.append(signature)
            executed_pairs[_pair_hash(tool_name, stored_args)] = observation_hash
            continue

        # Build schema-driven arguments for a normal pending step.
        explicit_args = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
        tool_info = {'name': tool_name, 'input_schema': metadata.input_schema}
        arg_result = _build_tool_arguments(
            tool_info, state, actor_user, fdr_ref, trace_id,
            step_outputs, explicit_arguments=explicit_args,
        )
        arguments = arg_result['arguments']
        missing = arg_result['missing_required']
        step['arguments'] = {
            key: value for key, value in arguments.items()
            if not str(key).startswith('_')
        }

        if missing:
            reason = f'Missing required arguments for {tool_name}: {", ".join(missing)}'
            result_dict = {
                'tool_name': tool_name,
                'success': False,
                'status': 'missing_arguments',
                'error': reason,
                'data': {
                    'missing_required': missing,
                    'tool_name': tool_name,
                    'step_id': step_id,
                    'arguments': step['arguments'],
                },
            }
            step['status'] = 'failed'
            step['error'] = reason
            step['result'] = {
                'success': False,
                'status': 'missing_arguments',
                'error': reason,
            }
            tool_results.append(result_dict)
            missing_arguments.extend([f'{tool_name}:{field}' for field in missing])
            errors.append(reason)
            await _audit_step_event(
                session, run, 'AGENT_STEP_FAILED', ip, actor_user,
                {
                    'step_id': step_id,
                    'tool_name': tool_name,
                    'status': 'missing_arguments',
                    'trace_id': trace_id,
                },
            )
            continue

        requires_confirmation = bool(
            metadata.confirmation_required and not metadata.read_only
        )
        if requires_confirmation:
            stored_arguments = {
                key: value for key, value in arguments.items()
                if not str(key).startswith('_')
            }
            # Pre-execution loop check against unchanged observation state.
            pair_key = _pair_hash(tool_name, stored_arguments)
            current_obs = _last_observation_hash()
            if current_obs and executed_pairs.get(pair_key) == current_obs:
                loop_detected = True
                loop_reason = (
                    f'Repeated identical tool call {tool_name} against an unchanged '
                    'observation state.'
                )
                step['status'] = 'failed'
                step['error'] = loop_reason
                errors.append(loop_reason)
                await _audit_step_event(
                    session, run, 'AGENT_STEP_FAILED', ip, actor_user,
                    {
                        'step_id': step_id,
                        'tool_name': tool_name,
                        'status': 'loop_detected',
                        'error': loop_reason[:300],
                        'trace_id': trace_id,
                    },
                )
                break

            # Do not create a duplicate pending action when resuming an
            # already-awaiting step without an approval.
            if step.get('status') == 'awaiting_confirmation' and state.get('resume_from_confirmation'):
                step['status'] = 'failed'
                step['error'] = 'Confirmation approval was not available for the awaiting step.'
                _skip_remaining('Confirmation could not be resumed.')
                break

            pending_result = await create_pending_action(
                tool_name=tool_name,
                arguments=stored_arguments,
                actor_user=actor_user,
            )
            pending_action = pending_result['pending_action']
            session.add(pending_action)
            await session.flush()
            new_pending_action = pending_action
            token = pending_result['confirmation_token']
            expires_at = pending_result['expires_at']
            result_dict = {
                'tool_name': tool_name,
                'success': False,
                'status': 'confirmation_required',
                'error': f'Tool "{tool_name}" requires explicit user confirmation.',
                'data': {
                    'confirmation_required': True,
                    'tool_name': tool_name,
                    'step_id': step_id,
                    'confirmation_token': token,
                    'expires_at': expires_at.isoformat(),
                    'arguments': stored_arguments,
                },
            }
            tool_results.append(result_dict)
            step['status'] = 'awaiting_confirmation'
            step['result'] = {
                'success': False,
                'status': 'confirmation_required',
                'error': result_dict['error'],
            }
            step['error'] = None
            pending_confirmation = {
                'step_id': step_id,
                'tool_name': tool_name,
                'confirmation_token': token,
                'expires_at': expires_at.isoformat(),
                'arguments': stored_arguments,
            }
            confirmation_needed = True
            pending_action_id = pending_action.id
            confirmation_step_id = step_id
            agent_trace.append({
                'agent': 'tool_execution',
                'step': f'execute_{tool_name}',
                'result': 'confirmation_required',
                'step_id': step_id,
            })
            break

        # Normal step execution (with bounded retries).
        pair_key = _pair_hash(tool_name, arguments)
        current_obs = _last_observation_hash()
        if current_obs and executed_pairs.get(pair_key) == current_obs:
            loop_detected = True
            loop_reason = (
                f'Repeated identical tool call {tool_name} against an unchanged '
                'observation state.'
            )
            step['status'] = 'failed'
            step['error'] = loop_reason
            errors.append(loop_reason)
            await _audit_step_event(
                session, run, 'AGENT_STEP_FAILED', ip, actor_user,
                {
                    'step_id': step_id,
                    'tool_name': tool_name,
                    'status': 'loop_detected',
                    'error': loop_reason[:300],
                    'trace_id': trace_id,
                },
            )
            break

        # Check both limits before consuming either so a skipped step does
        # not distort budget usage.
        if not can_consume(working_state, 'steps_executed'):
            reason = 'Run step budget exhausted.'
            step['status'] = 'skipped'
            step['error'] = reason
            errors.append(reason)
            _skip_remaining('Run step budget exhausted.')
            break
        if not can_consume(working_state, 'tool_calls'):
            reason = 'Run tool-call budget exhausted.'
            step['status'] = 'skipped'
            step['error'] = reason
            errors.append(reason)
            _skip_remaining('Run tool-call budget exhausted.')
            break
        new_usage, ok_steps = consume(working_state, 'steps_executed')
        if not ok_steps:
            reason = 'Run step budget exhausted.'
            step['status'] = 'skipped'
            step['error'] = reason
            errors.append(reason)
            _skip_remaining('Run step budget exhausted.')
            break
        working_state['budget_usage'] = new_usage
        new_usage, ok_calls = consume(working_state, 'tool_calls')
        if not ok_calls:
            reason = 'Run tool-call budget exhausted.'
            step['status'] = 'skipped'
            step['error'] = reason
            errors.append(reason)
            _skip_remaining('Run tool-call budget exhausted.')
            break
        working_state['budget_usage'] = new_usage
        usage = new_usage

        max_retries = max(0, min(
            int(step.get('max_retries') or 0),
            int(budgets.get('per_tool_retries', 1)),
        ))
        max_attempts = 1 + max_retries
        base_idempotency_key = get_idempotency_key(state)
        idem_key = None
        if base_idempotency_key:
            idem_key = (
                f'{base_idempotency_key}:{step_id}'
                if len(tool_steps) > 1 else base_idempotency_key
            )

        final_result: dict[str, Any] | None = None
        for attempt_index in range(max_attempts):
            if attempt_index > 0:
                if not can_consume(working_state, 'tool_calls'):
                    break
                new_usage, ok_calls = consume(working_state, 'tool_calls')
                if not ok_calls:
                    break
                working_state['budget_usage'] = new_usage
                usage = new_usage
            step['attempts'] = int(step.get('attempts') or 0) + 1
            step['status'] = 'running'
            await _audit_step_event(
                session, run, 'AGENT_STEP_STARTED', ip, actor_user,
                {
                    'step_id': step_id,
                    'tool_name': tool_name,
                    'attempt': step['attempts'],
                    'trace_id': trace_id,
                },
            )
            dispatch_args = dict(arguments)
            if idem_key:
                dispatch_args['_idempotency_key'] = idem_key
            try:
                result: DispatchResult = await dispatch(
                    session=session,
                    tool_name=tool_name,
                    arguments=dispatch_args,
                    actor_user=actor_user,
                    ip=ip,
                    user_agent=user_agent,
                    trace_id=trace_id,
                )
                result_dict = result.to_dict()
            except Exception as exc:
                logger.exception('Autonomous tool execution failed for %s.', tool_name)
                result_dict = {
                    'tool_name': tool_name,
                    'success': False,
                    'status': 'execution_failed',
                    'error': str(exc),
                    'data': {},
                }
            final_result = result_dict
            if result_dict.get('success'):
                break
            status = str(result_dict.get('status') or '')
            if status in _NON_RETRYABLE_STATUSES or attempt_index + 1 >= max_attempts:
                break

        result_dict = final_result or {
            'tool_name': tool_name,
            'success': False,
            'status': 'execution_failed',
            'error': 'Tool execution produced no result.',
            'data': {},
        }
        result_success = bool(result_dict.get('success'))
        observation_hash = _observation_hash(result_dict)
        signature = step_signature(tool_name, arguments, observation_hash)
        repeated_signature = signature in seen_signatures
        if repeated_signature:
            loop_detected = True
            loop_reason = (
                f'Repeated identical observation for tool {tool_name} '
                'with the same arguments.'
            )

        step['result'] = {
            'success': result_success and not repeated_signature,
            'status': 'loop_detected' if repeated_signature else result_dict.get('status'),
            'error': loop_reason if repeated_signature else result_dict.get('error'),
            'data': result_dict.get('data') if result_success else None,
        }
        tool_results.append(result_dict)
        if result_success:
            data = result_dict.get('data') if isinstance(result_dict.get('data'), dict) else {}
            if data:
                step_outputs[step_id] = data
                step_outputs[tool_name] = data
            for ref in result_dict.get('source_references') or []:
                if ref not in citations:
                    citations.append(ref)
        else:
            errors.append(f'Tool {tool_name}: {result_dict.get("error") or "failed"}')

        if repeated_signature:
            step['status'] = 'failed'
            step['error'] = loop_reason
            step['result'] = {
                'success': False,
                'status': 'loop_detected',
                'error': loop_reason,
            }
            errors.append(loop_reason)
            await _audit_step_event(
                session, run, 'AGENT_STEP_FAILED', ip, actor_user,
                {
                    'step_id': step_id,
                    'tool_name': tool_name,
                    'status': 'loop_detected',
                    'error': loop_reason[:300],
                    'trace_id': trace_id,
                },
            )
            agent_trace.append({
                'agent': 'tool_execution',
                'step': f'execute_{tool_name}',
                'step_id': step_id,
                'result': 'loop_detected',
            })
            break

        seen_signatures.append(signature)
        executed_pairs[pair_key] = observation_hash

        if result_success:
            step['status'] = 'completed'
            step['error'] = None
            await _audit_step_event(
                session, run, 'AGENT_STEP_COMPLETED', ip, actor_user,
                {
                    'step_id': step_id,
                    'tool_name': tool_name,
                    'attempts': step['attempts'],
                    'trace_id': trace_id,
                },
            )
            agent_trace.append({
                'agent': 'tool_execution',
                'step': f'execute_{tool_name}',
                'step_id': step_id,
                'result': result_dict.get('status', 'completed'),
                'success': True,
            })
        else:
            step['status'] = 'failed'
            step['error'] = str(result_dict.get('error') or 'Tool execution failed.')
            await _audit_step_event(
                session, run, 'AGENT_STEP_FAILED', ip, actor_user,
                {
                    'step_id': step_id,
                    'tool_name': tool_name,
                    'status': result_dict.get('status'),
                    'attempts': step['attempts'],
                    'error': step['error'][:300],
                    'trace_id': trace_id,
                },
            )
            agent_trace.append({
                'agent': 'tool_execution',
                'step': f'execute_{tool_name}',
                'step_id': step_id,
                'result': result_dict.get('status', 'failed'),
                'success': False,
            })

    if timed_out:
        _skip_remaining('Run exceeded the configured timeout.')

    # Determine status.
    if confirmation_needed:
        execution_status = 'awaiting_confirmation'
        execution_status_detail = 'awaiting_confirmation'
    elif loop_detected:
        has_completed = any(s.get('status') == 'completed' for s in tool_steps)
        execution_status = 'partial_failure' if has_completed else 'failed'
        execution_status_detail = loop_reason or 'loop_detected'
    elif timed_out:
        has_completed = any(s.get('status') == 'completed' for s in tool_steps)
        execution_status = 'partial_failure' if has_completed else 'failed'
        execution_status_detail = 'timeout'
    else:
        statuses = [s.get('status') for s in tool_steps]
        any_completed = any(status == 'completed' for status in statuses)
        remaining_open = [
            s for s in tool_steps if s.get('status') in {'pending', 'running'}
        ]
        if remaining_open and not confirmation_needed:
            for candidate in remaining_open:
                candidate['status'] = 'skipped'
                candidate['error'] = candidate.get('error') or 'Step was not executed.'
        failed_or_skipped = [
            s for s in tool_steps if s.get('status') in {'failed', 'skipped', 'awaiting_confirmation'}
        ]
        if tool_steps and all(s.get('status') == 'completed' for s in tool_steps):
            execution_status = 'completed'
            execution_status_detail = None
        elif any_completed:
            execution_status = 'partial_failure'
            execution_status_detail = (
                failed_or_skipped[0].get('error') or 'partial_failure'
                if failed_or_skipped else 'partial_failure'
            )
        elif missing_arguments and all(
            s.get('result', {}).get('status') == 'missing_arguments'
            for s in tool_steps if s.get('status') == 'failed' and isinstance(s.get('result'), dict)
        ):
            execution_status = 'missing_arguments'
            execution_status_detail = 'missing_arguments'
        elif failed_or_skipped or missing_arguments:
            execution_status = 'failed'
            execution_status_detail = (
                failed_or_skipped[0].get('error') if failed_or_skipped else 'missing_arguments'
            )
        else:
            execution_status = 'completed'
            execution_status_detail = None

    if not confirmation_needed:
        pending_confirmation = None
        pending_action_id = None
        confirmation_step_id = None
    else:
        # Do not leak the raw confirmation token into agent_trace/step state.
        pass

    if approved_token:
        human_approval_out: dict[str, Any] = {}
        resume_flag = False
    else:
        human_approval_out = state.get('human_approval') or {}
        resume_flag = bool(state.get('resume_from_confirmation'))

    next_state: InstitutionAssistantState = {
        **state,
        'agent_plan': steps,
        'tool_execution_results': tool_results,
        'citations': citations,
        'step_outputs': step_outputs,
        'seen_step_signatures': seen_signatures,
        'budget_usage': usage,
        'execution_status': execution_status,
        'execution_status_detail': execution_status_detail,
        'pending_confirmation': pending_confirmation,
        'pending_action_id': pending_action_id,
        'confirmation_step_id': confirmation_step_id,
        'human_approval': human_approval_out,
        'resume_from_confirmation': resume_flag,
        'loop_detected': loop_detected,
        'loop_reason': loop_reason,
        'missing_information': list(dict.fromkeys(
            list(state.get('missing_information') or []) + missing_arguments
        )),
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'tool_execution',
    }

    if session is not None and run is not None:
        try:
            if confirmation_needed and new_pending_action is not None and confirmation_step_id:
                await run_store.link_pending_action_to_run(
                    session,
                    run=run,
                    step_id=confirmation_step_id,
                    pending_action=new_pending_action,
                    ip=ip,
                )
            await run_store.update_run_progress(
                session, run, next_state, ip=ip, actor_user=actor_user,
            )
        except Exception:
            logger.warning('Failed to persist tool execution progress.', exc_info=True)

    return next_state


async def tool_execution_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Tool Execution Agent.

    Executes selected tools through the central dispatcher with full
    security enforcement. In autonomous mode, executes pending steps from the
    persisted plan with budgets, retries, loop detection and resumable
    confirmation pauses. Otherwise runs the legacy dependency-aware pipeline.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    tool_results: list[dict[str, Any]] = list(state.get('tool_execution_results', []))
    citations: list[dict[str, Any]] = list(state.get('citations', []))

    selected_tools = state.get('selected_tools', [])
    execution_plan = state.get('execution_plan', {})
    fdr_ref = state.get('fdr_ref') or state.get('resolved_references', {}).get('fdr_ref')

    # Extract actor info from runtime context (contextvars bound by graph)
    actor_user, session, ip, user_agent = get_institution_runtime(state)
    trace_id = state.get('trace_id', '')

    autonomous = bool(state.get('autonomy_enabled')) or any(
        isinstance(step, dict) and step.get('action') == 'tool'
        for step in (state.get('agent_plan') or [])
    )
    if autonomous:
        if not actor_user or not session:
            errors.append('Missing actor user or session for tool execution.')
            return {
                **state,
                'errors': errors,
                'agent_trace': agent_trace,
                'execution_status': 'error',
                'current_agent': 'tool_execution',
            }
        return await _execute_autonomous_plan(
            state, actor_user, session, ip, user_agent,
        )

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

    execution_strategy = execution_plan.get('execution_strategy', 'single_tool')
    dependencies = execution_plan.get('dependencies', {})
    step_outputs: dict[str, dict[str, Any]] = {}
    execution_status = 'completed'
    missing_arguments: list[str] = []
    confirmation_needed = False

    agent_trace.append({
        'agent': 'tool_execution',
        'step': 'execution_started',
        'strategy': execution_strategy,
        'tool_count': len(selected_tools),
    })

    if execution_strategy == 'multi_tool' and len(selected_tools) > 1:
        # --- Multi-step: dependency-aware execution ---
        # Separate read-only (parallelizable) from state-changing (sequential)
        read_only_tools = [t for t in selected_tools if _is_read_only(t['name'])]
        state_changing_tools = [t for t in selected_tools if not _is_read_only(t['name'])]

        # Phase 1: Execute independent read-only tools in parallel
        if read_only_tools:
            agent_trace.append({
                'agent': 'tool_execution',
                'step': 'parallel_read_only',
                'tool_count': len(read_only_tools),
            })

            async def _run_read_only(tool_info):
                result = await _execute_single_tool(
                    tool_info, state, actor_user, session, ip, user_agent,
                    trace_id, step_outputs,
                )
                return tool_info['name'], result

            parallel_results = await asyncio.gather(
                *[_run_read_only(t) for t in read_only_tools],
                return_exceptions=True,
            )

            for tool_name, result in parallel_results:
                if isinstance(result, Exception):
                    result = {
                        'tool_name': tool_name,
                        'success': False,
                        'status': 'execution_failed',
                        'error': str(result),
                    }
                tool_results.append(result)

                # Collect outputs for dependency resolution
                if result.get('success') and result.get('data'):
                    step_outputs[tool_name] = result['data']

                # Collect citations
                for ref in result.get('source_references', []):
                    if ref not in citations:
                        citations.append(ref)

                if not result.get('success'):
                    execution_status = 'partial_failure'
                    errors.append(f'Tool {tool_name}: {result.get("error", "failed")}')

        # Phase 2: Execute state-changing tools sequentially
        for tool_info in state_changing_tools:
            tool_name = tool_info['name']
            result = await _execute_single_tool(
                tool_info, state, actor_user, session, ip, user_agent,
                trace_id, step_outputs,
            )
            tool_results.append(result)

            # Collect outputs for dependency resolution
            if result.get('success') and result.get('data'):
                step_outputs[tool_name] = result['data']

            # Collect citations
            for ref in result.get('source_references', []):
                if ref not in citations:
                    citations.append(ref)

            status = result.get('status', '')
            if status == 'confirmation_required':
                confirmation_needed = True
                execution_status = 'awaiting_confirmation'
                agent_trace.append({
                    'agent': 'tool_execution',
                    'step': f'execute_{tool_name}',
                    'result': 'confirmation_required',
                })
                break  # Stop at confirmation; wait for user
            elif status == 'missing_arguments':
                missing_args = result.get('data', {}).get('missing_required', [])
                missing_arguments.extend([f'{tool_name}:{f}' for f in missing_args])
                execution_status = 'partial_failure'
                agent_trace.append({
                    'agent': 'tool_execution',
                    'step': f'execute_{tool_name}',
                    'result': 'missing_arguments',
                    'missing': missing_args,
                })
            elif not result.get('success'):
                execution_status = 'partial_failure'
                errors.append(f'Tool {tool_name}: {result.get("error", "failed")}')
                agent_trace.append({
                    'agent': 'tool_execution',
                    'step': f'execute_{tool_name}',
                    'result': result.get('status', 'failed'),
                    'success': False,
                })
            else:
                agent_trace.append({
                    'agent': 'tool_execution',
                    'step': f'execute_{tool_name}',
                    'result': result.get('status', 'completed'),
                    'success': True,
                })

    else:
        # --- Single-tool or simple sequential execution ---
        for tool_info in selected_tools:
            tool_name = tool_info['name']
            result = await _execute_single_tool(
                tool_info, state, actor_user, session, ip, user_agent,
                trace_id, step_outputs,
            )
            tool_results.append(result)

            # Collect outputs for dependency resolution
            if result.get('success') and result.get('data'):
                step_outputs[tool_name] = result['data']

            # Collect citations
            for ref in result.get('source_references', []):
                if ref not in citations:
                    citations.append(ref)

            status = result.get('status', '')
            if status == 'confirmation_required':
                confirmation_needed = True
                execution_status = 'awaiting_confirmation'
                agent_trace.append({
                    'agent': 'tool_execution',
                    'step': f'execute_{tool_name}',
                    'result': 'confirmation_required',
                })
                break
            elif status == 'missing_arguments':
                missing_args = result.get('data', {}).get('missing_required', [])
                missing_arguments.extend([f'{tool_name}:{f}' for f in missing_args])
                execution_status = 'partial_failure'
                agent_trace.append({
                    'agent': 'tool_execution',
                    'step': f'execute_{tool_name}',
                    'result': 'missing_arguments',
                    'missing': missing_args,
                })
            elif not result.get('success'):
                execution_status = 'partial_failure'
                errors.append(f'Tool {tool_name}: {result.get("error", "failed")}')
                agent_trace.append({
                    'agent': 'tool_execution',
                    'step': f'execute_{tool_name}',
                    'result': result.get('status', 'failed'),
                    'success': False,
                })
            else:
                agent_trace.append({
                    'agent': 'tool_execution',
                    'step': f'execute_{tool_name}',
                    'result': result.get('status', 'completed'),
                    'success': True,
                })

    # If any tool is missing required arguments, report that state
    if missing_arguments and execution_status == 'completed':
        execution_status = 'missing_arguments'

    return {
        **state,
        'tool_execution_results': tool_results,
        'citations': citations,
        'execution_status': execution_status,
        'execution_status_detail': (
            'missing_arguments' if missing_arguments else
            'awaiting_confirmation' if confirmation_needed else None
        ),
        'step_outputs': step_outputs,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'tool_execution',
    }
