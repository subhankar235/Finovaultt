"""Structured multi-step agent plan schema and authorization validation.

The planner (LLM or deterministic fallback) only proposes a plan. Every step
is validated against the live tool registry, the authenticated actor's
permissions, institution scope, and each tool's argument schema before it is
allowed to execute. Invalid steps are removed and reported as issues.
"""

from __future__ import annotations

import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.services.institution_agent.argument_builder import build_tool_arguments
from app.services.institution_agent.budget import default_budgets
from app.services.institution_tools import get_tool_metadata
from app.services.institution_tools.dispatcher import is_tool_allowed_for_actor

_ALLOWED_ACTIONS = {'tool', 'rag_retrieve'}


class AgentStep(BaseModel):
    """One bounded step in an agent run."""

    step_id: str = Field(default='', description='Stable step identifier')
    action: Literal['tool', 'rag_retrieve'] = 'tool'
    tool_name: Optional[str] = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    success_criteria: str = ''
    requires_confirmation: bool = False
    max_retries: int = 1
    query: str = ''
    status: str = 'pending'
    attempts: int = 0
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    source: str = 'planner'

    @field_validator('depends_on', mode='before')
    @classmethod
    def _coerce_depends_on(cls, value):
        if value is None:
            return []
        if isinstance(value, str):
            return [value] if value.strip() else []
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value if item is not None and str(item).strip()]
        return []

    @field_validator('arguments', mode='before')
    @classmethod
    def _coerce_arguments(cls, value):
        return value if isinstance(value, dict) else {}

    @field_validator('max_retries', mode='before')
    @classmethod
    def _coerce_retries(cls, value):
        try:
            return max(0, min(int(value), 5))
        except (TypeError, ValueError):
            return 1

    @field_validator('step_id', mode='before')
    @classmethod
    def _coerce_step_id(cls, value):
        return str(value).strip() if value is not None else ''


class AgentPlan(BaseModel):
    """Structured plan returned by the autonomous planner / replanner."""

    intent: str = 'general_guidance'
    steps: list[AgentStep] = Field(default_factory=list)
    requires_rag: bool = False
    reasoning_summary: str = ''
    plan_confidence: float = 0.5
    planner: str = 'autonomous'


def _safe_plan_retries(state: dict[str, Any], settings=None) -> int:
    return default_budgets(settings).get('per_tool_retries', 1)


def clean_arguments(arguments: Any) -> dict[str, Any]:
    """Remove internal dispatcher/runtime keys from planner-provided arguments."""
    if not isinstance(arguments, dict):
        return {}
    return {
        str(key): value for key, value in arguments.items()
        if not str(key).startswith('_')
    }


def _argument_type_ok(value: Any, field_schema: dict[str, Any]) -> bool:
    expected = field_schema.get('type') if isinstance(field_schema, dict) else None
    if value is None:
        return False
    if expected == 'string':
        return isinstance(value, str)
    if expected == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == 'number':
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == 'boolean':
        return isinstance(value, bool)
    if expected == 'array':
        return isinstance(value, list)
    if expected == 'object':
        return isinstance(value, dict)
    return True


def _topological_order(steps: list[AgentStep]) -> tuple[list[AgentStep], list[str]]:
    """Stable topological ordering; cyclic steps are dropped with an issue."""
    issues: list[str] = []
    by_id = {step.step_id: step for step in steps}
    ordered: list[AgentStep] = []
    remaining = list(steps)
    while remaining:
        ready = [
            step for step in remaining
            if all(dep not in {s.step_id for s in remaining} for dep in step.depends_on)
        ]
        if not ready:
            cyclic = [step.step_id for step in remaining]
            issues.append(f'Cyclic or unresolved dependencies removed: {", ".join(cyclic)}')
            break
        for step in ready:
            ordered.append(step)
            remaining.remove(step)
    return ordered, issues


