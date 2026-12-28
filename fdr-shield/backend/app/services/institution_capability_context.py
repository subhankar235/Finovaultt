"""Live capability context for the Institutional AI Assistant.

Builds a permission-filtered, human-readable catalog directly from the
registered tool metadata at request time.  It is used as factual grounding
for questions about what the assistant/portal can do and how to use a
feature, so those replies do not depend on ingested RAG documents or on
hardcoded question/answer mappings.
"""

from __future__ import annotations

import re
from typing import Any

from app.services.institution_tools import get_tool_catalog, get_tool_metadata
from app.services.institution_tools.dispatcher import list_available_tools

CATEGORY_LABELS: dict[str, str] = {
    'a': 'FDR and Case Information',
    'b': 'Institutional Actions',
    'c': 'Conversation and Support',
    'd': 'Notifications',
    'e': 'Validation and Security',
    'f': 'System and Operations',
}

# Categories that describe day-to-day portal/assistant capabilities.  Other
# categories are internal validation/system tooling but remain available in
# the catalog for diagnostic questions.
USER_FACING_CATEGORIES = frozenset({'a', 'b', 'c', 'd'})

_CAPABILITY_QUESTION_PATTERNS = (
    re.compile(r'\bwhat\s+(?:all\s+)?can\s+(?:you|the\s+(?:ai\s+)?assistant)\s+do\b', re.I),
    re.compile(
        r'\bwhat\s+(?:are|is)\s+(?:your|the\s+assistant(?:\'s)?)\s+'
        r'(?:capabilities|features|functions|skills)\b',
        re.I,
    ),
    re.compile(r'\bhow\s+(?:can|do)\s+(?:you|the\s+(?:ai\s+)?assistant)\s+help\b', re.I),
    re.compile(
        r'\bwhat\s+(?:help|assistance|support)\s+can\s+(?:you|the\s+(?:ai\s+)?assistant)\s+'
        r'(?:provide|offer|give)\b',
        re.I,
    ),
    re.compile(
        r'\b(?:show|list|tell)\s+me\s+(?:what\s+)?(?:you|the\s+(?:ai\s+)?assistant)\s+can\s+do\b',
        re.I,
    ),
    re.compile(
        r'^(?:help|who\s+are\s+you|what\s+are\s+you|what\s+is\s+this\s+assistant|'
        r'what\s+can\s+i\s+ask(?:\s+you)?)[\s!?.,]*$',
        re.I,
    ),
)

_FEATURE_USAGE_PATTERNS = (
    re.compile(
        r'\bhow\s+(?:do|can|should)\s+(?:i|we|one|a\s+user|an\s+institution)\s+'
        r'(?:use|access|enable|configure|set\s+up|get\s+started\s+with)\b',
        re.I,
    ),
    re.compile(
        r'\bhow\s+to\s+(?:use|access|enable|configure|set\s+up|get\s+started\s+with)\b',
        re.I,
    ),
    re.compile(
        r'\b(?:explain|describe|tell\s+me\s+about|what\s+is|what\s+are|overview\s+of)\b'
        r'.{0,80}\bfeatures?\b',
        re.I,
    ),
    re.compile(r'\bfeatures?\s+(?:overview|guide|workflow|walkthrough)\b', re.I),
    re.compile(r'\b(?:portal|assistant)\s+features?\b', re.I),
    re.compile(r'\bwhat\s+(?:is|are)\b.{0,60}\bused\s+for\b', re.I),
)

_DESCRIPTION_GUIDANCE_MARKERS = (
    'policy',
    'requirement',
    'procedure',
    'guide',
    'how to',
    'capabilit',
    'overview',
)

_TOKEN_RE = re.compile(r'[a-z0-9]+')
_STOPWORDS = frozenset({
    'a', 'an', 'and', 'are', 'as', 'at', 'be', 'by', 'can', 'could', 'do',
    'does', 'for', 'from', 'how', 'i', 'in', 'is', 'it', 'me', 'my', 'of',
    'on', 'or', 'our', 'please', 'should', 'that', 'the', 'their', 'them',
    'this', 'to', 'us', 'use', 'using', 'we', 'what', 'when', 'where',
    'which', 'who', 'why', 'will', 'with', 'would', 'you', 'your', 'about',
    'explain', 'describe', 'tell', 'feature', 'features', 'available',
})


