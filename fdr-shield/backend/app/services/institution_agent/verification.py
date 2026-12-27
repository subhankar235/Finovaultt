"""Bounded verifier/critic node for the autonomous agent.

Combines deterministic checks (step completion, missing arguments, loop/timeout
limits, RAG evidence and citation completeness) with an optional institutional
LLM critic. The verifier decides whether to finish, replan within budget, ask
the user for missing information, or fail.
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
    is_timed_out,
)
from app.services.institution_agent.runtime import get_institution_runtime
from app.services.institution_agent.state import InstitutionAssistantState

logger = logging.getLogger(__name__)


def _citation_check(rag_context: dict[str, Any]) -> dict[str, Any]:
    sources = rag_context.get('sources') if isinstance(rag_context, dict) else []
    if not isinstance(sources, list):
        sources = []
    issues: list[str] = []
    seen: set[str] = set()
    for source in sources:
        if not isinstance(source, dict):
            issues.append('Malformed citation source entry.')
            continue
        citation_id = str(source.get('citation_id') or '').strip()
        reference = str(source.get('source_reference') or '').strip()
        if not citation_id:
            issues.append('Citation source is missing citation_id.')
        elif citation_id in seen:
            issues.append(f'Duplicate citation id {citation_id}.')
        seen.add(citation_id)
        if not reference:
            issues.append(f'Citation {citation_id or "?"} is missing a source reference.')
    return {
        'valid': len(issues) == 0,
        'source_count': len(sources),
        'citation_ids': sorted(seen),
        'issues': list(dict.fromkeys(issues))[:8],
    }


def _refined_query(question: str, previous_queries: list[dict[str, Any]]) -> str:
    base = (question or '').strip()
    if len(previous_queries) >= 1:
        # Try to broaden the query with policy-related terms and avoid exact
        # repetition of the prior query.
        extra = ' AICTE FDR policy requirements procedure'
        candidate = (base + extra).strip()
        if candidate == base:
            candidate = base + ' policy'
        return candidate[:400]
    return (base + ' policy requirements').strip()[:400]


async def verifier_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Verify completed steps/evidence and decide the next bounded action."""
    settings = get_settings()
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    actor_user, session, ip, _ = get_institution_runtime(state)

    budgets = get_budgets(state, settings)
    usage = get_usage(state)
    steps: list[dict[str, Any]] = [
        dict(step) for step in (state.get('agent_plan') or []) if isinstance(step, dict)
    ]
    tool_results = list(state.get('tool_execution_results') or [])
    evidence = list(state.get('evidence') or [])
    rag_context = state.get('rag_context') if isinstance(state.get('rag_context'), dict) else {}
    missing_information = list(state.get('missing_information') or [])
    loop_detected = bool(state.get('loop_detected'))
    timed_out = is_timed_out(state)
    execution_status = state.get('execution_status', '')

    issues: list[str] = []
    missing_evidence: list[str] = []
    clarification_question = ''
    replan_reason = ''
    refined_rag_query = ''
    decision = 'finish'
    score = 1.0
    critic_used = False
    verification_source = 'deterministic'
    usage_updated = usage
    citations: dict[str, Any] = {
        'valid': True,
        'source_count': 0,
        'citation_ids': [],
        'issues': [],
    }

    awaiting_confirmation = (
        execution_status == 'awaiting_confirmation'
        or bool(state.get('pending_confirmation'))
    )
    completed_steps = [s for s in steps if s.get('status') == 'completed']
    failed_steps = [s for s in steps if s.get('status') == 'failed']
    skipped_steps = [s for s in steps if s.get('status') == 'skipped']
    pending_steps = [
        s for s in steps if s.get('status') in {'pending', 'running'}
    ]
    rag_steps = [s for s in steps if s.get('action') == 'rag_retrieve']
    rag_completed = [s for s in rag_steps if s.get('status') == 'completed']
    tool_steps = [s for s in steps if s.get('action') == 'tool']

    # Deterministic tool-result success checks (covers direct unit states).
    tool_result_success = [bool(r.get('success')) for r in tool_results if isinstance(r, dict)]
    any_tool_success = any(tool_result_success)

    # 1. Confirmation pause is a valid transition, not a failure.
    if awaiting_confirmation:
        decision = 'wait_confirmation'
    else:
        # 2. Missing required arguments -> ask the user.
        missing_arg_fields: list[str] = []
        for result in tool_results:
            if not isinstance(result, dict):
                continue
            if result.get('status') == 'missing_arguments':
                data = result.get('data') if isinstance(result.get('data'), dict) else {}
                for field_name in data.get('missing_required') or []:
                    missing_arg_fields.append(str(field_name))
        for step in steps:
            error = str(step.get('error') or '')
            if 'Missing required arguments' in error or step.get('status') == 'missing_arguments':
                missing_arg_fields.extend(missing_information)
        missing_arg_fields = list(dict.fromkeys(
            list(missing_information) + [f for f in missing_arg_fields if f]
        ))
        if missing_arg_fields:
            decision = 'ask_user'
            missing_information = missing_arg_fields
            clarification_question = (
                'Please provide the missing information: '
                + ', '.join(missing_arg_fields) + '.'
            )
            issues.append('Required information is missing: ' + ', '.join(missing_arg_fields))

        # 3. Failed/skipped steps and loop/timeout checks.
        if failed_steps and decision == 'finish':
            for step in failed_steps:
                issues.append(
                    f"Step {step.get('step_id')} ({step.get('tool_name') or step.get('action')}) failed: "
                    f"{step.get('error') or 'unknown error'}"
                )
        if skipped_steps and decision == 'finish':
            for step in skipped_steps:
                reason = step.get('error') or 'skipped due to run limits'
                issues.append(f"Step {step.get('step_id')} skipped: {reason}")
        if pending_steps and decision == 'finish':
            issues.append('Some planned steps did not finish executing.')
        if not steps and decision == 'finish':
            issues.append('No plan steps were available to verify.')
        if loop_detected and decision == 'finish':
            replan_reason = state.get('loop_reason') or 'Repeated identical step observation detected.'
            issues.append(f'Loop detected: {replan_reason}')
        if timed_out and decision == 'finish':
            issues.append('Run exceeded the configured timeout.')
            decision = 'fail'

        # 4. Evidence/citation validation.
        citations = _citation_check(rag_context)
        evidence_step_ids = []
        for step in completed_steps:
            if step.get('action') == 'rag_retrieve':
                evidence_step_ids.append(step.get('step_id'))
                result = step.get('result') if isinstance(step.get('result'), dict) else {}
                if not result.get('source_count') and not result.get('sources'):
                    missing_evidence.append(
                        f"No authorized evidence was retrieved for step {step.get('step_id')}."
                    )
        if any(step.get('action') == 'tool' for step in completed_steps) and not tool_results:
            missing_evidence.append('Completed tool steps produced no recorded tool result.')
        if rag_steps and not rag_context.get('context') and not rag_context.get('sources'):
            missing_evidence.append('No authorized document evidence was found for the request.')
        if not citations.get('valid'):
            issues.extend(citations.get('issues') or [])
            missing_evidence.extend(citations.get('issues') or [])
        if (missing_evidence or issues) and decision == 'finish':
            if not replan_reason:
                replan_reason = (missing_evidence or issues)[0]
            refined_rag_query = _refined_query(
                state.get('user_message', ''),
                list(state.get('retrieved_queries') or []),
            )

    # 5. Optional institutional LLM critic (bounded by max_llm_calls).
    critic_result: dict[str, Any] | None = None
    if (
        not awaiting_confirmation
        and decision not in {'fail'}
        and not timed_out
        and can_consume(state, 'llm_calls', settings=settings)
    ):
        try:
            critic_result, provider, critic_err = await institution_llm_service.verify_agent_result(
                question=state.get('user_message', ''),
                plan_steps=[
                    {
                        'step_id': s.get('step_id'),
                        'action': s.get('action'),
                        'tool_name': s.get('tool_name'),
                        'status': s.get('status'),
                        'success_criteria': s.get('success_criteria'),
                        'error': s.get('error'),
                    }
                    for s in steps
                ],
                tool_results=tool_results,
                evidence=evidence,
                rag_context=rag_context,
                issues=issues,
                settings=settings,
            )
            if provider is not None or critic_err is not None:
                new_usage, consumed = consume(state, 'llm_calls', settings=settings)
                if consumed:
                    usage_updated = new_usage
            if critic_result is not None:
                critic_used = True
                verification_source = 'llm_critic'
                if critic_result['issues']:
                    issues.extend(critic_result['issues'])
                if critic_result['missing_evidence']:
                    missing_evidence.extend(critic_result['missing_evidence'])
                critic_decision = critic_result['decision']
                if decision == 'finish' and critic_decision in {'replan', 'ask_user', 'fail'}:
                    decision = critic_decision
                    score = float(critic_result.get('score', 0.5))
                    if critic_decision == 'replan':
                        replan_reason = critic_result.get('replan_reason') or replan_reason or 'Verifier requested a corrective step.'
                        refined_rag_query = critic_result.get('refined_rag_query') or refined_rag_query
                    elif critic_decision == 'ask_user':
                        clarification_question = (
                            critic_result.get('clarification_question')
                            or clarification_question
                            or 'Please provide additional information to continue.'
                        )
                    elif critic_decision == 'replan' or critic_decision == 'fail':
                        pass
                elif decision == 'finish':
                    score = float(critic_result.get('score', 1.0 if critic_result.get('satisfied') else 0.6))
                if critic_decision == 'replan' and not replan_reason:
                    replan_reason = critic_result.get('replan_reason') or 'Verifier requested a corrective step.'
                if critic_decision == 'ask_user' and not clarification_question:
                    clarification_question = critic_result.get('clarification_question') or ''
        except Exception as exc:
            logger.warning('LLM verifier failed: %s', type(exc).__name__)

    # 6. Resolve decision against deterministic hard rules and budgets.
    can_replan = (
        usage_updated.get('replans', 0) < budgets['max_replans']
        and len(steps) < budgets['max_steps']
        and not timed_out
    )
    has_any_success = bool(completed_steps) or any_tool_success
    if decision == 'replan' and not can_replan:
        if has_any_success and not failed_steps:
            decision = 'finish'
            issues.append('Replan budget exhausted; finishing with available verified results.')
        elif has_any_success:
            decision = 'finish'
            issues.append('Replan budget exhausted; reporting partial results and verified issues.')
        else:
            decision = 'fail'
            issues.append('Replan budget exhausted with no completed steps.')
    # After a bounded replan has already produced completed work, keep the
    # verified partial result instead of re-planning the same failed step again.
    completed_after_replan = bool(completed_steps) and usage_updated.get('replans', 0) > 0
    unaddressed_failures = bool(failed_steps) and not completed_after_replan
    rag_budget_available = usage_updated.get('rag_calls', 0) < budgets['max_rag_calls']
    evidence_replan_needed = bool(missing_evidence) and rag_budget_available and (
        not completed_after_replan
    ) and (bool(rag_steps) or not completed_steps)
    if decision == 'finish' and (
        unaddressed_failures or loop_detected or evidence_replan_needed
    ):
        if can_replan:
            decision = 'replan'
            if not replan_reason:
                if unaddressed_failures:
                    replan_reason = (
                        f"Step {failed_steps[0].get('step_id')} failed; attempting a bounded corrective step."
                    )
                elif missing_evidence:
                    replan_reason = missing_evidence[0]
                else:
                    replan_reason = issues[0] if issues else 'Verifier found a recoverable gap.'
            refined_rag_query = refined_rag_query or _refined_query(
                state.get('user_message', ''),
                list(state.get('retrieved_queries') or []),
            )
        elif missing_evidence and not has_any_success and not rag_completed:
            decision = 'fail'
        elif (unaddressed_failures or loop_detected) and not has_any_success:
            decision = 'fail'

    # RAG evidence gaps with exhausted retrieval budget cannot be repaired by
    # replanning; fail when there is no verified tool or document evidence.
    has_rag_evidence = bool(
        (rag_context.get('context') if isinstance(rag_context, dict) else '')
        or (rag_context.get('sources') if isinstance(rag_context, dict) else [])
    )
    completed_tool_steps = [s for s in completed_steps if s.get('action') == 'tool']
    if (
        decision == 'finish'
        and missing_evidence
        and not rag_budget_available
        and not any_tool_success
        and not completed_tool_steps
        and not has_rag_evidence
    ):
        decision = 'fail'
        replan_reason = missing_evidence[0]
    if decision == 'finish' and not has_any_success and not rag_completed and not any(
        step.get('action') == 'rag_retrieve' and step.get('status') == 'completed' for step in steps
    ) and (issues or missing_evidence):
        # No results at all and something went wrong.
        if can_replan and len(steps) < budgets['max_steps']:
            decision = 'replan'
            replan_reason = replan_reason or 'No verified result was produced; attempting bounded recovery.'
        else:
            decision = 'fail'

    if decision == 'finish':
        score = min(score, 0.9) if (issues or missing_evidence) else max(score, 0.85)
        score = max(0.0, min(1.0, score))
    elif decision == 'ask_user':
        score = max(0.0, min(score, 0.5))
    elif decision == 'replan':
        score = max(0.0, min(score, 0.6))
    else:
        score = min(score, 0.25)

    issues = list(dict.fromkeys(str(item) for item in issues if item))[:12]
    missing_evidence = list(dict.fromkeys(str(item) for item in missing_evidence if item))[:12]

    # 7. Update execution state for the routed next node / final response.
    next_status = execution_status
    next_detail = state.get('execution_status_detail')
    next_missing = list(missing_information)
    next_errors = list(errors)
    if decision == 'wait_confirmation':
        next_status = 'awaiting_confirmation'
    elif decision == 'ask_user':
        next_status = 'missing_arguments'
        next_detail = 'missing_arguments'
        next_missing = list(dict.fromkeys(missing_information))
    elif decision == 'replan':
        next_status = 'replanning'
        next_detail = replan_reason or 'replan_requested'
    elif decision == 'finish':
        if execution_status in {'replanning', 'pending', ''}:
            next_status = 'completed'
        elif execution_status == 'missing_arguments':
            next_status = 'completed'
        if failed_steps or skipped_steps:
            if any(not s.get('status') == 'completed' for s in failed_steps) and completed_steps:
                next_status = 'partial_failure'
            elif failed_steps and not completed_steps:
                next_status = 'failed'
        if issues and not has_any_success and not rag_completed:
            next_status = 'failed'
        if next_status == 'failed' and execution_status == 'failed':
            next_errors = next_errors or issues[:3]
    elif decision == 'fail':
        next_status = 'failed'
        next_detail = issues[0] if issues else 'verification_failed'
        if not next_errors:
            next_errors = issues[:3]

    verification = {
        'decision': decision,
        'satisfied': decision in {'finish', 'wait_confirmation'},
        'score': round(float(score), 3),
        'issues': issues,
        'missing_evidence': missing_evidence,
        'replan_reason': replan_reason,
        'refined_rag_query': refined_rag_query,
        'clarification_question': clarification_question,
        'source': verification_source,
        'critic_used': critic_used,
        'checks': {
            'step_count': len(steps),
            'completed_step_ids': [s.get('step_id') for s in completed_steps],
            'failed_step_ids': [s.get('step_id') for s in failed_steps],
            'skipped_step_ids': [s.get('step_id') for s in skipped_steps],
            'pending_step_ids': [s.get('step_id') for s in pending_steps],
            'tool_result_count': len(tool_results),
            'evidence_item_count': len(evidence),
            'rag_step_count': len(rag_steps),
            'citation_check': citations,
            'loop_detected': loop_detected,
            'timed_out': timed_out,
        },
        'budget_usage': usage_updated,
    }

    agent_trace.append({
        'agent': 'verifier',
        'step': 'verification_completed',
        'decision': decision,
        'score': verification['score'],
        'issues_count': len(issues),
        'critic_used': critic_used,
    })

    next_state: InstitutionAssistantState = {
        **state,
        'verification': verification,
        'replan_decision': decision,
        'replan_reason': replan_reason,
        'clarification_question': clarification_question or state.get('clarification_question'),
        'missing_information': next_missing,
        'execution_status': next_status,
        'execution_status_detail': next_detail,
        'budget_usage': usage_updated,
        'errors': next_errors,
        'agent_trace': agent_trace,
        'current_agent': 'verifier',
    }

    run_id = state.get('run_id')
    if session is not None and run_id:
        try:
            from app.services.institution_agent import run_store
            run = await run_store.find_run_by_id(session, run_id)
            if run is not None:
                await run_store.update_run_progress(session, run, next_state, ip=ip, actor_user=actor_user)
                await run_store.record_run_audit(
                    session, run, 'AGENT_VERIFICATION_COMPLETED', ip,
                    {
                        'decision': decision,
                        'score': verification['score'],
                        'issues_count': len(issues),
                        'critic_used': critic_used,
                        'trace_id': state.get('trace_id'),
                    },
                    actor_user=actor_user,
                )
        except Exception:
            logger.warning('Failed to persist/audit verification.', exc_info=True)

    return next_state