def validate_and_sanitize_plan(
    plan: AgentPlan,
    *,
    actor_user: Any,
    state: dict[str, Any],
    max_steps: int | None = None,
    max_tool_calls: int | None = None,
    max_rag_calls: int | None = None,
    per_tool_retries: int | None = None,
    existing_step_ids: list[str] | None = None,
    allow_rag_fallback: bool = True,
) -> tuple[AgentPlan, list[str], list[str]]:
    """Validate every proposed step against registry/RBAC/scope/schema.

    Returns ``(sanitized_plan, issues, missing_required)``.
    """
    budgets = default_budgets()
    max_steps = max_steps if max_steps is not None else budgets['max_steps']
    max_tool_calls = max_tool_calls if max_tool_calls is not None else budgets['max_tool_calls']
    max_rag_calls = max_rag_calls if max_rag_calls is not None else budgets['max_rag_calls']
    max_retries_cap = per_tool_retries if per_tool_retries is not None else budgets['per_tool_retries']

    issues: list[str] = []
    missing_required: list[str] = []
    user_message = state.get('user_message', '') or ''
    fdr_ref = state.get('fdr_ref') or state.get('resolved_references', {}).get('fdr_ref')
    prior_ids = {str(item) for item in (existing_step_ids or []) if item}
    existing_ids: set[str] = set(prior_ids)
    valid: list[AgentStep] = []
    tool_count = 0
    rag_count = 0

    explicit_steps = list(plan.steps or [])
    for raw_step in explicit_steps:
        step = raw_step.model_copy(deep=True)
        step.arguments = clean_arguments(step.arguments)
        step.status = 'pending'
        step.attempts = 0
        step.result = None

        if step.action not in _ALLOWED_ACTIONS:
            issues.append(f'Unknown step action "{step.action}" removed.')
            continue

        if len(valid) >= max_steps:
            issues.append(f'Step {step.step_id or step.tool_name or step.action} dropped: max_steps={max_steps} reached.')
            continue

        # Normalize / ensure unique stable step IDs.
        proposed_id = (step.step_id or '').strip()
        if not proposed_id or proposed_id in existing_ids:
            index = len(valid) + 1
            proposed_id = f's{index}'
            while proposed_id in existing_ids:
                index += 1
                proposed_id = f's{index}'
        step.step_id = proposed_id

        # Dependencies can only refer to earlier kept steps.
        kept_deps: list[str] = []
        for dep in step.depends_on:
            if dep in existing_ids:
                kept_deps.append(dep)
            else:
                issues.append(
                    f'Step {step.step_id} dependency "{dep}" removed (not an earlier valid step).'
                )
        step.depends_on = kept_deps

        if step.action == 'rag_retrieve':
            if rag_count >= max_rag_calls:
                issues.append(
                    f'Step {step.step_id} dropped: max_rag_calls={max_rag_calls} reached.'
                )
                continue
            step.tool_name = None
            step.arguments = {}
            step.query = (step.query or user_message).strip() or user_message
            step.requires_confirmation = False
            step.max_retries = 0
            step.success_criteria = step.success_criteria or 'Relevant authorized evidence is retrieved.'
            valid.append(step)
            existing_ids.add(step.step_id)
            rag_count += 1
            continue

        tool_name = (step.tool_name or '').strip()
        if not tool_name:
            issues.append(f'Step {step.step_id} has no tool_name and was removed.')
            continue
        metadata = get_tool_metadata(tool_name)
        if metadata is None:
            issues.append(f'Unregistered tool "{tool_name}" removed.')
            continue
        if not metadata.enabled or not getattr(metadata, 'available_to_institution_users', True):
            issues.append(f'Disabled/unavailable tool "{tool_name}" removed.')
            continue
        if actor_user is None or not is_tool_allowed_for_actor(actor_user, metadata):
            issues.append(f'Tool "{tool_name}" is not permitted for this actor and was removed.')
            continue
        if metadata.institution_scope and not getattr(actor_user, 'institution_id', None):
            issues.append(f'Institution-scoped tool "{tool_name}" removed without institution context.')
            continue
        if tool_count >= max_tool_calls:
            issues.append(f'Step {step.step_id} dropped: max_tool_calls={max_tool_calls} reached.')
            continue

        # Validate / coerce arguments against the registered input schema.
        properties = metadata.input_schema.get('properties', {}) or {}
        required = metadata.input_schema.get('required', []) or []
        given = clean_arguments(step.arguments)
        unknown = [key for key in given if key not in properties]
        if unknown:
            issues.append(
                f'Unknown argument(s) removed for {tool_name}: {", ".join(sorted(unknown))}.'
            )
        cleaned_explicit: dict[str, Any] = {}
        for key, value in given.items():
            if key not in properties:
                continue
            field_schema = properties[key] if isinstance(properties[key], dict) else {}
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            # Let the shared builder apply alias/type coercion first.
            probe = build_tool_arguments(
                {'name': tool_name, 'input_schema': {'properties': {key: field_schema}, 'required': []}},
                state,
                actor_user=actor_user,
                fdr_ref=fdr_ref,
                trace_id=state.get('trace_id'),
                explicit_arguments={key: value},
            )
            coerced = probe['arguments'].get(key)
            if coerced is None:
                continue
            if not _argument_type_ok(coerced, field_schema):
                issues.append(
                    f'Argument "{key}" for {tool_name} has invalid type and was removed.'
                )
                continue
            cleaned_explicit[key] = coerced

        built = build_tool_arguments(
            {'name': tool_name, 'input_schema': metadata.input_schema},
            state,
            actor_user=actor_user,
            fdr_ref=fdr_ref,
            trace_id=state.get('trace_id'),
            explicit_arguments=cleaned_explicit,
        )
        step.arguments = clean_arguments(built['arguments'])

        missing = list(built.get('missing_required', []))
        if missing:
            # Dependent steps may receive required values from an earlier step's output.
            if not step.depends_on:
                missing_required.extend(f'{tool_name}:{field}' for field in missing)
            # Keep the step so dependency output can resolve it at execution time;
            # independent steps with missing values will be caught by execution/verifier.
        step.tool_name = tool_name
        step.requires_confirmation = bool(metadata.confirmation_required and not metadata.read_only)
        step.max_retries = min(
            int(step.max_retries if step.max_retries is not None else max_retries_cap),
            max_retries_cap,
        )
        step.success_criteria = step.success_criteria or f'{tool_name} executes successfully.'
        step.query = ''
        valid.append(step)
        existing_ids.add(step.step_id)
        tool_count += 1

    valid, cycle_issues = _topological_order(valid)
    issues.extend(cycle_issues)

    # Ensure RAG is only represented through explicit rag_retrieve steps.
    has_rag_step = any(step.action == 'rag_retrieve' for step in valid)
    requires_rag = bool(plan.requires_rag) or has_rag_step
    if requires_rag and not has_rag_step and rag_count < max_rag_calls and len(valid) < max_steps:
        index = len(valid) + 1
        rag_id = f's{index}'
        while rag_id in {step.step_id for step in valid}:
            index += 1
            rag_id = f's{index}'
        rag_step = AgentStep(
            step_id=rag_id,
            action='rag_retrieve',
            query=user_message,
            success_criteria='Relevant authorized evidence is retrieved.',
            requires_confirmation=False,
            max_retries=0,
            source='planner',
        )
        valid.append(rag_step)
        has_rag_step = True

    # No executable steps at all -> bounded fallback to RAG retrieval.
    if not valid and allow_rag_fallback and rag_count < max_rag_calls:
        valid.append(AgentStep(
            step_id='s1',
            action='rag_retrieve',
            query=user_message,
            success_criteria='Relevant authorized evidence is retrieved.',
            requires_confirmation=False,
            max_retries=0,
            source='planner',
        ))
        requires_rag = True
        issues.append('No valid tool steps remained; fallback to authorized document retrieval.')

    sanitized = AgentPlan(
        intent=plan.intent or 'general_guidance',
        steps=valid,
        requires_rag=requires_rag,
        reasoning_summary=plan.reasoning_summary or '',
        plan_confidence=max(0.0, min(1.0, float(plan.plan_confidence or 0.0))),
        planner=plan.planner or 'autonomous',
    )
    # Deduplicate while preserving order.
    missing_required = list(dict.fromkeys(missing_required))
    return sanitized, issues, missing_required


