"""Bounded autonomous planner node.

The planner produces a structured, multi-step ``AgentPlan`` from the live tool
catalog using the institutional LLM (primary) or a deterministic catalog
fallback. Every proposed step is validated against registry/RBAC/institution
scope/argument schema before execution. The planner never executes tools.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.core.config import get_settings
from app.services import institution_llm_service
from app.services.institution_agent.argument_builder import extract_fdr_ref
from app.services.institution_capability_context import (
    is_capability_question,
    is_feature_usage_question,
    is_policy_or_guidance_description,
)
from app.services.institution_agent.budget import (
    can_consume,
    consume,
    default_budgets,
    get_budgets,
    get_usage,
)
from app.services.institution_agent.intent_planning import (
    _ACTION_VERBS,
    _INFORMATION_QUESTION_WORDS,
    _build_catalog_index,
    _meaningful_tokens,
    _score_catalog_tool,
    _tokenize,
)
from app.services.institution_agent.plan_schema import (
    AgentPlan,
    AgentStep,
    normalize_plan_data,
    plan_to_dicts,
    validate_and_sanitize_plan,
)
from app.services.institution_agent.runtime import get_institution_runtime
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_tools import get_tool_catalog, get_tool_metadata
from app.services.institution_tools.dispatcher import list_available_tools

logger = logging.getLogger(__name__)


def _best_tool_for_text(
    text: str,
    entries: list[dict[str, Any]],
    idf: dict[str, float],
    *,
    asks_information: bool,
    asks_action: bool,
) -> dict[str, Any] | None:
    tokens = _meaningful_tokens(text)
    if not tokens:
        return None
    scored = []
    for entry in entries:
        score = _score_catalog_tool(
            tokens, entry, idf,
            asks_information=asks_information, asks_action=asks_action,
        )
        if score > 0:
            scored.append((score, entry))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], len(item[1]['tool']['name']), item[1]['tool']['name']))
    top_score, top_entry = scored[0]
    if top_score < 3.0:
        return None
    tied = [entry for score, entry in scored if abs(score - top_score) < 1e-6]
    if len(tied) > 1:
        read_only_tied = [entry for entry in tied if entry['meta'].read_only]
        if read_only_tied:
            top_entry = sorted(
                read_only_tied,
                key=lambda entry: (len(entry['tool']['name']), entry['tool']['name']),
            )[0]
    return top_entry


def _split_clauses(message: str) -> list[str]:
    clauses = [
        part.strip()
        for part in re.split(
            r'(?i)(?:\band\s+then\b|\bafter\s+that\b|\bafterwards\b|\bthen\b|\bnext\b|;|\n)',
            message or '',
        )
        if part and part.strip()
    ]
    return clauses or ([message.strip()] if message and message.strip() else [])


def _select_fallback_tools(
    message: str,
    catalog: list[dict[str, Any]],
    *,
    max_tools: int,
) -> list[str]:
    entries, idf = _build_catalog_index(catalog)
    if not entries:
        return []
    raw_tokens = set(_tokenize(message))
    asks_information = bool(raw_tokens & _INFORMATION_QUESTION_WORDS)
    asks_action = bool(raw_tokens & _ACTION_VERBS)
    selected: list[str] = []

    def add(entry: dict[str, Any] | None) -> None:
        if entry is None:
            return
        name = entry['tool']['name']
        if name not in selected:
            selected.append(name)

    clauses = _split_clauses(message)
    if len(clauses) == 1 and re.search(r'(?i)\band\b', message or ''):
        subclauses = [
            part.strip()
            for part in re.split(r'(?i)\band\b', message or '')
            if part and part.strip()
        ]
        sub_matches = [
            _best_tool_for_text(
                part, entries, idf,
                asks_information=asks_information, asks_action=asks_action,
            )
            for part in subclauses
        ]
        distinct = {
            entry['tool']['name'] for entry in sub_matches if entry is not None
        }
        if len(distinct) >= 2:
            for entry in sub_matches:
                add(entry)
        else:
            add(_best_tool_for_text(
                message, entries, idf,
                asks_information=asks_information, asks_action=asks_action,
            ))
    else:
        for clause in clauses:
            add(_best_tool_for_text(
                clause, entries, idf,
                asks_information=asks_information, asks_action=asks_action,
            ))
        if not selected:
            add(_best_tool_for_text(
                message, entries, idf,
                asks_information=asks_information, asks_action=asks_action,
            ))
    return selected[:max_tools]


def build_deterministic_plan(
    state: InstitutionAssistantState,
    catalog: list[dict[str, Any]],
) -> AgentPlan:
    """Deterministic multi-step plan derived only from catalog metadata."""
    message = state.get('user_message', '') or ''
    budgets = default_budgets()
    capability_question = is_capability_question(message)
    feature_question = is_feature_usage_question(message)
    selected_tools = _select_fallback_tools(
        message, catalog, max_tools=min(budgets['max_steps'], 6),
    )
    if capability_question:
        selected_tools = []
    elif feature_question and selected_tools:
        catalog_by_name = {tool['name']: tool for tool in catalog}
        guidance_tools = []
        for tool_name in selected_tools:
            metadata = get_tool_metadata(tool_name)
            tool = catalog_by_name.get(tool_name) or {}
            description = f"{tool.get('description', '')} {metadata.description if metadata else ''}"
            if is_policy_or_guidance_description(description):
                guidance_tools.append(tool_name)
        selected_tools = guidance_tools
    capability_answer = capability_question or (feature_question and not selected_tools)
    steps: list[dict[str, Any]] = []
    if selected_tools:
        for index, tool_name in enumerate(selected_tools):
            metadata = get_tool_metadata(tool_name)
            steps.append({
                'step_id': f's{index + 1}',
                'action': 'tool',
                'tool_name': tool_name,
                'arguments': {},
                'depends_on': [],
                'success_criteria': f'{tool_name} executes successfully.',
                'requires_confirmation': bool(
                    metadata and metadata.confirmation_required and not metadata.read_only
                ),
                'max_retries': budgets['per_tool_retries'],
                'source': 'catalog_fallback',
            })
    elif not capability_answer:
        steps.append({
            'step_id': 's1',
            'action': 'rag_retrieve',
            'query': message,
            'depends_on': [],
            'success_criteria': 'Relevant authorized evidence is retrieved.',
            'requires_confirmation': False,
            'max_retries': 0,
            'source': 'catalog_fallback',
        })
    return AgentPlan(
        intent=(
            selected_tools[0] if selected_tools else (
                'assistant_capabilities' if capability_answer else 'general_guidance'
            )
        ),
        steps=[AgentStep(**step) for step in steps],
        requires_rag=not bool(selected_tools) and not capability_answer,
        reasoning_summary=(
            f'Catalog metadata planner selected {", ".join(selected_tools)}.'
            if selected_tools else (
                'Request asks about portal/assistant features; using the live '
                'permission-filtered capability catalog.'
                if capability_answer else
                'Catalog metadata planner found no matching tool; using authorized document retrieval.'
            )
        ),
        plan_confidence=0.55 if selected_tools else (0.6 if capability_answer else 0.3),
        planner='catalog_fallback',
    )


async def autonomous_planner_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Plan a bounded multi-step execution before tool discovery/retrieval."""
    settings = get_settings()
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))
    actor_user, session, ip, _ = get_institution_runtime(state)

    catalog = await list_available_tools(actor_user) if actor_user is not None else get_tool_catalog()
    budgets = get_budgets(state, settings)
    usage = get_usage(state)
    question = state.get('user_message', '') or ''
    fdr_ref = (
        state.get('fdr_ref')
        or (state.get('resolved_references') or {}).get('fdr_ref')
        or extract_fdr_ref(question)
    )

    plan: AgentPlan | None = None
    planner_used = 'catalog_fallback'
    issues: list[str] = []
    llm_error: str | None = None
    capability_answer = is_capability_question(question) or is_feature_usage_question(question)

    if can_consume(state, 'llm_calls', settings=settings):
        context_bundle = {
            'fdr_ref': fdr_ref,
            'institution_context': state.get('institution_context') or {},
            'conversation_summary': state.get('conversation_summary') or '',
            'user_preferences': state.get('user_preferences') or '',
        }
        try:
            data, provider, llm_err = await institution_llm_service.generate_agent_plan(
                question=question,
                catalog=catalog,
                context=context_bundle,
                conversation_history=state.get('conversation_history') or [],
                max_steps=budgets['max_steps'],
                settings=settings,
            )
        except Exception as exc:
            logger.warning('Autonomous LLM planning failed: %s', type(exc).__name__)
            data, provider, llm_err = None, None, ('exception', type(exc).__name__)
        if provider is not None or llm_err is not None:
            new_usage, consumed = consume(state, 'llm_calls', settings=settings)
            if consumed:
                usage = new_usage
            else:
                data = None
        if llm_err is not None:
            llm_error = str(llm_err)[:120]
        if data is not None:
            normalized = normalize_plan_data(data)
            if normalized:
                try:
                    candidate = AgentPlan(**normalized)
                    candidate.planner = 'llm'
                    validated, candidate_issues, _ = validate_and_sanitize_plan(
                        candidate,
                        actor_user=actor_user,
                        state={**state, 'fdr_ref': fdr_ref},
                        max_steps=budgets['max_steps'],
                        max_tool_calls=budgets['max_tool_calls'],
                        max_rag_calls=budgets['max_rag_calls'],
                        per_tool_retries=budgets['per_tool_retries'],
                        allow_rag_fallback=not capability_answer,
                    )
                    has_tool_steps = any(step.action == 'tool' for step in validated.steps)
                    if has_tool_steps or not candidate.steps or candidate.requires_rag:
                        plan = validated
                        issues = candidate_issues
                        planner_used = 'llm'
                    else:
                        issues.extend(candidate_issues)
                        issues.append('LLM plan contained no executable valid tool steps; using catalog fallback.')
                except Exception as exc:
                    logger.warning('LLM plan validation failed: %s', type(exc).__name__)
                    issues.append('LLM plan failed schema validation; using catalog fallback.')

    if plan is None:
        fallback_raw = build_deterministic_plan(state, catalog)
        plan, fallback_issues, _ = validate_and_sanitize_plan(
            fallback_raw,
            actor_user=actor_user,
            state={**state, 'fdr_ref': fdr_ref},
            max_steps=budgets['max_steps'],
            max_tool_calls=budgets['max_tool_calls'],
            max_rag_calls=budgets['max_rag_calls'],
            per_tool_retries=budgets['per_tool_retries'],
            allow_rag_fallback=not capability_answer,
        )
        issues.extend(fallback_issues)
        planner_used = 'catalog_fallback'

    if plan is not None and capability_answer:
        catalog_by_name = {tool['name']: tool for tool in catalog}
        if is_capability_question(question):
            kept_steps: list[AgentStep] = []
        else:
            kept_steps = []
            for step in plan.steps:
                if step.action != 'tool':
                    continue
                tool = catalog_by_name.get(step.tool_name or '') or {}
                metadata = get_tool_metadata(step.tool_name or '')
                description = f"{tool.get('description', '')} {metadata.description if metadata else ''}"
                if is_policy_or_guidance_description(description):
                    kept_steps.append(step)
        if len(kept_steps) != len(plan.steps) or plan.requires_rag:
            plan = AgentPlan(
                intent=(
                    kept_steps[0].tool_name
                    if kept_steps and kept_steps[0].tool_name else
                    'assistant_capabilities'
                ),
                steps=kept_steps,
                requires_rag=False,
                reasoning_summary=(
                    'Feature/capability request routed to the live capability catalog.'
                ),
                plan_confidence=plan.plan_confidence,
                planner=planner_used,
            )

    # Missing required arguments on independent steps -> ask the user.
    missing: list[str] = []
    for step in plan.steps:
        if step.action == 'tool' and not step.depends_on:
            metadata = get_tool_metadata(step.tool_name or '')
            if metadata is None:
                continue
            required = metadata.input_schema.get('required') or []
            for field_name in required:
                if field_name not in (step.arguments or {}):
                    missing.append(f'{step.tool_name}:{field_name}')
    missing = list(dict.fromkeys(missing))

    steps = plan_to_dicts(plan)
    tool_names = [step['tool_name'] for step in steps if step['action'] == 'tool']
    requires_confirmation = any(step.get('requires_confirmation') for step in steps)
    execution_plan = {
        'intent': plan.intent,
        'tools': tool_names,
        'read_only': not requires_confirmation,
        'requires_confirmation': requires_confirmation,
        'requires_tools': bool(tool_names),
        'requires_rag': bool(plan.requires_rag),
        'fdr_ref': fdr_ref,
        'missing_information': missing,
        'execution_strategy': 'multi_tool' if len(tool_names) > 1 else 'single_tool',
        'dependencies': {
            step['step_id']: step['depends_on']
            for step in steps if step.get('depends_on')
        },
        'arguments': {
            step['tool_name']: step.get('arguments') or {}
            for step in steps if step['action'] == 'tool'
        },
        'reasoning_summary': plan.reasoning_summary,
        'steps': steps,
        'plan_issues': issues,
        'autonomy': True,
    }

    agent_trace.append({
        'agent': 'autonomous_planner',
        'step': 'plan_created',
        'result': plan.intent,
        'steps': [
            {
                'step_id': step['step_id'],
                'action': step['action'],
                'tool_name': step.get('tool_name'),
            }
            for step in steps
        ],
        'planner': planner_used,
        'issues': issues,
        'confidence': plan.plan_confidence,
        'llm_error': llm_error,
    })

    next_state: InstitutionAssistantState = {
        **state,
        'agent_plan': steps,
        'intent': {
            'name': plan.intent,
            'tools': tool_names,
            'read_only': not requires_confirmation,
            'planner': planner_used,
            'confidence': plan.plan_confidence,
            'autonomy': True,
        },
        'resolved_references': {
            **(state.get('resolved_references') or {}),
            **({'fdr_ref': fdr_ref} if fdr_ref else {}),
        },
        'fdr_ref': fdr_ref,
        'missing_information': missing,
        'execution_plan': execution_plan,
        'execution_status': state.get('execution_status', 'pending') or 'pending',
        'execution_status_detail': None,
        'budget_usage': usage,
        'current_step_index': 0,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'autonomous_planner',
    }

    # Persist step rows and audit plan creation when running inside a run.
    run_id = state.get('run_id')
    if session is not None and run_id:
        try:
            from app.services.institution_agent import run_store
            run = await run_store.find_run_by_id(session, run_id)
            if run is not None:
                await run_store.update_run_progress(session, run, next_state, ip=ip, actor_user=actor_user)
                await run_store.record_run_audit(
                    session, run, 'AGENT_PLAN_CREATED', ip,
                    {
                        'intent': plan.intent,
                        'planner': planner_used,
                        'step_count': len(steps),
                        'tools': tool_names,
                        'issues_count': len(issues),
                        'trace_id': state.get('trace_id'),
                    },
                    actor_user=actor_user,
                )
        except Exception:
            logger.warning('Failed to persist/audit autonomous plan.', exc_info=True)

    return next_state

