"""Scope classification and context-aware fallback guidance.

This module helps the Institutional AI Assistant respond sensibly when a
request is a greeting, unrelated to the portal, ambiguous, unsupported,
unauthorized, or missing required information. It never expands the tool
scope: every capability mentioned in a fallback response comes from the live,
permission-filtered capability catalog passed in by the caller.
"""

from __future__ import annotations

import re
from typing import Any

from app.services.institution_capability_context import (
    format_capability_overview,
    is_capability_question,
    is_feature_usage_question,
    select_relevant_capabilities,
)
from app.services.institution_tools import get_tool_catalog, get_tool_metadata
from app.services.institution_tools.dispatcher import is_tool_allowed_for_actor

CATEGORY_GREETING = 'greeting'
CATEGORY_OUT_OF_SCOPE = 'out_of_scope'
CATEGORY_UNSUPPORTED_EXTERNAL_ACTION = 'unsupported_external_action'
CATEGORY_RELATED_UNSUPPORTED_OPERATION = 'related_unsupported_operation'
CATEGORY_UNAUTHORIZED = 'unauthorized'
CATEGORY_AMBIGUOUS = 'ambiguous'
CATEGORY_CAPABILITY = 'capability_question'
CATEGORY_IN_DOMAIN = 'in_domain'

# Requests in these categories are answered conversationally without running
# document retrieval or portal tools.
DIRECT_RESPONSE_CATEGORIES = frozenset({
    CATEGORY_GREETING,
    CATEGORY_OUT_OF_SCOPE,
    CATEGORY_UNSUPPORTED_EXTERNAL_ACTION,
    CATEGORY_RELATED_UNSUPPORTED_OPERATION,
    CATEGORY_UNAUTHORIZED,
    CATEGORY_AMBIGUOUS,
})

_GREETING_CORE = (
    r'(?:hi|hello|hey|hiya|greetings|good\s+(?:morning|afternoon|evening|day)|'
    r'how\s+are\s+you(?:\s+doing)?|how\'?s\s+it\s+going|what\'?s\s+up|'
    r'thanks?|thank\s+you(?:\s+so\s+much)?|many\s+thanks|cheers|'
    r'ok(?:ay)?|got\s+it|great|nice|bye|goodbye|see\s+you(?:\s+later)?|take\s+care)'
)
_GREETING_RE = re.compile(
    rf'^{_GREETING_CORE}(?:[\s,!.]*(?:there|assistant))?'
    rf'(?:[\s,!.]*{_GREETING_CORE})?[\s!,.?]*$',
    re.I,
)

_AMBIGUOUS_RE = re.compile(
    r'^(?:please\s+|kindly\s+)?'
    r'(?:can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|'
    r'i\s+want\s+(?:you\s+)?to\s+)?'
    r'(?:check|review|inspect|look\s+at|look\s+into|examine|verify|validate|see|open)\s+'
    r'(?:my|the|this|that|these|those)?\s*'
    r'(?:document|documents|doc|docs|record|records|case|cases|file|files|'
    r'application|details|status|something|it|this|that)'
    r'(?:\s+(?:for\s+me|please))?[\s!?.]*$',
    re.I,
)

_RELATED_UNSUPPORTED_PATTERNS = (
    re.compile(
        r'(?i)\b(?:modify|edit|change|update|alter|delete|remove|overwrite|amend|correct|write|patch)\b'
        r'.{0,60}\b(?:official\s+)?(?:bank|government|govt|regulatory|external|financial)\b'
        r'.{0,30}\b(?:record|records|account|accounts|database|entry|entries|ledger|details)\b',
    ),
    re.compile(
        r'(?i)\b(?:modify|edit|change|update|alter|delete|remove|overwrite|amend)\b'
        r'.{0,40}\b(?:official|government|govt)\s+records?\b',
    ),
    re.compile(
        r'(?i)\b(?:update|change|modify|edit|alter)\b'
        r'.{0,30}\b(?:my|the|an?)?\s*bank\s+(?:details|information|account\s+details|record)\b',
    ),
    re.compile(
        r'(?i)\b(?:modify|edit|change|alter|delete|overwrite)\b'
        r'.{0,30}\b(?:official\s+)?(?:aicte|fdr)\s+(?:record|records|database|ledger)\b',
    ),
)