def plan_to_dicts(plan: AgentPlan) -> list[dict[str, Any]]:
    return [step.model_dump() for step in plan.steps]


def dicts_to_plan(steps: list[dict[str, Any]], **kwargs) -> AgentPlan:
    return AgentPlan(steps=[AgentStep(**step) for step in steps], **kwargs)


def normalize_plan_data(data: Any) -> dict[str, Any] | None:
    """Normalize common LLM plan shapes into AgentPlan-compatible data."""
    if not isinstance(data, dict):
        return None
    steps_raw: list[Any] = []
    for key in ('steps', 'plan', 'execution_steps'):
        value = data.get(key)
        if isinstance(value, list) and value:
            steps_raw = value
            break
    if not steps_raw:
        selected = data.get('selected_tools') or data.get('tools') or []
        if isinstance(selected, str):
            selected = [selected]
        if isinstance(selected, list):
            for index, item in enumerate(selected):
                if isinstance(item, str):
                    steps_raw.append({
                        'step_id': f's{index + 1}',
                        'action': 'tool',
                        'tool_name': item,
                        'arguments': (data.get('arguments') or {}).get(item, {})
                        if isinstance(data.get('arguments'), dict) else {},
                    })
                elif isinstance(item, dict):
                    steps_raw.append({
                        'step_id': item.get('step_id') or f's{index + 1}',
                        'action': item.get('action') or 'tool',
                        'tool_name': item.get('tool_name') or item.get('name'),
                        'arguments': item.get('arguments') or item.get('input') or {},
                        'depends_on': item.get('depends_on') or [],
                        'success_criteria': item.get('success_criteria') or '',
                        'requires_confirmation': bool(item.get('requires_confirmation', False)),
                        'max_retries': item.get('max_retries', 1),
                    })
    if not steps_raw and isinstance(data.get('rag_steps'), list):
        steps_raw = data['rag_steps']

    steps: list[dict[str, Any]] = []
    for index, item in enumerate(steps_raw):
        if not isinstance(item, dict):
            continue
        action = str(item.get('action') or '').strip().lower()
        tool_name = item.get('tool_name') or item.get('name') or item.get('tool')
        query = item.get('query') or item.get('query_text') or ''
        if not action:
            if tool_name == 'rag_retrieve' or (not tool_name and query):
                action = 'rag_retrieve'
            else:
                action = 'tool'
        if action in {'rag', 'retrieve', 'rag_search', 'search_documents'}:
            action = 'rag_retrieve'
        args = item.get('arguments')
        if args is None:
            args = item.get('args') or item.get('input') or {}
        if isinstance(args, str):
            import json
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                args = {}
        if not isinstance(args, dict):
            args = {}
        steps.append({
            'step_id': item.get('step_id') or item.get('id') or f's{index + 1}',
            'action': action if action in _ALLOWED_ACTIONS else action,
            'tool_name': tool_name if action == 'tool' else None,
            'arguments': args if action == 'tool' else {},
            'depends_on': item.get('depends_on') or item.get('dependencies') or [],
            'success_criteria': item.get('success_criteria') or item.get('criteria') or '',
            'requires_confirmation': bool(item.get('requires_confirmation', False)),
            'max_retries': item.get('max_retries', 1),
            'query': query if action == 'rag_retrieve' else '',
            'source': item.get('source', 'planner'),
        })

    try:
        confidence = float(data.get('plan_confidence', 0.6))
    except (TypeError, ValueError):
        confidence = 0.6
    intent = data.get('intent') if isinstance(data.get('intent'), str) else 'general_guidance'
    return {
        'intent': intent or 'general_guidance',
        'steps': steps,
        'requires_rag': bool(data.get('requires_rag', False)),
        'reasoning_summary': data.get('reasoning_summary') if isinstance(data.get('reasoning_summary'), str) else '',
        'plan_confidence': max(0.0, min(1.0, confidence)),
        'planner': data.get('planner', 'llm'),
    }


def make_agent_plan_from_steps(steps: list[dict[str, Any]], *, intent: str = 'general_guidance',
                               requires_rag: bool = False, planner: str = 'autonomous',
                               reasoning_summary: str = '', plan_confidence: float = 0.5) -> AgentPlan:
    return AgentPlan(
        intent=intent,
        steps=[AgentStep(**step) for step in steps],
        requires_rag=requires_rag,
        reasoning_summary=reasoning_summary,
        plan_confidence=plan_confidence,
        planner=planner,
    )


def slugify_step_id(value: str) -> str:
    return re.sub(r'[^a-zA-Z0-9_-]+', '-', value.strip()).strip('-')[:48] or 'step'
