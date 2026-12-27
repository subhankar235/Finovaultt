"""Bounded replanner node for the autonomous agent.

When the verifier requests a corrective action, the replanner proposes a small
number of new steps within the hard run budgets. Completed steps are never
re-run, loop signatures terminate replanning, and every corrective step goes
through the same registry/RBAC/schema validation as the initial plan.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.config import get_settings
from app.services import institution_llm_service
from app.services.institution_agent.budget import (
    can_consume,
    consume,
    get_budgets,
    get_usage,
    normalize_arguments,
    stable_hash,
)
from app.services.institution_agent.plan_schema import (
    AgentPlan,
    AgentStep,
    normalize_plan_data,
    validate_and_sanitize_plan,
)
from app.services.institution_agent.planner import _select_fallback_tools
from app.services.institution_agent.runtime import get_institution_runtime
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_agent.verification import _refined_query
from app.services.institution_tools import get_tool_catalog
from app.services.institution_tools.dispatcher import list_available_tools

logger = logging.getLogger(__name__)


def _pair_signature(tool_name: str, arguments: Any) -> str:
    return stable_hash({
        'tool': tool_name or '',
        'arguments': normalize_arguments(arguments or {}),
    })


def _filter_duplicate_corrective_steps(
    steps: list[AgentStep],
    existing_steps: list[dict[str, Any]],
    existing_queries: list[str],
) -> tuple[list[AgentStep], list[str]]:
    issues: list[str] = []
    kept: list[AgentStep] = []
    prior_pairs = {
        _pair_signature(str(step.get('tool_name') or ''), step.get('arguments') or {})
        for step in existing_steps if step.get('action') == 'tool'
    }
    prior_queries = {
        str(step.get('query') or '').strip().casefold()
        for step in existing_steps if step.get('action') == 'rag_retrieve'
    }
    prior_queries.update(str(q or '').strip().casefold() for q in existing_queries)
    for step in steps:
        if step.action == 'tool':
            sig = _pair_signature(step.tool_name or '', step.arguments or {})
            if sig in prior_pairs:
                issues.append(
                    f'Replanner proposed repeating identical tool/arguments for {step.tool_name}; removed.'
                )
                continue
            prior_pairs.add(sig)
        elif step.action == 'rag_retrieve':
            query_key = (step.query or '').strip().casefold()
            if query_key and query_key in prior_queries:
                issues.append('Replanner proposed a duplicate RAG query; removed.')
                continue
            if query_key:
                prior_queries.add(query_key)
        kept.append(step)
    return kept, issues


def _deterministic_corrective_steps(
    state: InstitutionAssistantState,
    catalog: list[dict[str, Any]],
    existing_steps: list[dict[str, Any]],
    *,
    remaining_steps: int,
    remaining_rag: int,
    refined_rag_query: str,
) -> tuple[AgentPlan | None, str]:
    """Build a deterministic corrective plan when the LLM is unavailable."""
    verification = state.get('verification') if isinstance(state.get('verification'), dict) else {}
    missing_evidence = list(verification.get('missing_evidence') or [])
    issues = list(verification.get('issues') or [])
    question = state.get('user_message', '') or ''
    existing_tools = {
        str(step.get('tool_name') or '') for step in existing_steps if step.get('action') == 'tool'
    }
    failed_tool_steps = [
        step for step in existing_steps
        if step.get('action') == 'tool' and step.get('status') == 'failed'
    ]
    rag_steps = [step for step in existing_steps if step.get('action') == 'rag_retrieve']
    evidence_failure = bool(missing_evidence) or any(
        term in ' '.join(issues).casefold() for term in ('evidence', 'citation', 'rag', 'document')
    )
    query_text = (
        refined_rag_query
        or verification.get('refined_rag_query')
        or _refined_query(question, list(state.get('retrieved_queries') or []))
    )
    steps: list[dict[str, Any]] = []

    if not evidence_failure and failed_tool_steps and remaining_steps > 0:
        # Prefer a different catalog tool that can still answer the request.
        candidates = _select_fallback_tools(
            question, catalog, max_tools=min(remaining_steps, 3),
        )
        for tool_name in candidates:
            if tool_name in existing_tools:
                continue
            steps.append({
                'step_id': f'r1_{len(steps) + 1}',
                'action': 'tool',
                'tool_name': tool_name,
                'arguments': {},
                'depends_on': [],
                'success_criteria': f'{tool_name} executes successfully.',
                'requires_confirmation': False,
                'max_retries': 0,
                'source': 'replanner_fallback',
            })
            break

    if not steps and remaining_rag > 0 and query_text and (
        evidence_failure or not rag_steps or failed_tool_steps
    ):
        steps.append({
            'step_id': 'r1_s1',
            'action': 'rag_retrieve',
            'query': query_text,
            'depends_on': [],
            'success_criteria': 'Relevant authorized evidence is retrieved with citations.',
            'requires_confirmation': False,
            'max_retries': 0,
            'source': 'replanner_fallback',
        })

    if not steps and remaining_steps > 0 and remaining_rag > 0 and query_text and not rag_steps:
        steps.append({
            'step_id': 'r1_s1',
            'action': 'rag_retrieve',
            'query': query_text,
            'depends_on': [],
            'success_criteria': 'Relevant authorized evidence is retrieved with citations.',
            'requires_confirmation': False,
            'max_retries': 0,
            'source': 'replanner_fallback',
        })

    if not steps:
        return None, 'replanner_fallback'
    return AgentPlan(
        intent=str(verification.get('decision') or 'replan'),
        steps=[AgentStep(**step) for step in steps],
        requires_rag=any(step['action'] == 'rag_retrieve' for step in steps),
        reasoning_summary='Deterministic corrective step from verifier findings.',
        plan_confidence=0.4,
        planner='replanner_fallback',
    ), 'replanner_fallback'


async def replanner_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Propose bounded corrective steps after a verifier ``replan`` decision."""
    settings = get_settings()
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    actor_user, session, ip, _ = get_institution_runtime(state)

    decision = str(state.get('replan_decision') or '').strip().lower()
    if decision != 'replan' and (
        state.get('verification') or {}
    ).get('decision') != 'replan':
        return {**state, 'replan_applied': False}

    budgets = get_budgets(state, settings)
    usage = get_usage(state)
    existing_steps: list[dict[str, Any]] = [
        dict(step) for step in (state.get('agent_plan') or []) if isinstance(step, dict)
    ]
    existing_ids = [str(step.get('step_id')) for step in existing_steps if step.get('step_id')]
    verification = dict(state.get('verification') or {}) if isinstance(state.get('verification'), dict) else {}

    def _terminal_without_steps(new_decision: str, reason: str) -> InstitutionAssistantState:
        completed = [
            step for step in existing_steps
            if step.get('status') == 'completed'
        ]
        if new_decision == 'fail' and completed:
            new_decision = 'finish'
        new_status = 'partial_failure' if new_decision == 'finish' else 'failed'
        verification_update = {
            **verification,
            'decision': new_decision,
            'satisfied': new_decision == 'finish',
            'issues': list(dict.fromkeys(list(verification.get('issues') or []) + [reason]))[:12],
        }
        trace = list(agent_trace)
        trace.append({
            'agent': 'replanner',
            'step': 'replan_not_possible',
            'decision': new_decision,
            'reason': reason,
        })
        next_state: InstitutionAssistantState = {
            **state,
            'verification': verification_update,
            'replan_decision': new_decision,
            'replan_reason': reason,
            'replan_applied': False,
            'execution_status': new_status,
            'execution_status_detail': reason,
            'errors': list(errors) + ([reason] if reason not in errors else []),
            'agent_trace': trace,
            'current_agent': 'replanner',
        }
        return next_state

    if state.get('loop_detected'):
        reason = state.get('loop_reason') or 'Repeated identical observation detected; replanning stopped.'
        return _terminal_without_steps('fail', reason)

    if usage.get('replans', 0) >= budgets['max_replans']:
        return _terminal_without_steps('fail', 'Replan budget exhausted.')

    remaining_steps = max(0, budgets['max_steps'] - len(existing_steps))
    remaining_tool_calls = max(0, budgets['max_tool_calls'] - usage.get('tool_calls', 0))
    remaining_rag = max(0, budgets['max_rag_calls'] - usage.get('rag_calls', 0))
    if remaining_steps <= 0 or (remaining_tool_calls <= 0 and remaining_rag <= 0):
        return _terminal_without_steps('fail', 'Step budget exhausted; no corrective step can be added.')

    catalog = await list_available_tools(actor_user) if actor_user is not None else get_tool_catalog()
    question = state.get('user_message', '') or ''
    refined_query = str(verification.get('refined_rag_query') or state.get('replan_reason') or '')
    issues = list(verification.get('issues') or [])

    candidate_plan: AgentPlan | None = None
    planner_used = 'replanner_fallback'
    plan_issues: list[str] = []
    llm_error: str | None = None
    usage_updated = usage

    if can_consume(state, 'llm_calls', settings=settings):
        try:
            completed_steps = [s for s in existing_steps if s.get('status') == 'completed']
            failed_steps = [s for s in existing_steps if s.get('status') in {'failed', 'skipped'}]
            data, provider, replan_err = await institution_llm_service.generate_replan(
                question=question,
                plan_steps=[
                    {
                        'step_id': s.get('step_id'),
                        'action': s.get('action'),
                        'tool_name': s.get('tool_name'),
                        'status': s.get('status'),
                        'arguments': s.get('arguments') or {},
                        'success_criteria': s.get('success_criteria'),
                        'error': s.get('error'),
                    }
                    for s in existing_steps
                ],
                completed_steps=completed_steps,
                failed_steps=failed_steps,
                issues=issues,
                catalog=catalog,
                remaining_steps=remaining_steps,
                refined_rag_query=refined_query,
                settings=settings,
            )
        except Exception as exc:
            logger.warning('LLM replanning failed: %s', type(exc).__name__)
            data, provider, replan_err = None, None, ('exception', type(exc).__name__)
        if provider is not None or replan_err is not None:
            new_usage, consumed = consume({**state, 'budget_usage': usage_updated}, 'llm_calls', settings=settings)
            if consumed:
                usage_updated = new_usage
        if replan_err is not None:
            llm_error = str(replan_err)[:120]
        if data is not None:
            normalized = normalize_plan_data(data)
            if normalized:
                try:
                    candidate_plan = AgentPlan(**normalized)
                    candidate_plan.planner = 'llm_replanner'
                    planner_used = 'llm_replanner'
                except Exception:
                    logger.warning('LLM replan failed schema validation.', exc_info=True)
                    plan_issues.append('LLM replan failed schema validation; using deterministic replan.')
                    candidate_plan = None

    if candidate_plan is None:
        candidate_plan, planner_used = _deterministic_corrective_steps(
            state,
            catalog,
            existing_steps,
            remaining_steps=remaining_steps,
            remaining_rag=remaining_rag,
            refined_rag_query=refined_query,
        )

    corrective_steps: list[AgentStep] = []
    validation_issues: list[str] = []
    if candidate_plan is not None and candidate_plan.steps:
        validated, validation_issues, _ = validate_and_sanitize_plan(
            candidate_plan,
            actor_user=actor_user,
            state=state,
            max_steps=remaining_steps,
            max_tool_calls=remaining_tool_calls,
            max_rag_calls=remaining_rag,
            per_tool_retries=min(budgets['per_tool_retries'], 1),
            existing_step_ids=existing_ids,
            allow_rag_fallback=False,
        )
        corrective_steps, duplicate_issues = _filter_duplicate_corrective_steps(
            validated.steps,
            existing_steps,
            [str(item.get('query') or '') for item in (state.get('retrieved_queries') or []) if isinstance(item, dict)],
        )
        validation_issues.extend(duplicate_issues)

    if not corrective_steps:
        reason = (
            validation_issues[0] if validation_issues else
            issues[0] if issues else
            'No valid corrective step was found.'
        )
        return _terminal_without_steps('fail', reason)

    combined_steps: list[dict[str, Any]] = existing_steps + [
        {
            **step.model_dump(),
            'status': 'pending',
            'attempts': 0,
            'result': None,
            'error': None,
            'source': 'replanner',
        }
        for step in corrective_steps
    ]
    new_usage, consumed = consume({**state, 'budget_usage': usage_updated}, 'replans', settings=settings)
    if not consumed:
        return _terminal_without_steps('fail', 'Replan budget exhausted.')
    usage_updated = new_usage

    tool_names = [step.get('tool_name') for step in combined_steps if step.get('action') == 'tool' and step.get('tool_name')]
    has_pending_rag = any(
        step.get('action') == 'rag_retrieve' and step.get('status') == 'pending'
        for step in combined_steps
    )
    has_pending_tools = any(
        step.get('action') == 'tool' and step.get('status') in {'pending', 'awaiting_confirmation'}
        for step in combined_steps
    )
    execution_plan = dict(state.get('execution_plan') or {})
    execution_plan.update({
        'tools': tool_names,
        'requires_tools': bool(tool_names),
        'requires_rag': has_pending_rag,
        'requires_confirmation': any(
            bool(step.get('requires_confirmation'))
            for step in combined_steps if step.get('status') == 'pending'
        ),
        'execution_strategy': 'multi_tool' if len(tool_names) > 1 else 'single_tool',
        'steps': combined_steps,
        'plan_issues': list(execution_plan.get('plan_issues') or []) + validation_issues,
        'arguments': {
            step.get('tool_name'): step.get('arguments') or {}
            for step in combined_steps if step.get('action') == 'tool' and step.get('tool_name')
        },
        'dependencies': {
            step.get('step_id'): step.get('depends_on') or []
            for step in combined_steps if step.get('depends_on')
        },
        'autonomy': True,
    })

    trace = list(agent_trace)
    trace.append({
        'agent': 'replanner',
        'step': 'replan_created',
        'planner': planner_used,
        'reason': state.get('replan_reason') or state.get('execution_status_detail') or '',
        'new_steps': [
            {
                'step_id': step.get('step_id'),
                'action': step.get('action'),
                'tool_name': step.get('tool_name'),
            }
            for step in combined_steps[len(existing_steps):]
        ],
        'validation_issues': validation_issues,
        'llm_error': llm_error,
    })

    next_state: InstitutionAssistantState = {
        **state,
        'agent_plan': combined_steps,
        'execution_plan': execution_plan,
        'intent': {
            **(state.get('intent') or {}),
            'tools': tool_names,
            'autonomy': True,
        },
        'missing_information': [],
        'verification': {
            **verification,
            'decision': 'replan',
            'satisfied': False,
            'budget_usage': usage_updated,
        },
        'replan_decision': 'replan',
        'replan_applied': True,
        'budget_usage': usage_updated,
        'execution_status': 'pending',
        'execution_status_detail': None,
        'errors': errors,
        'agent_trace': trace,
        'current_agent': 'replanner',
    }
    if not has_pending_tools and has_pending_rag:
        next_state['selected_tools'] = []

    run_id = state.get('run_id')
    if session is not None and run_id:
        try:
            from app.services.institution_agent import run_store
            run = await run_store.find_run_by_id(session, run_id)
            if run is not None:
                await run_store.update_run_progress(session, run, next_state, ip=ip, actor_user=actor_user)
                await run_store.record_run_audit(
                    session, run, 'AGENT_REPLAN_TRIGGERED', ip,
                    {
                        'reason': (state.get('replan_reason') or '')[:300],
                        'new_step_count': len(corrective_steps),
                        'replan_count': usage_updated.get('replans', 0),
                        'planner': planner_used,
                        'trace_id': state.get('trace_id'),
                    },
                    actor_user=actor_user,
                )
        except Exception:
            logger.warning('Failed to persist/audit replan.', exc_info=True)

    return next_state