_EXTERNAL_ACTION_PATTERNS = (
    re.compile(
        r'(?i)\b(?:book|reserve|buy|purchase|order)\b.{0,40}\b(?:flight|airline|air\s*ticket|'
        r'ticket|train|bus|hotel|room|cab|taxi|movie|concert|appointment|table|food|'
        r'grocer(?:y|ies)|medicine)\b',
    ),
    re.compile(
        r'(?i)\b(?:send|compose|write)\b.{0,25}\b(?:e-?mail|mail|whatsapp|sms|text\s+message)\b',
    ),
    re.compile(
        r'(?i)\b(?:pay|transfer|wire)\b.{0,25}\b(?:bill|money|funds|upi|rent)\b',
    ),
    re.compile(
        r'(?i)\b(?:search|browse|look\s+up)\b.{0,20}\b(?:internet|web|google|online)\b',
    ),
    re.compile(
        r'(?i)\b(?:post|tweet|upload|share)\b.{0,30}\b(?:instagram|facebook|twitter|'
        r'linkedin|youtube|social\s+media)\b',
    ),
    re.compile(r'(?i)\b(?:call|phone|ring)\b\s+(?:me|him|her|them|my)\b'),
    re.compile(
        r'(?i)\b(?:set|create)\b.{0,20}\b(?:alarm|calendar\s+event)\b',
    ),
)

_CROSS_INSTITUTION_PATTERNS = (
    re.compile(
        r'(?i)\b(?:show|list|get|view|access|check|see|search|find|retrieve|download|'
        r'explain|open|read|display)\b.{0,50}\b(?:another|other|different|someone\s+else\'?s)\s+'
        r'institution(?:\'s)?\b',
    ),
    re.compile(
        r'(?i)\b(?:another|other|different|someone\s+else\'?s)\s+institution(?:\'s)?\b'
        r'.{0,30}\b(?:fdr|fdrs|record|records|data|document|documents|account|details)\b',
    ),
)

_ROLE_RESTRICTED_PATTERNS = (
    re.compile(
        r'(?i)\b(?:approve|reject|verify|authenticate|authorize|scrutinize|escalate|accept|'
        r'grant|revoke|assign)\b.{0,40}\b(?:fdr\b|fdrs\b|role\b|roles\b|permission\b|'
        r'permissions\b|access\b|user\s+account\b|official\s+decision\b|admin\b)',
    ),
    re.compile(
        r'(?i)\b(?:change|modify|update|override|bypass)\b.{0,30}'
        r'\b(?:role\b|roles\b|permission\b|permissions\b|access\b|admin\b)',
    ),
    re.compile(r'(?i)\b(?:make\s+me|grant\s+me|give\s+me)\b.{0,25}\b(?:admin|official|access)\b'),
    re.compile(
        r'(?i)\b(?:access|use)\b.{0,25}\b(?:admin|system|internal|restricted)\s+'
        r'(?:panel|tools?|console|permissions?)\b',
    ),
    re.compile(r'(?i)\b(?:approve|reject|verify|scrutinize|accept)\b.{0,20}\b(?:the\s+)?fdr\b'),
)

_OUT_OF_SCOPE_PATTERNS = (
    re.compile(
        r'(?i)\b(?:python|java(?:script)?|c\+\+|sql|html|css|code|coding|program(?:ming)?|'
        r'script|function|algorithm|debug|compile|software\s+develop\w*|api\s+integration|regex|leetcode)\b',
    ),
    re.compile(r'(?i)\b(?:weather|rain(?:ing)?|temperature\s+in|humidity)\b'),
    re.compile(
        r'(?i)\b(?:joke|poem|story|song|lyrics|movie\s+recommendation|netflix|game|'
        r'chess|horoscope|astrology|entertain\s+me)\b',
    ),
    re.compile(
        r'(?i)\b(?:cricket|football|soccer|basketball|match\s+(?:score|result)|'
        r'who\s+won|world\s+cup|ipl|olympics)\b',
    ),
    re.compile(
        r'(?i)\b(?:capital\s+of|president\s+of|prime\s+minister\s+of|population\s+of|'
        r'history\s+of|meaning\s+of\s+life|recipe|cook(?:ing)?|diet|workout|'
        r'travel\s+guide|tourist)\b',
    ),
    re.compile(
        r'(?i)\b(?:write\s+(?:me\s+)?(?:an?\s+)?(?:email|letter|essay|story|poem)|'
        r'summarize\s+(?:this\s+)?(?:article|book)|plan\s+(?:my\s+)?(?:vacation|trip)|'
        r'solve|calculate|\d+\s*[+*/x]\s*\d+|\d+\s+-\s+\d+)\b',
    ),
)

