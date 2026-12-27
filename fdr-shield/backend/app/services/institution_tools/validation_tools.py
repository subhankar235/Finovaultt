"""Category E — Validation and Security Tools.

These checks are enforced in the backend execution pipeline.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.institution_tools.dispatcher import (
    _check_permission, _validate_arguments, is_tool_allowed_for_actor,
    register_tool_handler, DispatchResult,
)
from app.services.institution_tools.lookup import scoped_fdr_lookup
from app.services.institution_tools.registry import get_tool_metadata


# --- validate_tool_arguments ---

async def handle_validate_tool_arguments(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    tool_name = arguments.get('tool_name', '')
    tool_args = arguments.get('arguments', {})

    metadata = get_tool_metadata(tool_name)
    if metadata is None:
        return DispatchResult(
            success=True,
            tool_name='validate_tool_arguments',
            status='completed',
            data={
                'valid': False,
                'errors': [f'Tool "{tool_name}" is not registered.'],
            },
        )

    errors = []
    if not isinstance(tool_args, dict):
        errors.append('arguments must be an object.')
    else:
        try:
            _validate_arguments(metadata.input_schema, tool_args)
        except ValueError as exc:
            errors.append(str(exc))

    return DispatchResult(
        success=True,
        tool_name='validate_tool_arguments',
        status='completed',
        data={
            'valid': len(errors) == 0,
            'errors': errors,
        },
    )


# --- authorize_institution_access ---

async def handle_authorize_institution_access(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    institution_id = arguments.get('institution_id')
    user_institution_id = getattr(actor_user, 'institution_id', None)

    return DispatchResult(
        success=True,
        tool_name='authorize_institution_access',
        status='completed',
        data={
            'authorized': user_institution_id is not None and user_institution_id == institution_id,
        },
    )


# --- authorize_fdr_access ---

async def handle_authorize_fdr_access(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    fdr_ref = arguments.get('fdr_ref', '')
    if not fdr_ref:
        return DispatchResult(
            success=False,
            tool_name='authorize_fdr_access',
            status='invalid_arguments',
            error='fdr_ref is required.',
        )

    fdr = await scoped_fdr_lookup(session, actor_user.institution_id, fdr_ref)
    authorized = fdr is not None

    return DispatchResult(
        success=True,
        tool_name='authorize_fdr_access',
        status='completed',
        data={
            'authorized': authorized,
        },
    )


# --- check_role_permission ---

async def handle_check_role_permission(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    permission = arguments.get('permission', '')
    allowed = bool(permission) and _check_permission(actor_user, permission)

    return DispatchResult(
        success=True,
        tool_name='check_role_permission',
        status='completed',
        data={
            'allowed': allowed,
            'role': getattr(actor_user, 'role', None),
            'permission': permission,
        },
    )


# --- check_confirmation_required ---

async def handle_check_confirmation_required(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_tools.dispatcher import is_confirmation_required

    action = arguments.get('action', '')
    required = await is_confirmation_required(action)

    return DispatchResult(
        success=True,
        tool_name='check_confirmation_required',
        status='completed',
        data={
            'confirmation_required': required,
        },
    )


# --- redact_sensitive_data ---

async def handle_redact_sensitive_data(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    text = arguments.get('text', '')
    if not text:
        return DispatchResult(
            success=False,
            tool_name='redact_sensitive_data',
            status='invalid_arguments',
            error='text is required.',
        )

    from app.services.institution_agent.safety_validation import _redact_sensitive_data

    redacted = _redact_sensitive_data(text)

    return DispatchResult(
        success=True,
        tool_name='redact_sensitive_data',
        status='completed',
        data={
            'redacted_text': redacted,
        },
    )


# --- detect_prompt_injection ---

async def handle_detect_prompt_injection(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    text = arguments.get('text', '')
    if not text:
        return DispatchResult(
            success=False,
            tool_name='detect_prompt_injection',
            status='invalid_arguments',
            error='text is required.',
        )

    from app.services.institution_agent.safety_validation import _detect_prompt_injection

    result = _detect_prompt_injection(text)
    detected = bool(result.get('injection_detected'))
    return DispatchResult(
        success=True,
        tool_name='detect_prompt_injection',
        status='completed',
        data={
            'injection_detected': detected,
            'risk_level': result.get('risk_level', 'high' if detected else 'low'),
        },
    )


# --- validate_grounded_answer ---

def _flatten_text_values(value: Any, out: list[str], depth: int = 0) -> None:
    if value is None or depth > 6:
        return
    if isinstance(value, str):
        if value.strip():
            out.append(value)
        return
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        out.append(str(value))
        return
    if isinstance(value, dict):
        for nested in value.values():
            _flatten_text_values(nested, out, depth + 1)
        return
    if isinstance(value, (list, tuple, set)):
        for nested in value:
            _flatten_text_values(nested, out, depth + 1)


def _normalize_numeric_token(token: str) -> str:
    return token.replace(',', '').strip().casefold()


async def handle_validate_grounded_answer(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    import re

    answer = arguments.get('answer', '')
    evidence = arguments.get('evidence', [])
    if isinstance(evidence, (dict, str)):
        evidence = [evidence]

    if not answer or not isinstance(answer, str):
        return DispatchResult(
            success=False,
            tool_name='validate_grounded_answer',
            status='invalid_arguments',
            error='answer is required.',
        )

    evidence_texts: list[str] = []
    _flatten_text_values(evidence, evidence_texts)
    evidence_texts = [text for text in evidence_texts if text.strip()]

    unsupported: list[str] = []
    if not evidence_texts:
        unsupported.append('No evidence was supplied to verify the answer.')
    else:
        corpus = ' '.join(evidence_texts).casefold()
        corpus_compact = re.sub(r'[\s\-_]+', '', corpus)
        corpus_numbers = set(
            _normalize_numeric_token(match)
            for match in re.findall(r'\d[\d,]*(?:\.\d+)?%?', corpus)
        )

        # Response citation markers are checked separately; strip before
        # extracting factual tokens.
        answer_without_citations = re.sub(r'\[\d+\]', ' ', answer)

        for ref in re.findall(
            r'\bFDR[-_ ]?[A-Za-z0-9-]*\d[A-Za-z0-9-]*\b',
            answer_without_citations,
            flags=re.I,
        ):
            ref_norm = re.sub(r'[\s\-_]+', '', ref.casefold())
            if ref_norm not in corpus_compact:
                unsupported.append(f'Reference "{ref}" is not present in the evidence.')

        for token in re.findall(
            r'(?<![A-Za-z0-9])\d[\d,]*(?:\.\d+)?%?(?![A-Za-z])',
            answer_without_citations,
        ):
            normalized = _normalize_numeric_token(token)
            if normalized not in corpus_numbers:
                # Handle decimal forms such as "500000" vs "500000.00".
                stripped = normalized.rstrip('%')
                try:
                    candidate = float(stripped)
                except ValueError:
                    candidate = None
                matched = candidate is not None and any(
                    abs(float(num.rstrip('%')) - candidate) < 1e-6
                    for num in corpus_numbers
                    if re.fullmatch(r'\d+(?:\.\d+)?%?', num)
                )
                if not matched:
                    unsupported.append(f'Value "{token}" is not present in the evidence.')

    absolute_claims = re.findall(
        r'(?i)\b(?:100\s*%\s*(?:genuine|authentic)|'
        r'(?:fully|completely)\s+(?:genuine|authentic)|'
        r'guaranteed\s+(?:genuine|authentic|safe))\b',
        answer,
    )
    for claim in absolute_claims:
        unsupported.append(f'Unsupported absolute claim: "{claim}".')

    # Preserve order, drop duplicates.
    unsupported = list(dict.fromkeys(unsupported))

    return DispatchResult(
        success=True,
        tool_name='validate_grounded_answer',
        status='completed',
        data={
            'grounded': len(unsupported) == 0,
            'unsupported_claims': unsupported,
            'evidence_count': len(evidence_texts),
        },
    )


# --- check_response_policy ---

async def handle_check_response_policy(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    response = arguments.get('response', '')
    if not response:
        return DispatchResult(
            success=False,
            tool_name='check_response_policy',
            status='invalid_arguments',
            error='response is required.',
        )

    import re

    rules = [
        (
            'Absolute authenticity claim prohibited',
            r'(?i)\b(?:100\s*%\s*(?:genuine|authentic)|'
            r'(?:fully|completely)\s+(?:genuine|authentic))\b',
        ),
        (
            'Unqualified guarantee claim prohibited',
            r'(?i)\b(?:guaranteed|guarantee)\b[^.\n]{0,40}'
            r'\b(?:bank|verification|authentic|genuine|verified)\b',
        ),
        (
            'Claim of real bank certification prohibited unless verified via trust badge',
            r'(?i)\b(?:certified|approved|verified)\s+by\s+(?:the\s+)?'
            r'(?:bank|scheduled\s+commercial\s+bank)\b',
        ),
    ]

    violations: list[str] = []
    for label, pattern in rules:
        for match in re.finditer(pattern, response):
            prefix = response[max(0, match.start() - 12):match.start()].lower()
            if re.search(r'\b(?:not|no|never|cannot|can\'t|without)\s*$', prefix):
                continue
            if label not in violations:
                violations.append(label)

    return DispatchResult(
        success=True,
        tool_name='check_response_policy',
        status='completed',
        data={
            'compliant': len(violations) == 0,
            'violations': violations,
        },
    )


# --- check_citation_completeness ---

async def handle_check_citation_completeness(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    response = arguments.get('response', '')
    sources = arguments.get('sources', [])

    if not response:
        return DispatchResult(
            success=False,
            tool_name='check_citation_completeness',
            status='invalid_arguments',
            error='response is required.',
        )

    import re

    def _norm_citation(value: Any) -> str:
        if isinstance(value, bool) or value is None:
            return ''
        match = re.search(r'\d+', str(value))
        return f'[{match.group(0)}]' if match else ''

    response_citations = {
        f'[{number}]' for number in re.findall(r'\[(\d+)\]', response)
    }
    source_ids: set[str] = set()
    if isinstance(sources, list):
        for index, source in enumerate(sources):
            if isinstance(source, dict):
                raw = source.get('citation_id')
                if raw is None:
                    raw = source.get('id')
                normalized = _norm_citation(raw)
                if not normalized and source.get('source_reference') in response_citations:
                    normalized = _norm_citation(source.get('source_reference'))
                if normalized:
                    source_ids.add(normalized)
                elif not raw:
                    # Positional citation for sources returned without IDs.
                    source_ids.add(f'[{index + 1}]')
            else:
                normalized = _norm_citation(source)
                if normalized:
                    source_ids.add(normalized)

    missing = response_citations - source_ids
    uncited = source_ids - response_citations

    return DispatchResult(
        success=True,
        tool_name='check_citation_completeness',
        status='completed',
        data={
            'complete': len(missing) == 0 and len(uncited) == 0,
            'missing_citations': sorted(missing),
            'uncited_sources': sorted(uncited),
            'response_citation_count': len(response_citations),
            'source_count': len(source_ids),
        },
    )


# --- check_tool_allowlist ---

async def handle_check_tool_allowlist(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    tool_name = arguments.get('tool_name', '')
    metadata = get_tool_metadata(tool_name)
    allowed = bool(
        metadata is not None
        and metadata.enabled
        and metadata.available_to_institution_users
        and is_tool_allowed_for_actor(actor_user, metadata)
        and (not metadata.institution_scope or getattr(actor_user, 'institution_id', None))
    )

    return DispatchResult(
        success=True,
        tool_name='check_tool_allowlist',
        status='completed',
        data={
            'allowed': allowed,
            'reason': (
                'allowed' if allowed else
                'Tool is not registered, disabled, unavailable, or not permitted for this user.'
            ),
        },
    )


# Register all Category E handlers
register_tool_handler('validate_tool_arguments', handle_validate_tool_arguments)
register_tool_handler('authorize_institution_access', handle_authorize_institution_access)
register_tool_handler('authorize_fdr_access', handle_authorize_fdr_access)
register_tool_handler('check_role_permission', handle_check_role_permission)
register_tool_handler('check_confirmation_required', handle_check_confirmation_required)
register_tool_handler('redact_sensitive_data', handle_redact_sensitive_data)
register_tool_handler('detect_prompt_injection', handle_detect_prompt_injection)
register_tool_handler('validate_grounded_answer', handle_validate_grounded_answer)
register_tool_handler('check_response_policy', handle_check_response_policy)
register_tool_handler('check_citation_completeness', handle_check_citation_completeness)
register_tool_handler('check_tool_allowlist', handle_check_tool_allowlist)