async def shadow_planner_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Compute and store an autonomous shadow plan without executing it.

    Runs only when autonomy is disabled and shadow mode is enabled. Legacy
    planning/execution fields are preserved untouched; the proposed
    autonomous plan is stored in ``autonomy_shadow_plan`` for inspection.
    """
    settings = get_settings()
    autonomy = state.get('autonomy_enabled')
    if autonomy is None:
        autonomy = bool(settings.institution_agent_autonomy_enabled)
    shadow = state.get('shadow_mode')
    if shadow is None:
        shadow = bool(settings.institution_agent_shadow_mode)
    if autonomy or not shadow:
        return {**state, 'current_agent': 'shadow_planner'}

    probe_state: InstitutionAssistantState = {
        **state,
        'run_id': None,
        'agent_plan': [],
        'replan_decision': None,
        'replan_applied': False,
    }
    try:
        planned = await autonomous_planner_agent(probe_state)
    except Exception:
        logger.warning('Shadow autonomous planning failed.', exc_info=True)
        trace = list(state.get('agent_trace') or [])
        trace.append({'agent': 'shadow_planner', 'step': 'shadow_plan_failed'})
        return {**state, 'autonomy_shadow_plan': [], 'agent_trace': trace, 'current_agent': 'shadow_planner'}

    shadow_steps = [
        step for step in (planned.get('agent_plan') or []) if isinstance(step, dict)
    ]
    trace = list(state.get('agent_trace') or [])
    trace.append({
        'agent': 'shadow_planner',
        'step': 'shadow_plan_created',
        'step_count': len(shadow_steps),
        'intent': (planned.get('intent') or {}).get('name'),
        'planner': (planned.get('intent') or {}).get('planner'),
    })
    return {
        **state,
        'autonomy_shadow_plan': shadow_steps,
        'budget_usage': planned.get('budget_usage', state.get('budget_usage', {})),
        'agent_trace': trace,
        'current_agent': 'shadow_planner',
    }

