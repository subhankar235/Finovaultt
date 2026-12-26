"""Agent 5 — Tool Execution Agent.

Supports dependency-aware multi-step execution:
- Sequential execution for dependent steps
- Controlled parallel execution for independent read-only tools
- Dependency resolution (outputs from previous steps feed later steps)
- Conditional execution
- Missing argument handling (pause and ask user)
- Confirmation handling (pause before protected operations)
- Partial failure handling
- Result verification against authoritative records
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_agent.argument_builder import build_tool_arguments
from app.services.institution_agent.runtime import (
    get_idempotency_key,
    get_institution_runtime,
)
from app.services.institution_tools import (
    dispatch, DispatchResult, get_tool_metadata, create_pending_action,
    is_confirmation_required,
)

logger = logging.getLogger(__name__)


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


async def tool_execution_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Tool Execution Agent.

    Executes selected tools through the central dispatcher with full
    security enforcement. Supports dependency-aware multi-step execution:
    independent read-only tools run in parallel; dependent and
    state-changing tools run sequentially.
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
                    'confirmation_token': result.get('data', {}).get('confirmation_token'),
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
                    'confirmation_token': result.get('data', {}).get('confirmation_token'),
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