_TOKEN_RE = re.compile(r'[a-z0-9]+')


_INTERNAL_IDENTIFIER_REPLACEMENTS = (
    (re.compile(r'\bexecution_status_detail\b', re.I), 'status'),
    (re.compile(r'\bexecution_status\b', re.I), 'status'),
    (re.compile(r'\btool_results?\b', re.I), 'result'),
    (re.compile(r'\btool_used\b', re.I), 'result'),
    (re.compile(r'\btool_calls?\b', re.I), 'action'),
    (re.compile(r'\btool_name\b', re.I), 'action'),
    (re.compile(r'\bconfirmation_required\b', re.I), 'requires your confirmation'),
    (re.compile(r'\brequires_confirmation\b', re.I), 'requires your confirmation'),
    (re.compile(r'\bconfirmation_token\b', re.I), 'confirmation'),
    (re.compile(r'\bsource_tag\b', re.I), ''),
    (re.compile(r'\bplan_summary\b', re.I), 'plan'),
    (re.compile(r'\bagent_trace\b', re.I), ''),
    (re.compile(r'\brequest_scope\b', re.I), ''),
    (re.compile(r'\brag_context\b', re.I), ''),
    (re.compile(r'\bretrieved_documents\b', re.I), 'documents'),
    (re.compile(r'\bretrieved_records\b', re.I), 'records'),
    (re.compile(r'\bstep_id\b', re.I), ''),
    (re.compile(r'\btrace_id\b', re.I), ''),
    (re.compile(r'\brun_id\b', re.I), ''),
    (re.compile(r'\bllm-institution-[a-z0-9_-]+\b', re.I), ''),
    (re.compile(r'\bdeterministic-institution-fallback\b', re.I), ''),
    (re.compile(r'\b(?:simple_query|complex_request)\b', re.I), ''),
)

_INTERNAL_LINE_RE = re.compile(
    r'(?im)^\s*(?:tool(?:s)?(?:\s+used|\s+name|\s+results?)?|execution\s+status(?:\s+detail)?|'
    r'source\s+tag|trace\s*id|run\s*id|step\s*id|agent\s+trace|plan\s+summary|'
    r'request\s+scope|confirmation\s+token|requires?\s+confirmation|internal\s+[\w-]+)\s*[:=].*$'
)

_TECHNICAL_LEAK_RE = re.compile(
    r'(?i)\b(?:traceback|sqlalchemy|psycopg|sqlite|postgres(?:ql)?|redis|httpx|openai|groq|gemini|'
    r'openrouter|validationerror|importerror|syntaxerror|keyerror|typeerror|valueerror|'
    r'internal server error|connection refused|stack trace|database query|api endpoint|'
    r'rag_retrieval|vector store|vector search|embedding model|'
    r'simple_query|complex_request|memory_conversation|intent_planning|tool_execution|'
    r'retrieval_context|safety_validation|response_generation|supervisor_agent|'
    r'autonomous_planner_agent|verifier_agent|replanner_agent)\b'
)

_JSON_BLOCK_RE = re.compile(r'```(?:json)?\s*[\{\[].*?[\}\]]\s*```', re.I | re.S)
_INLINE_JSON_RE = re.compile(r'\{\s*"[^"]+"\s*:.*?\}', re.S)


def _known_tool_name_pattern() -> re.Pattern[str] | None:
    names = sorted(
        {
            str(tool.get('name') or '')
            for tool in get_tool_catalog()
            if tool.get('name') and '_' in str(tool.get('name'))
        },
        key=len,
        reverse=True,
    )
    if not names:
        return None
    return re.compile(
        r'(?<![A-Za-z0-9_])(?:' + '|'.join(re.escape(name) for name in names) + r')(?![A-Za-z0-9_])',
        re.I,
    )


