"""Schema-driven tool argument construction for the Institutional Assistant.

The planner returns candidate arguments; runtime identity/context values come
from the authenticated request and earlier execution steps.  This module
merges those sources strictly according to each registered tool's
``input_schema`` and reports required fields that are still missing.

No empty strings or fabricated defaults are ever supplied for required fields.
"""

from __future__ import annotations

import re
from typing import Any

from app.services.institution_agent.runtime import get_institution_runtime

# Match references such as FDR-1024, FDR_1024, FDR 1024 or FDR2024-001.
# A digit is required after a bare separator so ordinary words ("FDRs",
# "FDR number") are not mistaken for a reference.
_FDR_REF_RE = re.compile(
    r'\bFDR(?:-[A-Za-z0-9-]{2,}|[-_ ]?[A-Za-z0-9-]*\d[A-Za-z0-9-]*)\b',
    re.I,
)

# Common argument names emitted by LLMs, mapped to the registered schema field.
_FIELD_ALIASES = {
    'fdr_reference': 'fdr_ref',
    'fdr_reference_number': 'fdr_ref',
    'fdr_number': 'fdr_ref',
    'fdr_id': 'fdr_ref',
    'fdr': 'fdr_ref',
    'reason_text': 'reason',
    'justification': 'reason',
    'details': 'reason',
    'conversation': 'conversation_id',
    'idempotency_key': '_idempotency_key',
}


def extract_fdr_ref(text: str | None) -> str | None:
    """Extract an FDR reference such as FDR-1024 from free text."""
    if not text:
        return None
    match = _FDR_REF_RE.search(text)
    if not match:
        return None
    return re.sub(r'\s+', '', match.group(0)).replace('_', '-')


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _extract_reason(user_message: str) -> str | None:
    """Extract an explicit reason (``because ...`` or ``reason: ...``)."""
    text = (user_message or '').strip()
    match = re.search(r'(?i)\b(?:because|reason\s*:)\s*(.+)$', text)
    if match and match.group(1).strip():
        return match.group(1).strip()
    return None


def _coerce_value(value: Any, field_schema: dict[str, Any]) -> Any:
    """Coerce stringly LLM values to the schema's declared scalar type."""
    if not isinstance(field_schema, dict):
        return value
    expected = field_schema.get('type')
    try:
        if expected == 'integer' and isinstance(value, str):
            stripped = value.strip()
            if re.fullmatch(r'-?\d+', stripped):
                return int(stripped)
        elif expected == 'number' and isinstance(value, str):
            stripped = value.strip()
            if re.fullmatch(r'-?\d+(?:\.\d+)?', stripped):
                return float(stripped)
        elif expected == 'boolean' and isinstance(value, str):
            low = value.strip().lower()
            if low in {'true', 'yes', '1'}:
                return True
            if low in {'false', 'no', '0'}:
                return False
        elif expected == 'string' and isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        elif expected == 'array' and isinstance(value, str):
            import json
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        elif expected == 'object' and isinstance(value, str):
            import json
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
    except (ValueError, TypeError):
        return value
    return value


def build_tool_arguments(
    tool_info: dict[str, Any],
    state: dict[str, Any],
    actor_user: Any = None,
    fdr_ref: str | None = None,
    trace_id: str | None = None,
    step_outputs: dict[str, dict[str, Any]] | None = None,
    explicit_arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build validated arguments for a tool from its schema and context.

    Returns ``{'arguments': dict, 'missing_required': list[str]}``.
    """
    input_schema = tool_info.get('input_schema') or {}
    properties = input_schema.get('properties') or {}
    required = input_schema.get('required') or []

    if actor_user is None:
        actor_user, _, _, _ = get_institution_runtime(state)

    user_message = state.get('user_message', '') or ''
    resolved = state.get('resolved_references') or {}
    effective_fdr_ref = (
        fdr_ref
        or state.get('fdr_ref')
        or resolved.get('fdr_ref')
        or extract_fdr_ref(user_message)
    )

    context_map: dict[str, Any] = {
        'fdr_ref': effective_fdr_ref,
        'institution_id': state.get('institution_id'),
        'user_id': state.get('user_id') or (str(getattr(actor_user, 'id')) if actor_user else None),
        'trace_id': trace_id or state.get('trace_id'),
        'conversation_id': state.get('conversation_id'),
    }

    # Normalize explicit planner arguments onto real schema property names.
    explicit_clean: dict[str, Any] = {}
    for key, value in (explicit_arguments or {}).items():
        if not isinstance(key, str):
            continue
        target = key if key in properties else _FIELD_ALIASES.get(key)
        if target in properties and target not in explicit_clean:
            explicit_clean[target] = value
        elif target == '_idempotency_key':
            explicit_clean['_idempotency_key'] = value

    # Normalize resolved references as another source.
    resolved_clean: dict[str, Any] = {}
    for key, value in resolved.items():
        if not isinstance(key, str):
            continue
        target = key if key in properties else _FIELD_ALIASES.get(key)
        if target in properties and target not in resolved_clean:
            resolved_clean[target] = value

    steps = step_outputs or {}
    arguments: dict[str, Any] = {}

    for field_name, field_schema in properties.items():
        value = None
        found = False

        if field_name in explicit_clean and not _is_missing(explicit_clean[field_name]):
            value = explicit_clean[field_name]
            found = True
        elif field_name in resolved_clean and not _is_missing(resolved_clean[field_name]):
            value = resolved_clean[field_name]
            found = True
        elif field_name in context_map and not _is_missing(context_map[field_name]):
            value = context_map[field_name]
            found = True
        else:
            for prev_output in steps.values():
                if isinstance(prev_output, dict) and field_name in prev_output \
                        and not _is_missing(prev_output[field_name]):
                    value = prev_output[field_name]
                    found = True
                    break

        if not found and field_name == 'reason' and not _is_missing(user_message):
            extracted_reason = _extract_reason(user_message)
            if extracted_reason:
                value = extracted_reason
                found = True
            elif tool_info.get('name') == 'submit_correction':
                # Preserve the established correction workflow: the submitted
                # message itself may describe the requested correction.
                value = user_message.strip()
                found = True

        if not found and field_name == 'reference' and effective_fdr_ref:
            value = effective_fdr_ref
            found = True

        if found:
            arguments[field_name] = _coerce_value(value, field_schema)

    missing = [
        field_name for field_name in required
        if field_name not in arguments or _is_missing(arguments.get(field_name))
    ]
    return {'arguments': arguments, 'missing_required': missing}
