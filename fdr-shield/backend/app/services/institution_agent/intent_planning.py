"""Agent 2 — Intent and Planning Agent.

Supports LLM-based structured tool planning (primary) and a dynamic
catalog-metadata fallback planner. No hardcoded question-to-tool mappings
exist: both planners choose from the live registered tool catalog, filtered
by the authenticated actor's permissions.

The LLM receives the user request, authenticated user context,
institution context, available tool catalog, and permissions, and
returns a validated structured execution plan. If the LLM is
unavailable or returns invalid output, the fallback planner scores every
permitted registered tool's own name, description, and argument schema
against the request and selects the best match (or falls back to RAG when
no tool matches).
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Any, Optional

from pydantic import BaseModel, Field, ValidationError

from app.core.config import get_settings
from app.services.institution_agent.state import InstitutionAssistantState
from app.services.institution_agent.argument_builder import (
    build_tool_arguments,
    extract_fdr_ref,
)
from app.services.institution_capability_context import (
    is_capability_question,
    is_feature_usage_question,
    is_policy_or_guidance_description,
)
from app.services.institution_agent.runtime import get_institution_runtime
from app.services.institution_llm_service import (
    institution_llm_providers,
    request_institution_llm,
)
from app.services.institution_tools import get_tool_catalog, get_tool_metadata
from app.services.institution_tools.dispatcher import (
    is_tool_allowed_for_actor,
    list_available_tools,
)

logger = logging.getLogger(__name__)

# Generic action verbs used only by the offline catalog fallback planner to
# decide whether the user is asking for an operation vs. information. These
# are not mapped to specific tools; tool selection is derived dynamically
# from each registered tool's name, description, and argument schema.
_ACTION_VERBS = frozenset({
    'add', 'cancel', 'close', 'confirm', 'create', 'delete', 'download',
    'edit', 'execute', 'mark', 'modify', 'open', 'remove', 'replace',
    'request', 'resend', 'resubmit', 'retry', 'run', 'save', 'send', 'set',
    'submit', 'translate', 'update', 'upload', 'withdraw',
})

_INFORMATION_QUESTION_WORDS = frozenset({
    'how', 'what', 'which', 'when', 'where', 'why', 'who', 'process',
    'procedure', 'requirement', 'requirements', 'steps', 'policy', 'guide',
    'explain', 'describe', 'tell',
})

_STOPWORDS = frozenset({
    'a', 'an', 'and', 'are', 'as', 'at', 'be', 'been', 'being', 'by', 'can',
    'could', 'did', 'do', 'does', 'for', 'from', 'had', 'has', 'have', 'he',
    'her', 'him', 'his', 'i', 'if', 'in', 'into', 'is', 'it', 'its', 'me',
    'my', 'of', 'on', 'or', 'our', 'please', 'she', 'should', 'so', 'some',
    'that', 'the', 'their', 'them', 'there', 'these', 'they', 'this', 'those',
    'to', 'us', 'was', 'we', 'were', 'will', 'with', 'would', 'you', 'your',
})

_TOKEN_RE = re.compile(r'[a-z0-9]+')


def _normalize_token(token: str) -> str:
    token = token.casefold()
    # Generic language normalization (not tool-specific): align common verb
    # and noun variants so catalog metadata matching is tolerant.
    if token == 'status':
        token = 'state'
    elif token in {'show', 'list', 'display', 'view', 'find', 'fetch', 'retrieve'}:
        token = 'search'
    if len(token) > 4 and token.endswith('ies'):
        return token[:-3] + 'y'
    if len(token) > 4 and token.endswith('ing'):
        token = token[:-3]
    elif len(token) > 4 and token.endswith('ed'):
        token = token[:-2]
    elif len(token) > 3 and token.endswith('s') and not token.endswith('ss'):
        token = token[:-1]
    if len(token) > 5 and token.endswith('al') and token[:-2].endswith(('v', 'n', 'r')):
        # normalize e.g. renewal -> renew, approval -> approve (best effort)
        token = token[:-2]
    return token


def _tokens_match(left: str, right: str) -> bool:
    if left == right:
        return True
    if len(left) >= 4 and len(right) >= 4:
        return left.startswith(right) or right.startswith(left)
    return False


def _tokenize(text: str) -> list[str]:
    return [
        _normalize_token(tok) for tok in _TOKEN_RE.findall((text or '').casefold())
    ]


def _meaningful_tokens(text: str) -> list[str]:
    return [
        tok for tok in _tokenize(text)
        if tok and tok not in _STOPWORDS and len(tok) > 1
    ]


def _build_catalog_index(catalog: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, float]]:
    index_entries = []
    document_frequency: dict[str, int] = {}
    for tool in catalog:
        meta = get_tool_metadata(tool['name'])
        if meta is None:
            continue
        name_tokens = {_normalize_token(part) for part in tool['name'].split('_')}
        description_tokens = set(_meaningful_tokens(tool.get('description', '')))
        property_tokens = set()
        for field_name in (meta.input_schema.get('properties') or {}):
            property_tokens.update(_meaningful_tokens(field_name.replace('_', ' ')))
        all_tokens = name_tokens | description_tokens | property_tokens
        for token in all_tokens:
            document_frequency[token] = document_frequency.get(token, 0) + 1
        index_entries.append({
            'tool': tool,
            'meta': meta,
            'name_tokens': name_tokens,
            'description_tokens': description_tokens,
            'property_tokens': property_tokens,
        })
    total = max(1, len(index_entries))
    idf = {
        token: (math.log((total + 1) / (df + 1)) + 1.0)
        for token, df in document_frequency.items()
    }
    return index_entries, idf


def _score_catalog_tool(
    message_tokens: list[str],
    entry: dict[str, Any],
    idf: dict[str, float],
    *,
    asks_information: bool,
    asks_action: bool,
) -> float:
    score = 0.0
    matched_tokens: set[str] = set()
    for token in message_tokens:
        token_best = 0.0
        for doc_token in entry['name_tokens']:
            if _tokens_match(token, doc_token):
                weight = 2.5 * idf.get(doc_token, 1.0)
                if weight > token_best:
                    token_best = weight
        for doc_token in entry['description_tokens']:
            if _tokens_match(token, doc_token):
                weight = 1.0 * idf.get(doc_token, 1.0)
                if weight > token_best:
                    token_best = weight
        for doc_token in entry['property_tokens']:
            if _tokens_match(token, doc_token):
                weight = 0.35 * idf.get(doc_token, 1.0)
                if weight > token_best:
                    token_best = weight
        if token_best > 0:
            matched_tokens.add(token)
            score += token_best

    if not matched_tokens:
        return 0.0
    if len(matched_tokens) == 1 and score < 3.5:
        return 0.0

    # Prefer informational/read-only tools for how-to questions and avoid
    # surprising state changes when the user did not ask for an action.
    if entry['meta'].read_only:
        if asks_information:
            score *= 1.15
    else:
        if asks_information and not asks_action:
            score *= 0.6
        elif not asks_action:
            score *= 0.8
    return score


def _fallback_catalog_planning(
    state: InstitutionAssistantState,
) -> tuple[InstitutionExecutionPlan, bool]:
    """Dynamic offline planner derived from registered tool catalog metadata.

    When no LLM provider is configured or the planner call fails, choose the
    registered tools whose own name/description/schema best match the request.
    No per-question or per-tool keyword mapping is hardcoded here.
    """
    user_message = state.get('user_message', '')
    message_tokens = _meaningful_tokens(user_message)
    actor_user, _, _, _ = get_institution_runtime(state)

    catalog = get_tool_catalog()
    if actor_user is not None:
        catalog = [
            tool for tool in catalog
            if (meta := get_tool_metadata(tool['name'])) is not None
            and is_tool_allowed_for_actor(actor_user, meta)
            and (not meta.institution_scope or getattr(actor_user, 'institution_id', None))
        ]

    entries, idf = _build_catalog_index(catalog)
    raw_tokens = set(_tokenize(user_message))
    asks_information = bool(raw_tokens & _INFORMATION_QUESTION_WORDS)
    asks_action = bool(raw_tokens & _ACTION_VERBS)
    capability_question = is_capability_question(user_message)
    feature_question = is_feature_usage_question(user_message)

    scored = [
        (
            _score_catalog_tool(
                message_tokens, entry, idf,
                asks_information=asks_information, asks_action=asks_action,
            ),
            entry,
        )
        for entry in entries
    ]
    scored = [item for item in scored if item[0] > 0]
    # Break exact ties toward the most concise tool name (e.g. get_notifications
    # rather than get_notification_preferences when only "notifications" matched).
    scored.sort(key=lambda item: (-item[0], len(item[1]['tool']['name']), item[1]['tool']['name']))

    selected_tools: list[str] = []
    selected_entry: dict[str, Any] | None = None
    if capability_question:
        # Assistant/capability overview is answered from the live capability
        # catalog attached by the context loader; no data tool is executed.
        selected_tools = []
    elif scored:
        top_score, top_entry = scored[0]
        # If another tool ties exactly, prefer the read-only one.
        tied = [entry for score, entry in scored if abs(score - top_score) < 1e-6]
        if len(tied) > 1:
            read_only_tied = [entry for entry in tied if entry['meta'].read_only]
            if read_only_tied:
                top_entry = sorted(
                    read_only_tied,
                    key=lambda entry: (len(entry['tool']['name']), entry['tool']['name']),
                )[0]
        if top_score >= 3.0:
            if feature_question and not is_policy_or_guidance_description(
                f"{top_entry['tool'].get('description', '')} {top_entry['meta'].description}"
            ):
                # "How to use <feature>" / "tell me about <feature>" questions
                # describe a feature instead of dumping raw records just
                # because a feature-name token matched a data lookup tool.
                selected_tools = []
            else:
                selected_tools = [top_entry['tool']['name']]
                selected_entry = top_entry

    capability_answer = capability_question or (feature_question and not selected_tools)
    if selected_tools:
        intent = selected_tools[0]
    elif capability_answer:
        intent = 'assistant_capabilities'
    else:
        intent = 'general_guidance'
    plan = InstitutionExecutionPlan(
        intent=intent,
        requires_tools=bool(selected_tools),
        selected_tools=selected_tools,
        execution_strategy='single_tool',
        arguments={},
        requires_confirmation=False,
        requires_rag=not bool(selected_tools) and not capability_answer,
        reasoning_summary=(
            f'Catalog metadata planner selected {selected_tools[0]}'
            if selected_tools else (
                'Request asks about portal/assistant features; using the live '
                'permission-filtered capability catalog.'
                if capability_answer else
                'Catalog metadata planner found no matching tool; using document retrieval.'
            )
        ),
        plan_confidence=(
            0.55 if selected_tools else (0.6 if capability_answer else 0.3)
        ),
    )
    return _validate_plan_against_registry(plan, state), False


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
    actor_user, _, _, _ = get_institution_runtime(state)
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
        if actor_user is not None:
            if not is_tool_allowed_for_actor(actor_user, meta):
                logger.warning(
                    'Planner selected tool not permitted for actor role: %s', tool_name,
                )
                continue
            if meta.institution_scope and not getattr(actor_user, 'institution_id', None):
                logger.warning(
                    'Planner selected institution-scoped tool without institution: %s',
                    tool_name,
                )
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

    # Questions about the assistant's capabilities or how to use a named
    # portal feature are grounded by the live capability catalog attached to
    # the reply stage. Do not execute an unrelated data-listing tool merely
    # because a feature-name token appears in its name.
    if is_capability_question(user_message):
        if plan.selected_tools:
            plan.selected_tools = []
            plan.arguments = {}
            plan.missing_arguments = []
            plan.requires_confirmation = False
        plan.requires_tools = False
        plan.intent = 'assistant_capabilities'
        plan.requires_rag = False
    elif is_feature_usage_question(user_message) and plan.selected_tools:
        kept_tools = []
        for tool_name in plan.selected_tools:
            meta = get_tool_metadata(tool_name)
            tool = catalog.get(tool_name) or {}
            description = f"{tool.get('description', '')} {meta.description if meta else ''}"
            if meta is not None and is_policy_or_guidance_description(description):
                kept_tools.append(tool_name)
        if not kept_tools:
            plan.selected_tools = []
            plan.arguments = {}
            plan.missing_arguments = []
            plan.requires_confirmation = False
            plan.requires_tools = False
            plan.intent = 'assistant_capabilities'
            plan.requires_rag = False
        else:
            plan.selected_tools = kept_tools
            plan.arguments = {
                name: args for name, args in plan.arguments.items()
                if name in kept_tools
            }
            plan.missing_arguments = [
                item for item in plan.missing_arguments
                if item.split(':', 1)[0] in kept_tools
            ]

    # General guidance with no matching tool may rely on document retrieval.
    # Tool-backed requests use structured SQL/tool handlers unless the planner
    # explicitly requested RAG as well.
    if (
        not plan.requires_tools
        and plan.intent == 'general_guidance'
        and not is_capability_question(user_message)
        and not is_feature_usage_question(user_message)
    ):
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


async def _llm_structured_planning(
    state: InstitutionAssistantState,
) -> tuple[InstitutionExecutionPlan, bool]:
    """LLM-based structured tool planning using the configured Groq provider."""
    settings = get_settings()
    providers = institution_llm_providers(settings)
    if not providers:
        logger.info('No LLM providers configured; using catalog fallback planner.')
        return _fallback_catalog_planning(state)

    user_message = state.get('user_message', '')
    conversation_history = state.get('conversation_history', [])
    fdr_ref = state.get('fdr_ref') or _extract_fdr_ref(user_message)
    actor_user, _, _, _ = get_institution_runtime(state)

    # Build a compact tool catalog summary (description + required arguments +
    # property types) from tools actually available to this actor so the model
    # chooses real permitted tool/argument names without being shown tools it
    # cannot execute.
    if actor_user is not None:
        catalog = await list_available_tools(actor_user)
    else:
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
        '3. If the user asks how to perform a domain process (for example renewals, releases, submissions) and a '
        'catalog tool provides that policy/requirements/procedure information, select that tool with '
        'requires_tools=true. Do not answer with an empty plan when such a catalog tool matches the request.\n'
        '4. If the user asks what the assistant can do, how to use a named portal/assistant feature, what a '
        'feature does, or for a feature overview, set requires_tools=false, requires_rag=false, and '
        'intent="assistant_capabilities". The reply stage receives a live permission-filtered capability '
        'catalog. Never execute a data-listing tool merely because a feature-name token matches its name.\n'
        '5. Only set requires_tools=false when the message is a greeting/chit-chat or no catalog tool fits. '
        'For informational policy questions that are not covered by a catalog tool, set requires_rag=true.\n'
        '6. For FDR status, deadlines, timelines, actions, and other case operations, use tools '
        'with requires_rag=false.\n'
        '7. State-changing tools (requires_confirmation=true) require user confirmation; still select them and '
        'provide their arguments.\n'
        '8. Never include institution_id, user_id, permissions, or hidden internal fields in arguments; '
        'those are enforced server-side.\n'
        '9. Do not invent tool names. If a required argument is genuinely absent, omit it rather than inventing '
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
            return _fallback_catalog_planning(state)

        plan_data = _parse_json_object(content)
        if plan_data is None:
            logger.warning('LLM planning returned unparseable JSON; using catalog fallback.')
            return _fallback_catalog_planning(state)

        llm_requested_tools = bool(plan_data.get('requires_tools'))
        normalized = _normalize_llm_plan_data(plan_data, state, catalog_names)
        normalized['requires_tools'] = bool(normalized.get('requires_tools')) or llm_requested_tools

        if normalized['requires_tools'] and not normalized.get('selected_tools'):
            logger.warning('LLM requested tools but named none; using catalog fallback planner.')
            return _fallback_catalog_planning(state)

        plan = InstitutionExecutionPlan(**normalized)
        plan = _validate_plan_against_registry(plan, state)

        # If the model omitted a tool entirely, check whether the dynamic
        # catalog fallback finds a concrete registered match.
        if not plan.selected_tools and not plan.requires_rag:
            fallback_plan, _ = _fallback_catalog_planning(state)
            if fallback_plan.selected_tools:
                logger.info('LLM returned no tool; catalog fallback selected %s.', fallback_plan.selected_tools)
                return fallback_plan, False

        return plan, True

    except ValidationError as exc:
        logger.warning('LLM planning validation error: %s; using catalog fallback.', exc)
        return _fallback_catalog_planning(state)
    except Exception as exc:
        logger.warning('LLM planning failed: %s; using catalog fallback.', type(exc).__name__)
        return _fallback_catalog_planning(state)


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
        'planner': 'llm' if used_llm else 'catalog_fallback',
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
            'planner': 'llm' if used_llm else 'catalog_fallback',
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
