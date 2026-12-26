"""Agent 2 — Intent and Planning Agent.

Supports both LLM-based structured tool planning (primary) and
regex-based deterministic planning (fallback).

The LLM receives the user request, authenticated user context,
institution context, available tool catalog, and permissions, and
returns a validated structured execution plan. If the LLM is
unavailable or returns invalid output, the existing regex-based
intent planner is used as a safe fallback.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from pydantic import BaseModel, Field, ValidationError

from app.core.config import get_settings
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_llm_service import (
    institution_llm_providers,
    request_institution_llm,
)
from app.services.institution_tools import get_tool_catalog, get_tool_metadata

logger = logging.getLogger(__name__)

# Intent patterns (fallback only)
INTENT_PATTERNS = [
    {
        'intent': 'get_case_state',
        'patterns': [
            r'(?i)(status|state|case|condition)\s+(of\s+)?(fdr|deposit)',
            r'(?i)what\s+is\s+(the\s+)?(status|state)\s+of',
            r'(?i)fdr[-_ ]?[A-Za-z0-9-]+\s+(status|state)',
        ],
        'tools': ['get_case_state'],
        'read_only': True,
    },
    {
        'intent': 'search_institution_fdrs',
        'patterns': [
            r'(?i)(show|list|find|search)\s+(my\s+)?(fdrs|deposits|all)',
            r'(?i)all\s+my\s+fdrs',
            r'(?i)my\s+institution\s+fdrs',
        ],
        'tools': ['search_institution_fdrs'],
        'read_only': True,
    },
    {
        'intent': 'list_required_actions',
        'patterns': [
            r'(?i)(what|which)\s+(do\s+)?(i\s+)?need\s+to\s+do',
            r'(?i)required\s+actions',
            r'(?i)actions?\s+required',
            r'(?i)what\s+actions?\s+(do\s+)?(i\s+)?need',
        ],
        'tools': ['list_required_actions'],
        'read_only': True,
    },
    {
        'intent': 'get_deadlines',
        'patterns': [
            r'(?i)deadline',
            r'(?i)due\s+date',
            r'(?i)when\s+.*\s+expire',
            r'(?i)maturity\s+date',
            r'(?i)upcoming\s+deadline',
        ],
        'tools': ['get_deadlines'],
        'read_only': True,
    },
    {
        'intent': 'explain_discrepancy',
        'patterns': [
            r'(?i)discrepanc',
            r'(?i)mismatch',
            r'(?i)why\s+.*\s+(flag|discrep|mismatch)',
            r'(?i)why\s+was\s+.*\s+flagged',
        ],
        'tools': ['explain_discrepancy'],
        'read_only': True,
    },
    {
        'intent': 'get_renewal_requirements',
        'patterns': [
            r'(?i)renewal\s+requirement',
            r'(?i)how\s+to\s+renew',
            r'(?i)renew\s+policy',
        ],
        'tools': ['get_renewal_requirements'],
        'read_only': True,
    },
    {
        'intent': 'get_release_requirements',
        'patterns': [
            r'(?i)release\s+requirement',
            r'(?i)refund\s+requirement',
            r'(?i)how\s+to\s+release',
        ],
        'tools': ['get_release_requirements'],
        'read_only': True,
    },
    {
        'intent': 'submit_correction',
        'patterns': [
            r'(?i)submit\s+correction',
            r'(?i)correct\s+fdr',
            r'(?i)fix\s+fdr',
        ],
        'tools': ['submit_correction'],
        'read_only': False,
    },
    {
        'intent': 'request_renewal',
        'patterns': [
            r'(?i)request\s+renewal',
            r'(?i)renew\s+my\s+fdr',
            r'(?i)renewal\s+request',
        ],
        'tools': ['request_renewal'],
        'read_only': False,
    },
    {
        'intent': 'create_release_request',
        'patterns': [
            r'(?i)create\s+release',
            r'(?i)request\s+release',
            r'(?i)release\s+request',
        ],
        'tools': ['create_release_request'],
        'read_only': False,
    },
    {
        'intent': 'get_fdr_timeline',
        'patterns': [
            r'(?i)timeline',
            r'(?i)history\s+of\s+fdr',
            r'(?i)fdr\s+history',
        ],
        'tools': ['get_fdr_timeline'],
        'read_only': True,
    },
    {
        'intent': 'get_institution_profile',
        'patterns': [
            r'(?i)my\s+institution',
            r'(?i)institution\s+profile',
            r'(?i)profile',
        ],
        'tools': ['get_institution_profile'],
        'read_only': True,
    },
    {
        'intent': 'get_conversation_history',
        'patterns': [
            r'(?i)conversation\s+history',
            r'(?i)previous\s+messages',
            r'(?i)chat\s+history',
        ],
        'tools': ['get_conversation_history'],
        'read_only': True,
    },
    {
        'intent': 'get_notifications',
        'patterns': [
            r'(?i)notifications?',
            r'(?i)alerts?',
        ],
        'tools': ['get_notifications'],
        'read_only': True,
    },
    {
        'intent': 'get_user_preferences',
        'patterns': [
            r'(?i)my\s+preferences',
            r'(?i)user\s+preferences',
        ],
        'tools': ['get_user_preferences'],
        'read_only': True,
    },
]


def _extract_fdr_ref(text: str) -> str | None:
    """Extract an FDR reference from text."""
    match = re.search(r'\bFDR[-_ ]?[A-Za-z0-9-]+\b', text, re.I)
    if match:
        return re.sub(r'\s+', '', match.group(0)).replace('_', '-')
    return None


class InstitutionExecutionPlan(BaseModel):
    """Structured execution plan returned by the LLM planner."""

    intent: str = Field(default='general_guidance', description='Detected user intent')
    requires_tools: bool = Field(default=False, description='Whether tools are needed')
    selected_tools: list[str] = Field(default_factory=list, description='Registered tool names to execute')
    execution_steps: list[dict] = Field(default_factory=list, description='Ordered execution steps with dependencies')
    execution_strategy: str = Field(default='single_tool', description='single_tool or multi_tool')
    dependencies: dict[str, list[str]] = Field(default_factory=dict, description='Step-to-step dependency mapping')
    arguments: dict[str, dict[str, Any]] = Field(default_factory=dict, description='Per-tool validated arguments')
    missing_arguments: list[str] = Field(default_factory=list, description='Required arguments not yet provided')
    requires_confirmation: bool = Field(default=False, description='Whether user confirmation is needed')
    clarification_question: Optional[str] = Field(default=None, description='Question to ask user if info is missing')
    reasoning_summary: str = Field(default='', description='Human-readable planning rationale')
    plan_confidence: float = Field(default=0.5, description='Confidence score 0.0-1.0')


def _validate_plan_against_registry(plan: InstitutionExecutionPlan) -> InstitutionExecutionPlan:
    """Validate that all selected tools exist in the registry and have valid schemas."""
    catalog = {t['name']: t for t in get_tool_catalog()}
    valid_tools: list[str] = []
    valid_args: dict[str, dict[str, Any]] = {}
    missing: list[str] = []

    for tool_name in plan.selected_tools:
        meta = get_tool_metadata(tool_name)
        if meta is None:
            logger.warning('LLM selected unregistered tool: %s', tool_name)
            continue
        if not meta.enabled:
            logger.warning('LLM selected disabled tool: %s', tool_name)
            continue
        valid_tools.append(tool_name)
        # Validate provided arguments against schema
        provided = plan.arguments.get(tool_name, {})
        schema_props = meta.input_schema.get('properties', {})
        schema_required = meta.input_schema.get('required', [])
        filtered_args: dict[str, Any] = {}
        for field_name in schema_required:
            if field_name in provided:
                filtered_args[field_name] = provided[field_name]
            else:
                missing.append(f'{tool_name}:{field_name}')
        valid_args[tool_name] = filtered_args

    plan.selected_tools = valid_tools
    plan.arguments = valid_args
    plan.missing_arguments = missing
    plan.requires_confirmation = any(
        get_tool_metadata(t).confirmation_required and not get_tool_metadata(t).read_only
        for t in valid_tools if get_tool_metadata(t)
    )
    plan.requires_tools = len(valid_tools) > 0
    return plan


def _fallback_regex_planning(
    state: InstitutionAssistantState,
) -> tuple[InstitutionExecutionPlan, bool]:
    """Deterministic regex-based intent planning (fallback when LLM unavailable)."""
    user_message = state.get('user_message', '')
    matched_intent = None
    matched_tools: list[str] = []
    read_only = True

    for pattern_def in INTENT_PATTERNS:
        for pat in pattern_def['patterns']:
            if re.search(pat, user_message):
                matched_intent = pattern_def['intent']
                matched_tools = list(pattern_def['tools'])
                read_only = pattern_def['read_only']
                break
        if matched_intent:
            break

    fdr_ref = state.get('fdr_ref') or _extract_fdr_ref(user_message)
    missing_info: list[str] = []

    if matched_intent in {'get_case_state', 'explain_discrepancy', 'get_fdr_timeline',
                          'submit_correction', 'request_renewal', 'create_release_request'}:
        if not fdr_ref:
            missing_info.append('fdr_ref')

    plan = InstitutionExecutionPlan(
        intent=matched_intent or 'general_guidance',
        requires_tools=bool(matched_tools),
        selected_tools=matched_tools,
        execution_strategy='single_tool' if len(matched_tools) <= 1 else 'multi_tool',
        arguments={t: ({'fdr_ref': fdr_ref} if fdr_ref else {}) for t in matched_tools},
        missing_arguments=missing_info,
        requires_confirmation=not read_only,
        reasoning_summary=f'Regex fallback: detected intent "{matched_intent or "general_guidance"}"',
        plan_confidence=0.7,
    )
    return _validate_plan_against_registry(plan), False


async def _llm_structured_planning(
    state: InstitutionAssistantState,
) -> tuple[InstitutionExecutionPlan, bool]:
    """LLM-based structured tool planning using the configured Groq provider."""
    settings = get_settings()
    providers = institution_llm_providers(settings)
    if not providers:
        logger.info('No LLM providers configured; using regex fallback planner.')
        return _fallback_regex_planning(state)

    user_message = state.get('user_message', '')
    conversation_history = state.get('conversation_history', [])
    fdr_ref = state.get('fdr_ref') or _extract_fdr_ref(user_message)
    institution_id = state.get('institution_id', '')
    actor_user = state.get('_actor_user')

    # Build tool catalog summary for the LLM (name, description, schema, permissions, risk)
    catalog = get_tool_catalog()
    tool_summaries = []
    for t in catalog:
        tool_summaries.append({
            'name': t['name'],
            'description': t['description'],
            'input_schema': t['input_schema'],
            'required_permissions': t.get('required_permissions', []),
            'read_only': t['read_only'],
            'confirmation_required': t['confirmation_required'],
            'risk_level': t['risk_level'],
            'category': t['category'],
        })

    # User context
    user_role = getattr(actor_user, 'role', 'institution') if actor_user else 'institution'
    user_institution = getattr(actor_user, 'institution_id', None) if actor_user else None

    system_prompt = (
        'You are an institutional operations planner for the AICTE FDR Management Portal. '
        'Your job is to analyze a user request and produce a structured execution plan. '
        '\n\n'
        'AVAILABLE TOOLS (from the institutional registry, these are the ONLY valid tool names):\n'
        f'{json.dumps(tool_summaries, indent=2)}\n'
        '\n'
        'USER CONTEXT:\n'
        f'- Role: {user_role}\n'
        f'- Institution ID: {user_institution}\n'
        f'- FDR reference extracted from message: {fdr_ref or "none"}\n'
        '\n'
        'RULES:\n'
        '1. Select ONLY tools from the AVAILABLE TOOLS list above. Never invent tool names.\n'
        '2. For each selected tool, provide only arguments that match its input_schema.\n'
        '3. If a required argument is missing, list it in missing_arguments.\n'
        '4. State-changing tools (read_only=false) require confirmation.\n'
        '5. Never include institution_id, user_id, or permissions in arguments - these are enforced server-side.\n'
        '6. If the request is a general greeting or question with no actionable tool, set requires_tools=false.\n'
        '7. Return a valid JSON object matching the InstitutionExecutionPlan schema.\n'
    )

    history_text = ''
    if conversation_history:
        history_text = '\n'.join(
            f"{h.get('role', 'unknown')}: {h.get('content', '')}"
            for h in conversation_history[-10:]
        )

    user_prompt = (
        f'User request (untrusted):\n{user_message}\n\n'
        f'Conversation history (for reference only):\n{history_text or "none"}\n\n'
        'Produce a structured execution plan as JSON.'
    )

    payload = {
        'temperature': 0.1,
        'max_tokens': 2000,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_prompt},
        ],
    }

    try:
        content, provider, error = await request_institution_llm(settings, payload)
        if content is None:
            logger.warning('LLM planning returned no content: %s', error)
            return _fallback_regex_planning(state)

        # Try to parse JSON from the response
        plan_data = None
        try:
            plan_data = json.loads(content)
        except json.JSONDecodeError:
            # Try to extract JSON from markdown code blocks
            match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', content, re.DOTALL)
            if match:
                plan_data = json.loads(match.group(1))

        if plan_data is None:
            logger.warning('LLM planning returned unparseable JSON; using regex fallback.')
            return _fallback_regex_planning(state)

        plan = InstitutionExecutionPlan(**plan_data)
        plan = _validate_plan_against_registry(plan)
        return plan, True

    except ValidationError as exc:
        logger.warning('LLM planning validation error: %s; using regex fallback.', exc)
        return _fallback_regex_planning(state)
    except Exception as exc:
        logger.warning('LLM planning failed: %s; using regex fallback.', type(exc).__name__)
        return _fallback_regex_planning(state)


async def intent_planning_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Intent and Planning Agent.

    Uses LLM-based structured tool planning as the primary method,
    with regex-based deterministic planning as a safe fallback.

    Never allows LLM-generated tool names or arguments to bypass the
    dispatcher. All plans are validated against the tool registry.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))

    plan, used_llm = await _llm_structured_planning(state)

    agent_trace.append({
        'agent': 'intent_planning',
        'step': 'intent_detected',
        'result': plan.intent,
        'tools': plan.selected_tools,
        'read_only': not plan.requires_confirmation,
        'planner': 'llm' if used_llm else 'regex_fallback',
        'confidence': plan.plan_confidence,
    })

    # Extract FDR reference from plan arguments or state
    fdr_ref = state.get('fdr_ref')
    if not fdr_ref:
        for t_args in plan.arguments.values():
            if isinstance(t_args, dict) and t_args.get('fdr_ref'):
                fdr_ref = t_args['fdr_ref']
                break

    return {
        **state,
        'intent': {
            'name': plan.intent,
            'tools': plan.selected_tools,
            'read_only': not plan.requires_confirmation,
            'planner': 'llm' if used_llm else 'regex_fallback',
        },
        'resolved_references': {'fdr_ref': fdr_ref} if fdr_ref else {},
        'missing_information': plan.missing_arguments,
        'execution_plan': {
            'intent': plan.intent,
            'tools': plan.selected_tools,
            'read_only': not plan.requires_confirmation,
            'requires_confirmation': plan.requires_confirmation,
            'requires_tools': plan.requires_tools,
            'fdr_ref': fdr_ref,
            'missing_information': plan.missing_arguments,
            'execution_strategy': plan.execution_strategy,
            'dependencies': plan.dependencies,
            'arguments': plan.arguments,
            'reasoning_summary': plan.reasoning_summary,
        },
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'intent_planning',
    }