def _clean_message(message: str) -> str:
    return re.sub(r'\s+', ' ', (message or '').strip())


def is_capability_question(message: str) -> bool:
    """Return whether the user is asking about the assistant's capabilities."""
    text = _clean_message(message)
    if not text:
        return False
    return any(pattern.search(text) for pattern in _CAPABILITY_QUESTION_PATTERNS)


def is_feature_usage_question(message: str) -> bool:
    """Return whether the user is asking how to use or understand a feature."""
    text = _clean_message(message)
    if not text:
        return False
    return any(pattern.search(text) for pattern in _FEATURE_USAGE_PATTERNS)


def is_policy_or_guidance_description(description: str) -> bool:
    """Return whether tool metadata describes policy/guidance content."""
    low = (description or '').casefold()
    return any(marker in low for marker in _DESCRIPTION_GUIDANCE_MARKERS)


def _humanize_tool_name(name: str) -> str:
    return ' '.join(part for part in str(name or '').split('_') if part).capitalize()


_ARGUMENT_LABELS = {
    'fdr_ref': 'FDR reference',
    'fdr_number': 'FDR number',
    'fdr_id': 'FDR',
    'bank_name': 'bank name',
    'min_amount': 'minimum amount',
    'max_amount': 'maximum amount',
    'days_ahead': 'days ahead',
    'policy_ref': 'policy reference',
    'clause_id': 'clause',
    'fdr_refs': 'FDR references',
    'new_fdr_number': 'replacement FDR number',
    'issue_date': 'issue date',
    'maturity_date': 'maturity date',
    'document_type': 'document type',
    'document_id': 'document',
    'release_request_id': 'release request',
    'notification_id': 'notification',
    'action_id': 'action',
    'conversation_id': 'conversation',
    'target_language': 'target language',
    'recipient_mode': 'recipient mode',
    'custom_email': 'email address',
    'corrected_fields': 'fields to correct',
    'bank_account_details': 'bank account details',
    'missing_fields': 'missing details',
    'preference_text': 'preference',
    'reminder_type': 'reminder type',
    'institution_id': 'institution',
}


def _humanize_argument_name(name: str) -> str:
    key = str(name or '').strip()
    if key in _ARGUMENT_LABELS:
        return _ARGUMENT_LABELS[key]
    return ' '.join(part for part in key.replace('-', '_').split('_') if part) or key


def _build_entry(tool: dict[str, Any]) -> dict[str, Any] | None:
    name = tool.get('name')
    meta = get_tool_metadata(name) if name else None
    if meta is None:
        return None
    schema = meta.input_schema or {}
    properties = schema.get('properties') or {}
    required = list(schema.get('required') or [])
    optional = [key for key in properties if key not in required]
    category = meta.category or tool.get('category') or 'a'
    confirmation_required = bool(meta.confirmation_required and not meta.read_only)
    if meta.read_only:
        usage_note = 'Read-only lookup; no confirmation is needed.'
    elif confirmation_required:
        usage_note = 'State-changing action; explicit user confirmation is required before execution.'
    else:
        usage_note = 'State-changing action.'
    if required:
        labels = [_humanize_argument_name(item) for item in required]
        usage_note += f" Required input(s): {', '.join(labels)}."

    return {
        'name': name,
        'title': _humanize_tool_name(name),
        'description': meta.description,
        'category': category,
        'category_label': CATEGORY_LABELS.get(category, 'Other'),
        'read_only': bool(meta.read_only),
        'requires_confirmation': confirmation_required,
        'required_arguments': required,
        'optional_arguments': optional,
        'usage_note': usage_note,
        'user_facing': category in USER_FACING_CATEGORIES,
    }


