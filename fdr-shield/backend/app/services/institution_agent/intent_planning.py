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
from app.services.institution_agent.argument_builder import (
    build_tool_arguments,
    extract_fdr_ref,
)
from app.services.institution_agent.runtime import get_institution_runtime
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
            r'(?i)(status|state|condition)\s+(of\s+)?(my\s+)?(fdr|deposit)',
            r'(?i)what\s+is\s+(the\s+)?(status|state)\s+of\s+(my\s+)?(fdr|deposit)',
            r'(?i)fdr[-_ ]?[A-Za-z0-9-]+\s+(status|state)',
            r'(?i)check\s+(the\s+)?(status|state)\s+of',
        ],
        'tools': ['get_case_state'],
        'read_only': True,
    },
    {
        'intent': 'search_institution_fdrs',
        'patterns': [
            r'(?i)(show|list|find|search)\s+(me\s+)?(all\s+)?(my\s+|the\s+)?(fdrs|deposits)',
            r'(?i)(all\s+)?my\s+(institution\s+)?fdrs\b',
            r'(?i)(list|show)\s+(all\s+)?(institution\s+)?fdrs\b',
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
            r'(?i)renewal\s+(requirements?|policy|process|procedure|steps?)',
            r'(?i)(how\s+(do|can|should|to)|what\s+is\s+the\s+(process|procedure|steps?)\s+to)\s+(i\s+|we\s+)?renew\b',
            r'(?i)how\s+.*\brenew\b.*\bfdr\b',
            r'(?i)renew\s+(my\s+|an?\s+)?fdr\b.*\b(how|process|procedure|requirements?|steps?)\b',
        ],
        'tools': ['get_renewal_requirements'],
        'read_only': True,
    },
    {
        'intent': 'get_release_requirements',
        'patterns': [
            r'(?i)release\s+(requirements?|policy|process|procedure|steps?)',
            r'(?i)(how\s+(do|can|should|to)|what\s+is\s+the\s+(process|procedure|steps?)\s+to)\s+(i\s+|we\s+)?release\b',
            r'(?i)how\s+.*\brelease\b.*\b(fdr|deposit)\b',
            r'(?i)(release|refund)\s+(my\s+|an?\s+)?fdr\b.*\b(how|process|procedure|requirements?|steps?)\b',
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
            r'(?i)^\s*(please\s+)?(request|submit|create|file|start)\s+(a\s+)?renewal\b',
            r'(?i)^\s*(please\s+)?renew\s+my\s+fdr\b',
        ],
        'tools': ['request_renewal'],
        'read_only': False,
    },
    {
        'intent': 'create_release_request',
        'patterns': [
            r'(?i)^\s*(please\s+)?(create|submit|file|start)\s+(a\s+)?release\b',
            r'(?i)^\s*(please\s+)?request\s+(a\s+)?release\b',
            r'(?i)^\s*release\s+request\b',
        ],
        'tools': ['create_release_request'],
        'read_only': False,
    },
    {
        'intent': 'cancel_release_request',
        'patterns': [
            r'(?i)(cancel|withdraw)\s+(my\s+)?(pending\s+)?release\s+request',
        ],
        'tools': ['cancel_release_request'],
        'read_only': False,
    },
    {
        'intent': 'resubmit_case',
        'patterns': [
            r'(?i)re-?submit\s+(my\s+)?(case|fdr)\b',
        ],
        'tools': ['resubmit_case'],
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
    return extract_fdr_ref(text)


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
    requires_rag: bool = Field(default=False, description='Whether semantic document search is needed')
    clarification_question: Optional[str] = Field(default=None, description='Question to ask user if info is missing')
    reasoning_summary: str = Field(default='', description='Human-readable planning rationale')
    plan_confidence: float = Field(default=0.5, description='Confidence score 0.0-1.0')


def _validate_plan_against_registry(
    plan: InstitutionExecutionPlan,
    state: InstitutionAssistantState | None = None,
) -> InstitutionExecutionPlan:
    """Validate selected tools against the registry and build schema-safe arguments.

    Required arguments are resolved from planner-provided values, resolved
    references, and authenticated runtime context (FDR reference, conversation,
    institution, etc.). Empty/fake values are never substituted for missing
    required fields.
    """
    state = state or {}
    catalog = {t['name']: t for t in get_tool_catalog()}
    valid_tools: list[str] = []
    valid_args: dict[str, dict[str, Any]] = {}
    missing: list[str] = []

    user_message = state.get('user_message', '')
    effective_fdr_ref = state.get('fdr_ref') or _extract_fdr_ref(user_message)

    for tool_name in plan.selected_tools:
        meta = get_tool_metadata(tool_name)
        if meta is None or tool_name not in catalog:
            logger.warning('Planner selected unregistered or unavailable tool: %s', tool_name)
            continue
        if not meta.enabled or not getattr(meta, 'available_to_institution_users', True):
            logger.warning('Planner selected disabled/unavailable tool: %s', tool_name)
            continue
        valid_tools.append(tool_name)

        explicit = plan.arguments.get(tool_name, {})
        if not isinstance(explicit, dict):
            explicit = {}
        built = build_tool_arguments(
            {
                'name': tool_name,
                'input_schema': meta.input_schema,
            },
            state,
            fdr_ref=effective_fdr_ref,
            trace_id=state.get('trace_id'),
            explicit_arguments=explicit,
        )
        valid_args[tool_name] = built['arguments']
        for field_name in built['missing_required']:
            missing.append(f'{tool_name}:{field_name}')

    # Deduplicate while preserving order
    plan.selected_tools = list(dict.fromkeys(valid_tools))
    plan.arguments = valid_args
    plan.missing_arguments = list(dict.fromkeys(missing))
    plan.requires_confirmation = any(
        get_tool_metadata(t).confirmation_required and not get_tool_metadata(t).read_only
        for t in plan.selected_tools if get_tool_metadata(t)
    )
    plan.requires_tools = len(plan.selected_tools) > 0

    # General guidance with no matching tool may rely on document retrieval.
    # Tool-backed requests use structured SQL/tool handlers unless the planner
    # explicitly requested RAG as well.
    if not plan.requires_tools and plan.intent == 'general_guidance':
        plan.requires_rag = True
    return plan


def _as_arguments_dict(value: Any) -> dict[str, Any]:
    """Best-effort conversion of an LLM-provided arguments value to a dict."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _parse_json_object(content: str) -> dict[str, Any] | None:
    """Extract a JSON object from an LLM response (plain, fenced, or prose-wrapped)."""
    if not content or not isinstance(content, str):
        return None
    text = content.strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except (json.JSONDecodeError, ValueError):
        pass

    for match in re.finditer(r'```(?:json)?\s*(.*?)```', text, re.DOTALL | re.I):
        candidate = match.group(1).strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            continue

    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != '{':
            continue
        try:
            parsed, _ = decoder.raw_decode(text[index:])
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _normalize_llm_plan_data(
    data: dict[str, Any],
    state: InstitutionAssistantState,
    catalog_names: set[str],
) -> dict[str, Any]:
    """Normalize common LLM plan shapes into InstitutionExecutionPlan fields.

    Models frequently emit ``tool_calls``/``tools`` with objects instead of the
    requested ``selected_tools`` string array, and sometimes guess obvious
    argument aliases. Normalize these variants before Pydantic validation
    instead of silently dropping the planned tool calls.
    """
    selected_names: list[str] = []
    arguments_by_tool: dict[str, dict[str, Any]] = {}

    def add_tool(name: Any, args: Any = None) -> None:
        if not isinstance(name, str):
            return
        name = name.strip()
        if not name:
            return
        if name not in selected_names:
            selected_names.append(name)
        parsed_args = _as_arguments_dict(args)
        if parsed_args:
            target = arguments_by_tool.setdefault(name, {})
            target.update(parsed_args)

    def ingest_tool_item(item: Any) -> None:
        if isinstance(item, str):
            # A string may itself be a JSON object emitted in a list
            parsed = _parse_json_object(item)
            if parsed is not None and (
                'name' in parsed or 'tool_name' in parsed or 'tool' in parsed
            ):
                ingest_tool_item(parsed)
            else:
                add_tool(item)
            return
        if isinstance(item, dict):
            name = item.get('name') or item.get('tool_name') or item.get('tool')
            args = item.get('arguments')
            if args is None:
                args = item.get('args')
            if args is None:
                args = item.get('parameters')
            if args is None:
                args = item.get('input')
            fn = item.get('function')
            if isinstance(fn, dict):
                name = name or fn.get('name')
                args = args if args is not None else fn.get('arguments')
            elif isinstance(fn, str) and not name:
                name = fn
            if args is None:
                # Some models flatten argument values onto the tool object.
                reserved = {
                    'name', 'tool_name', 'tool', 'function', 'arguments',
                    'args', 'parameters', 'input', 'description', 'type', 'id',
                }
                flattened = {
                    key: value for key, value in item.items()
                    if key not in reserved and value is not None
                }
                if flattened:
                    args = flattened
            add_tool(name, args)

    def ingest_collection(value: Any) -> None:
        if isinstance(value, str):
            ingest_tool_item(value)
        elif isinstance(value, dict):
            # Mapping of tool name -> arguments, or a single tool descriptor
            if any(k in value for k in ('name', 'tool_name', 'tool', 'function')):
                ingest_tool_item(value)
            else:
                for tool_name, tool_args in value.items():
                    if isinstance(tool_args, dict):
                        add_tool(tool_name, tool_args)
                    elif tool_args is None:
                        add_tool(tool_name, {})
        elif isinstance(value, list):
            for item in value:
                ingest_tool_item(item)

    for key in ('selected_tools', 'selected_tool', 'tools', 'tool_calls',
                'tool_plan', 'tool_names', 'tool_name', 'tool'):
        if key in data and data.get(key) is not None:
            ingest_collection(data.get(key))

    # Top-level arguments can be {tool_name: {...}} or (for a single selected
    # tool) the direct arguments object.
    top_args = data.get('arguments')
    if top_args is None:
        top_args = data.get('args')
    if isinstance(top_args, dict):
        matched_tool_names = [k for k in top_args if k in selected_names]
        if matched_tool_names:
            for tool_name in matched_tool_names:
                add_tool(tool_name, top_args.get(tool_name))
        elif top_args and set(top_args.keys()).issubset(catalog_names) and all(
            isinstance(v, (dict, str)) for v in top_args.values()
        ):
            for tool_name, tool_args in top_args.items():
                add_tool(tool_name, tool_args)
        elif len(selected_names) == 1:
            add_tool(selected_names[0], top_args)

    # Some planners put the tool name in intent only.
    raw_intent = data.get('intent') if isinstance(data.get('intent'), str) else ''
    if not selected_names and data.get('requires_tools') is True and raw_intent in catalog_names:
        add_tool(raw_intent, top_args if isinstance(top_args, dict) else {})

    requires_tools = bool(data.get('requires_tools')) or bool(selected_names)
    intent = raw_intent.strip()
    if selected_names and (not intent or intent in {'general_guidance', 'general', 'query', 'action'}):
        intent = selected_names[0]
    if not intent:
        intent = 'general_guidance'

    strategy = data.get('execution_strategy')
    if not isinstance(strategy, str) or not strategy:
        strategy = 'single_tool' if len(selected_names) <= 1 else 'multi_tool'
    elif selected_names and len(selected_names) > 1 and strategy == 'single_tool':
        strategy = 'multi_tool'

    reasoning = data.get('reasoning_summary')
    if not isinstance(reasoning, str):
        reasoning = ''

    try:
        confidence = float(data.get('plan_confidence', 0.6))
    except (TypeError, ValueError):
        confidence = 0.6

    normalized: dict[str, Any] = {
        'intent': intent,
        'requires_tools': requires_tools,
        'selected_tools': selected_names,
        'execution_strategy': strategy,
        'arguments': arguments_by_tool,
        'requires_rag': bool(data.get('requires_rag', False)),
        'requires_confirmation': bool(data.get('requires_confirmation', False)),
        'reasoning_summary': reasoning,
        'plan_confidence': max(0.0, min(1.0, confidence)),
    }
    if isinstance(data.get('execution_steps'), list):
        normalized['execution_steps'] = data['execution_steps']
    if isinstance(data.get('dependencies'), dict):
        normalized['dependencies'] = data['dependencies']
    if isinstance(data.get('clarification_question'), str):
        normalized['clarification_question'] = data['clarification_question']
    if isinstance(data.get('missing_arguments'), list):
        normalized['missing_arguments'] = [
            str(item) for item in data['missing_arguments'] if isinstance(item, (str, int, float))
        ]
    return normalized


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
                          'submit_correction', 'request_renewal', 'create_release_request',
                          'resubmit_case'}:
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
        requires_rag=not bool(matched_tools) and matched_intent == 'general_guidance',
        reasoning_summary=f'Regex fallback: detected intent "{matched_intent or "general_guidance"}"',
        plan_confidence=0.7,
    )
    return _validate_plan_against_registry(plan, state), False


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
    actor_user, _, _, _ = get_institution_runtime(state)

    # Build a compact tool catalog summary (description + required arguments +
    # property types) so the model chooses real tool/argument names without
    # exceeding provider request limits.
    catalog = get_tool_catalog()
    catalog_names = {t['name'] for t in catalog}
    tool_summaries = []
    for t in catalog:
        meta = get_tool_metadata(t['name'])
        input_schema = (meta.input_schema if meta else t.get('input_schema')) or {}
        props = input_schema.get('properties') or {}
        required = input_schema.get('required') or []
        arg_types = {
            name: (spec.get('type', 'any') if isinstance(spec, dict) else 'any')
            for name, spec in props.items()
        }
        desc = (t.get('description') or '').strip()
        if len(desc) > 130:
            desc = desc[:127] + '...'
        tool_summaries.append({
            'name': t['name'],
            'description': desc,
            'required_arguments': required,
            'argument_types': arg_types,
            'read_only': bool(t.get('read_only', True)),
            'requires_confirmation': bool(
                t.get('confirmation_required', False) and not t.get('read_only', True)
            ),
            'category': t.get('category', 'a'),
        })

    # User context
    user_role = getattr(actor_user, 'role', 'institution') if actor_user else 'institution'
    user_institution = getattr(actor_user, 'institution_id', state.get('institution_id')) if actor_user else state.get('institution_id')

    system_prompt = (
        'You are an institutional operations planner for the AICTE FDR Management Portal. '
        'Analyze the user request and return a structured execution plan.\n\n'
        'AVAILABLE TOOLS (from the institutional registry; these are the ONLY valid tool names):\n'
        f'{json.dumps(tool_summaries, separators=(",", ":"))}\n\n'
        'USER CONTEXT:\n'
        f'- Role: {user_role}\n'
        f'- Institution ID: {user_institution}\n'
        f'- FDR reference extracted from message: {fdr_ref or "none"}\n\n'
        'RETURN ONLY a JSON object with EXACTLY this shape (no markdown, no extra keys):\n'
        '{\n'
        '  "intent": "short_snake_case_intent",\n'
        '  "requires_tools": true,\n'
        '  "selected_tools": ["exact_tool_name_from_catalog"],\n'
        '  "arguments": {"exact_tool_name_from_catalog": {"exact_argument_name": "value"}},\n'
        '  "requires_rag": false,\n'
        '  "reasoning_summary": "one short sentence"\n'
        '}\n\n'
        'RULES:\n'
        '1. selected_tools MUST be a JSON array of tool-name strings from AVAILABLE TOOLS. '
        'Never emit objects in selected_tools and never use keys named "tools" or "tool_calls".\n'
        '2. arguments MUST map each selected tool name to an object whose keys are exact argument names '
        'from that tool\'s argument_types. Never guess aliases like fdr_reference when the tool lists fdr_ref.\n'
        '3. If the user asks how to do something (for example releases, renewals, submissions) and a catalog '
        'tool provides that policy/requirements information, select that tool with requires_tools=true. '
        'Do not answer with an empty plan when a catalog tool matches the request.\n'
        '4. Only set requires_tools=false when the message is a greeting/chit-chat or no catalog tool fits. '
        'For informational policy questions that are not covered by a catalog tool, set requires_rag=true.\n'
        '5. For FDR status, deadlines, notifications, timelines, actions, and other case operations, use tools '
        'with requires_rag=false.\n'
        '6. State-changing tools (requires_confirmation=true) require user confirmation; still select them and '
        'provide their arguments.\n'
        '7. Never include institution_id, user_id, permissions, or hidden internal fields in arguments; '
        'those are enforced server-side.\n'
        '8. Do not invent tool names. If a required argument is genuinely absent, omit it rather than inventing '
        'a fake value.\n'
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
        'Return the execution-plan JSON object now.'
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

        plan_data = _parse_json_object(content)
        if plan_data is None:
            logger.warning('LLM planning returned unparseable JSON; using regex fallback.')
            return _fallback_regex_planning(state)

        llm_requested_tools = bool(plan_data.get('requires_tools'))
        normalized = _normalize_llm_plan_data(plan_data, state, catalog_names)
        normalized['requires_tools'] = bool(normalized.get('requires_tools')) or llm_requested_tools

        if normalized['requires_tools'] and not normalized.get('selected_tools'):
            logger.warning('LLM requested tools but named none; using regex fallback planner.')
            return _fallback_regex_planning(state)

        plan = InstitutionExecutionPlan(**normalized)
        plan = _validate_plan_against_registry(plan, state)

        # Safety net: if the model omitted a tool for a request our deterministic
        # fallback recognises, prefer the concrete registered tool.
        if not plan.selected_tools:
            fallback_plan, _ = _fallback_regex_planning(state)
            if fallback_plan.selected_tools:
                logger.info('LLM returned no tool; regex safety net selected %s.', fallback_plan.selected_tools)
                return fallback_plan, False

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

    # Extract FDR reference from plan arguments, state, or the user message
    fdr_ref = state.get('fdr_ref') or _extract_fdr_ref(state.get('user_message', ''))
    if not fdr_ref:
        for t_args in plan.arguments.values():
            if isinstance(t_args, dict) and t_args.get('fdr_ref'):
                fdr_ref = t_args['fdr_ref']
                break

    missing = list(plan.missing_arguments or [])
    execution_status = state.get('execution_status', 'pending')
    execution_status_detail = state.get('execution_status_detail')
    if missing:
        execution_status = 'missing_arguments'
        execution_status_detail = (
            'Required information is missing: ' + ', '.join(missing)
        )

    return {
        **state,
        'intent': {
            'name': plan.intent,
            'tools': plan.selected_tools,
            'read_only': not plan.requires_confirmation,
            'planner': 'llm' if used_llm else 'regex_fallback',
        },
        'resolved_references': {'fdr_ref': fdr_ref} if fdr_ref else {},
        'missing_information': missing,
        'execution_plan': {
            'intent': plan.intent,
            'tools': plan.selected_tools,
            'read_only': not plan.requires_confirmation,
            'requires_confirmation': plan.requires_confirmation,
            'requires_tools': plan.requires_tools,
            'requires_rag': plan.requires_rag,
            'fdr_ref': fdr_ref,
            'missing_information': missing,
            'execution_strategy': plan.execution_strategy,
            'dependencies': plan.dependencies,
            'arguments': plan.arguments,
            'reasoning_summary': plan.reasoning_summary,
        },
        'execution_status': execution_status,
        'execution_status_detail': execution_status_detail,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'intent_planning',
    }