def sanitize_user_facing_reply(text: str) -> str:
    """Keep assistant replies user-facing: final results only, no internal mechanics.

    This is a server-side safety net for model output and fallback replies. It
    removes code identifiers, tool names, JSON result payloads, status codes,
    model/provider names, and technical error text. If the reply still looks
    like an internal/technical failure, it is replaced with an honest generic
    message rather than exposing the internals.
    """
    if not text or not isinstance(text, str):
        return text or ''
    cleaned = _JSON_BLOCK_RE.sub('', text)
    cleaned = _INLINE_JSON_RE.sub('', cleaned)
    cleaned = _INTERNAL_LINE_RE.sub('', cleaned)
    for pattern, replacement in _INTERNAL_IDENTIFIER_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    tool_pattern = _known_tool_name_pattern()
    if tool_pattern is not None:
        cleaned = tool_pattern.sub('the portal', cleaned)
    # Do not talk about internal "tools"; present user-level capabilities/results.
    cleaned = re.sub(r'\bthe\s+tool\b', 'the assistant', cleaned, flags=re.I)
    cleaned = re.sub(r'\bmy\s+tools\b', 'my capabilities', cleaned, flags=re.I)
    cleaned = re.sub(r'\bportal\s+tools\b', 'portal features', cleaned, flags=re.I)
    cleaned = re.sub(r'\btools\b', 'capabilities', cleaned, flags=re.I)
    cleaned = re.sub(r'\btool\b', 'capability', cleaned, flags=re.I)
    if _TECHNICAL_LEAK_RE.search(cleaned):
        return (
            "I couldn't complete that request. Please try again; if the problem "
            'continues, contact your portal administrator.'
        )
    cleaned = re.sub(r'[ \t]+\n', '\n', cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()
    if not cleaned:
        return (
            "I couldn't produce a response to that request. Please try again or "
            'rephrase what you would like to check.'
        )
    return cleaned


def _is_informational_question(message: str) -> bool:
    text = (message or '').strip()
    if re.match(r'(?i)^(?:how|what|which|when|where|why)\b', text):
        return True
    if re.search(r'(?i)\bhow\s+(?:do|can|should|to)\b', text):
        return True
    return False


def _match_hidden_tool(message: str, actor_user: Any) -> Any:
    """Find a registered tool that matches the request but is not allowed for the actor."""
    if actor_user is None:
        return None
    # ``is_tool_allowed_for_actor`` returns False for an inactive actor; an
    # object lacking the flag is treated as unusable for this heuristic so we
    # never mark every tool as hidden merely because an attribute is absent.
    if getattr(actor_user, 'is_active', False) is not True:
        return None
    message_tokens = set(_TOKEN_RE.findall((message or '').casefold()))
    if not message_tokens:
        return None
    for tool in get_tool_catalog():
        tool_name = tool.get('name')
        meta = get_tool_metadata(tool_name) if tool_name else None
        if meta is None:
            continue
        if is_tool_allowed_for_actor(actor_user, meta):
            continue
        name_parts = [part for part in str(tool_name).split('_') if part]
        if not name_parts:
            continue
        overlap = sum(1 for part in name_parts if part in message_tokens)
        phrase = ' '.join(name_parts)
        if (len(name_parts) >= 2 and overlap >= max(2, len(name_parts) - 1)) or (
            phrase and phrase in (message or '').casefold()
        ):
            return meta
    return None


def classify_request_scope(
    message: str,
    *,
    actor_user: Any = None,
    fdr_ref: str | None = None,
) -> dict[str, str]:
    """Classify a user message for scope-aware routing and fallback replies.

    Returns ``{'category': ..., 'reason': ...}``. Classification is
    conservative: anything that may be a supported portal request defaults to
    ``in_domain`` and goes through the normal planner.
    """
    text = re.sub(r'\s+', ' ', (message or '').strip())
    if not text:
        return {'category': CATEGORY_IN_DOMAIN, 'reason': ''}

    if is_capability_question(text) or is_feature_usage_question(text):
        return {'category': CATEGORY_CAPABILITY, 'reason': ''}

    if _GREETING_RE.fullmatch(text):
        return {'category': CATEGORY_GREETING, 'reason': 'greeting'}

    role = getattr(actor_user, 'role', None) if actor_user is not None else None
    institution_actor_context = role in (None, 'institution')

    if institution_actor_context:
        if any(pattern.search(text) for pattern in _CROSS_INSTITUTION_PATTERNS):
            return {'category': CATEGORY_UNAUTHORIZED, 'reason': 'cross_institution'}
        hidden_tool = _match_hidden_tool(text, actor_user)
        if hidden_tool is not None:
            return {'category': CATEGORY_UNAUTHORIZED, 'reason': 'restricted_tool'}
        if not _is_informational_question(text) and any(
            pattern.search(text) for pattern in _ROLE_RESTRICTED_PATTERNS
        ):
            return {'category': CATEGORY_UNAUTHORIZED, 'reason': 'role_restricted'}

    if any(pattern.search(text) for pattern in _RELATED_UNSUPPORTED_PATTERNS):
        return {'category': CATEGORY_RELATED_UNSUPPORTED_OPERATION, 'reason': 'unsupported_change'}

    if any(pattern.search(text) for pattern in _EXTERNAL_ACTION_PATTERNS):
        return {'category': CATEGORY_UNSUPPORTED_EXTERNAL_ACTION, 'reason': 'external_action'}

    if (
        _AMBIGUOUS_RE.fullmatch(text)
        and not fdr_ref
        and not re.search(r'\d', text)
    ):
        return {'category': CATEGORY_AMBIGUOUS, 'reason': 'vague_object'}

    if any(pattern.search(text) for pattern in _OUT_OF_SCOPE_PATTERNS):
        return {'category': CATEGORY_OUT_OF_SCOPE, 'reason': 'unrelated_topic'}

    return {'category': CATEGORY_IN_DOMAIN, 'reason': ''}


def _humanize_field_name(field_name: str) -> str:
    words = [part for part in str(field_name or '').replace('-', '_').split('_') if part]
    if not words:
        return 'required detail'
    labels = []
    for word in words:
        low = word.casefold()
        if low == 'id':
            labels.append('ID')
        elif low == 'fdr':
            labels.append('FDR')
        else:
            labels.append(word.capitalize())
    return ' '.join(labels)


def format_missing_information_note(missing_information: list[str] | None) -> str:
    """Build a user-friendly request for missing required fields."""
    labels: list[str] = []
    for item in missing_information or []:
        raw = str(item or '').strip()
        if not raw:
            continue
        field_name = raw.split(':', 1)[1] if ':' in raw else raw
        label = _humanize_field_name(field_name)
        if label and label.casefold() not in {existing.casefold() for existing in labels}:
            labels.append(label)
    if not labels:
        return ''
    return 'Please provide the missing information: ' + ', '.join(labels) + '.'


def append_missing_information_note(reply: str, missing_information: list[str] | None) -> str:
    """Append the missing-information note once without duplicating it."""
    note = format_missing_information_note(missing_information)
    if not note:
        return reply or ''
    if 'please provide the missing information' in (reply or '').casefold():
        return reply or ''
    return (reply or '').rstrip() + '\n\n' + note


def _request_topic(message: str, *, max_length: int = 100) -> str:
    text = re.sub(r'\s+', ' ', (message or '').strip())
    text = re.sub(r'[`*_~\[\]()<>#]', '', text)
    text = re.sub(
        r'(?i)^(?:please|kindly)\s+(?:can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+)?',
        '', text,
    )
    for _ in range(2):
        text = re.sub(
            r'(?i)^(?:can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|'
            r'i\s+want\s+to\s+|i\s+need\s+to\s+|i\s+would\s+like\s+to\s+|i\'d\s+like\s+to\s+|'
            r'help\s+me\s+(?:to\s+)?|to\s+)',
            '', text,
        )
    text = re.sub(r'(?i)\s+(?:for\s+me|please)$', '', text)
    text = text.strip(' \t\r\n.!?,;:')
    if not text:
        return 'that request'
    if len(text) > max_length:
        text = text[:max_length].rsplit(' ', 1)[0].rstrip() + '…'
    return text


def _capability_entries(capability_context: Any) -> list[tuple[str, dict[str, Any]]]:
    if not isinstance(capability_context, dict):
        return []
    entries: list[tuple[str, dict[str, Any]]] = []
    for group in capability_context.get('categories') or []:
        if not isinstance(group, dict) or not group.get('user_facing', True):
            continue
        category = str(group.get('category') or '')
        for tool in group.get('tools') or []:
            if isinstance(tool, dict) and tool.get('name'):
                entries.append((category, tool))
    return entries


def _capability_phrase(tool: dict[str, Any]) -> str:
    description = re.sub(r'\s+', ' ', str(tool.get('description') or '').strip())
    description = description.replace('the caller institution', 'your institution')
    description = description.rstrip('.')
    if not description:
        description = str(tool.get('title') or tool.get('name') or '').replace('_', ' ')
    if description:
        description = description[0].lower() + description[1:]
    if len(description) > 100:
        description = description[:99].rsplit(' ', 1)[0].rstrip() + '…'
    return description


def _capability_examples(
    capability_context: Any,
    question: str = '',
    *,
    limit: int = 3,
    prefer_categories: tuple[str, ...] = ('a', 'b', 'd', 'c'),
) -> list[str]:
    entries = _capability_entries(capability_context)
    if not entries:
        return []
    by_name = {tool['name']: (category, tool) for category, tool in entries}
    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(tool: dict[str, Any]) -> None:
        name = str(tool.get('name') or '')
        if not name or name in seen:
            return
        seen.add(name)
        chosen.append(tool)

    if question:
        for tool in select_relevant_capabilities(capability_context, question, limit=limit + 4):
            entry = by_name.get(str(tool.get('name') or ''))
            if entry is not None:
                add(entry[1])
            if len(chosen) >= limit:
                break

    if len(chosen) < limit:
        category_rank = {category: index for index, category in enumerate(prefer_categories)}
        ordered = sorted(
            entries,
            key=lambda item: (
                category_rank.get(item[0], len(category_rank) + 1),
                len(str(item[1].get('name') or '')),
                str(item[1].get('name') or ''),
            ),
        )
        for _category, tool in ordered:
            add(tool)
            if len(chosen) >= limit:
                break

    phrases: list[str] = []
    for tool in chosen[:limit]:
        phrase = _capability_phrase(tool)
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return phrases


def capability_sentence(
    capability_context: Any,
    question: str = '',
    *,
    limit: int = 3,
    prefer_categories: tuple[str, ...] = ('a', 'b', 'd', 'c'),
) -> str:
    """Render a concise live-catalog capability hint for fallback replies."""
    if isinstance(capability_context, dict) and not capability_context.get('categories'):
        if capability_context.get('tool_count', 0) == 0:
            return 'I do not have any portal capabilities enabled for your account right now.'
        return ''
    examples = _capability_examples(
        capability_context,
        question,
        limit=limit,
        prefer_categories=prefer_categories,
    )
    if not examples:
        return ''
    if len(examples) == 1:
        joined = examples[0]
    else:
        joined = ', '.join(examples[:-1]) + ', or ' + examples[-1]
    return f'For example, I can {joined}.'


def _greeting_reply(question: str, capability_context: Any) -> str:
    low = (question or '').casefold()
    if re.search(r'\b(?:thanks?|thank\s+you|many\s+thanks|cheers)\b', low):
        opener = "You're welcome!"
    elif re.search(r'\b(?:bye|goodbye|see\s+you|take\s+care)\b', low):
        opener = 'Goodbye!'
    elif re.search(r'\bhow\s+are\s+you\b', low):
        opener = "I'm doing well, thanks for asking!"
    else:
        opener = "Hello! I'm the Institutional AI Assistant for your AICTE FDR portal."
    parts = [opener]
    capability_hint = capability_sentence(capability_context, prefer_categories=('a', 'b', 'd', 'c'))
    if capability_hint:
        parts.append(capability_hint)
    parts.append('What would you like to check or do?')
    return ' '.join(parts)


def build_guidance_reply(
    category: str,
    question: str,
    capability_context: Any = None,
    *,
    reason: str = '',
) -> str:
    """Build a deterministic, scope-aware fallback reply from live capabilities."""
    topic = _request_topic(question)

    if category == CATEGORY_GREETING:
        return _greeting_reply(question, capability_context)

    if category == CATEGORY_OUT_OF_SCOPE:
        parts = [
            f'I cannot help with "{topic}" — it falls outside the AICTE FDR portal '
            "and the institutional tasks I'm set up for."
        ]
        hint = capability_sentence(capability_context, question)
        if hint:
            parts.append(hint)
        parts.append(
            "I'm limited to your institution's FDR records and supported portal operations. "
            'Tell me which FDR or portal task you want to work on.'
        )
        return ' '.join(parts)

    if category == CATEGORY_UNSUPPORTED_EXTERNAL_ACTION:
        parts = [
            f'I cannot help with "{topic}" — I can only work inside the AICTE FDR portal '
            'and cannot book services or take actions on external websites, apps, or services.'
        ]
        hint = capability_sentence(capability_context, question)
        if hint:
            parts.append(hint)
        parts.append('Tell me which FDR or portal task you want to check instead.')
        return ' '.join(parts)

    if category == CATEGORY_RELATED_UNSUPPORTED_OPERATION:
        parts = [
            f'I cannot carry out "{topic}" — the portal does not support directly editing '
            'official bank records or external financial systems, and I cannot make changes '
            'outside the supported portal workflows.'
        ]
        hint = capability_sentence(
            capability_context,
            question,
            prefer_categories=('b', 'a', 'd', 'c'),
        )
        if hint:
            parts.append(hint)
        parts.append(
            'If you need an FDR detail corrected or a request raised, share the FDR reference '
            'and what needs to change so I can point you to the supported request option.'
        )
        return ' '.join(parts)

    if category == CATEGORY_UNAUTHORIZED:
        if reason == 'cross_institution':
            parts = [
                "I cannot access or act on another institution's FDRs, documents, or records. "
                "Access is restricted to your own institution's data."
            ]
        elif reason == 'restricted_tool':
            parts = [
                f'I cannot carry out "{topic}" because it requires an elevated portal permission '
                "that your account doesn't have. I can only perform actions permitted for your "
                'role in this institution.'
            ]
        else:
            parts = [
                f'I cannot carry out "{topic}" because that operation is not permitted for your '
                "account. It requires a role or permission that your institution user doesn't "
                'have; official decisions and role changes are restricted to authorized AICTE '
                'officials or administrators.'
            ]
        hint = capability_sentence(capability_context, question, prefer_categories=('a', 'b', 'd', 'c'))
        if hint:
            parts.append(hint)
        parts.append('That action was not performed. Tell me which permitted task you want to do.')
        return ' '.join(parts)

    if category == CATEGORY_AMBIGUOUS:
        parts = [
            f'I can help with "{topic}", but I need a little more detail before I check anything.'
        ]
        hint = capability_sentence(
            capability_context,
            question,
            prefer_categories=('a', 'b', 'd', 'c'),
        )
        if hint:
            parts.append(hint)
            parts.append(
                'Please share the FDR reference and which of the supported checks listed above '
                'you want me to run.'
            )
        else:
            parts.append(
                'Please share the FDR reference and the specific information you want me to check.'
            )
        return ' '.join(parts)

    # Defensive default: no invented capability or record claims.
    return (
        "I couldn't determine which supported portal task you want to perform. "
        'Tell me which FDR or portal operation you want to check.'
    )


def build_no_evidence_reply(question: str, capability_context: Any = None) -> str:
    """Fallback when a supported/in-domain request returned no records or documents."""
    related = []
    if isinstance(capability_context, dict):
        related = select_relevant_capabilities(capability_context, question)
    if related:
        overview = format_capability_overview(capability_context, question)
        return (
            "I couldn't find matching records or policy documents for that request in your "
            "institution's authorized information.\n\n"
            f'{overview}\n\n'
            'If you are asking about a specific FDR, include its FDR reference so I can check it.'
        )
    hint = capability_sentence(capability_context, question)
    parts = [
        "I couldn't find matching records or policy documents for that request in your "
        "institution's authorized information."
    ]
    if hint:
        parts.append(hint)
    parts.append(
        "If you are asking about a specific FDR, include its FDR reference; otherwise, tell me "
        'which portal task you want to check.'
    )
    return ' '.join(parts)