async def build_capability_catalog(actor_user: Any = None) -> dict[str, Any]:
    """Build the live permission-filtered capability catalog for an actor."""
    if actor_user is not None:
        tools = await list_available_tools(actor_user)
    else:
        tools = get_tool_catalog()

    entries_by_category: dict[str, list[dict[str, Any]]] = {}
    total = 0
    for tool in tools:
        entry = _build_entry(tool)
        if entry is None:
            continue
        entries_by_category.setdefault(entry['category'], []).append(entry)
        total += 1

    ordered_categories: list[dict[str, Any]] = []
    known_order = list(CATEGORY_LABELS.keys())
    extra = sorted(cat for cat in entries_by_category if cat not in CATEGORY_LABELS)
    for category in [*known_order, *extra]:
        entries = entries_by_category.get(category)
        if not entries:
            continue
        entries = sorted(entries, key=lambda item: str(item.get('name') or ''))
        ordered_categories.append({
            'category': category,
            'label': CATEGORY_LABELS.get(category, 'Other'),
            'user_facing': category in USER_FACING_CATEGORIES,
            'tool_count': len(entries),
            'tools': entries,
        })

    return {
        'source': 'live_tool_registry',
        'scope': 'permission_filtered_for_authenticated_actor',
        'tool_count': total,
        'category_count': len(ordered_categories),
        'categories': ordered_categories,
    }


def _query_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for raw in _TOKEN_RE.findall((text or '').casefold()):
        if len(raw) < 2 or raw in _STOPWORDS:
            continue
        if len(raw) > 4 and raw.endswith('ies'):
            raw = raw[:-3] + 'y'
        elif len(raw) > 4 and raw.endswith('s') and not raw.endswith('ss'):
            raw = raw[:-1]
        tokens.add(raw)
    return tokens


def _tokens_overlap(query: str, candidate: str) -> int:
    right = _query_tokens(candidate)
    score = 0
    for token in _query_tokens(query):
        if token in right or any(
            len(token) >= 4 and len(part) >= 4
            and (token.startswith(part) or part.startswith(token))
            for part in right
        ):
            score += 1
    return score


def select_relevant_capabilities(
    catalog: dict[str, Any] | None,
    question: str,
    *,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Return catalog tools whose live metadata best matches the question."""
    if not isinstance(catalog, dict):
        return []
    scored: list[tuple[int, dict[str, Any]]] = []
    for group in catalog.get('categories') or []:
        if not isinstance(group, dict):
            continue
        label = str(group.get('label') or '')
        for tool in group.get('tools') or []:
            if not isinstance(tool, dict):
                continue
            name_text = str(tool.get('name') or '').replace('_', ' ')
            haystack = ' '.join([
                name_text,
                str(tool.get('title') or ''),
                str(tool.get('description') or ''),
                label,
            ])
            score = _tokens_overlap(question, haystack)
            if str(tool.get('category') or '') in USER_FACING_CATEGORIES:
                score += 0
            if score > 0:
                scored.append((score, tool))
    scored.sort(key=lambda item: (-item[0], str(item[1].get('name') or '')))
    return [tool for _score, tool in scored[:limit]]


def _user_facing_description(tool: dict[str, Any]) -> str:
    description = str(tool.get('description') or '').strip()
    return description.replace('the caller institution', 'your institution')


def format_capability_overview(
    catalog: dict[str, Any] | None,
    question: str = '',
    *,
    relevant_only: bool = True,
) -> str:
    """Render a concise deterministic capability summary from the live catalog."""
    if not isinstance(catalog, dict) or not catalog.get('categories'):
        return ''

    relevant = select_relevant_capabilities(catalog, question) if relevant_only and question else []
    if relevant:
        lines = ['Here are the relevant portal capabilities available to you:']
        for tool in relevant:
            lines.append(
                f"- {tool.get('title')} [{tool.get('category_label')}]: "
                f"{_user_facing_description(tool)} {tool.get('usage_note')}"
            )
        return '\n'.join(lines)

    lines = ['Here are the portal capabilities available to you:']
    for group in catalog.get('categories') or []:
        if not isinstance(group, dict) or not group.get('user_facing'):
            continue
        tools = [tool for tool in group.get('tools') or [] if isinstance(tool, dict)]
        if not tools:
            continue
        lines.append(f"\n{group.get('label')}:")
        for tool in tools:
            lines.append(
                f"- {tool.get('title')}: {_user_facing_description(tool)} {tool.get('usage_note')}"
            )
    if len(lines) == 1:
        # No user-facing category available: show every permitted capability.
        for group in catalog.get('categories') or []:
            if not isinstance(group, dict):
                continue
            lines.append(f"\n{group.get('label')}:")
            for tool in group.get('tools') or []:
                if isinstance(tool, dict):
                    lines.append(
                        f"- {tool.get('title')}: {_user_facing_description(tool)} {tool.get('usage_note')}"
                    )
    return '\n'.join(lines)
