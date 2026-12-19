"""Category E — Validation and Security Tools.

These checks are enforced in the backend execution pipeline.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult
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
            success=False,
            tool_name='validate_tool_arguments',
            status='completed',
            data={
                'valid': False,
                'errors': [f'Tool "{tool_name}" is not registered.'],
            },
        )

    errors = []
    required = metadata.input_schema.get('required', [])
    for field_name in required:
        if field_name not in tool_args:
            errors.append(f'Missing required argument: {field_name}')

    properties = metadata.input_schema.get('properties', {})
    for field_name, field_schema in properties.items():
        if field_name in tool_args:
            value = tool_args[field_name]
            expected_type = field_schema.get('type')
            if expected_type == 'string' and not isinstance(value, str):
                errors.append(f'Argument "{field_name}" must be a string.')
            elif expected_type == 'integer' and not isinstance(value, int):
                errors.append(f'Argument "{field_name}" must be an integer.')
            elif expected_type == 'number' and not isinstance(value, (int, float)):
                errors.append(f'Argument "{field_name}" must be a number.')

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
    from app.models.fdr import FDR
    from sqlalchemy import select

    fdr_ref = arguments.get('fdr_ref', '')
    if not fdr_ref:
        return DispatchResult(
            success=False,
            tool_name='authorize_fdr_access',
            status='invalid_arguments',
            error='fdr_ref is required.',
        )

    norm = fdr_ref.replace('-', '').replace('_', '').strip().casefold()
    candidates = list((await session.scalars(
        select(FDR).where(
            FDR.institution_id == actor_user.institution_id,
            FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%")
        ).limit(10)
    )).all())

    authorized = any(
        f.fdr_number.replace('-', '').replace('_', '').casefold() == norm
        for f in candidates
    )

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
    role = getattr(actor_user, 'role', None)

    role_permissions = {
        'institution': {'institution:read', 'institution:write'},
        'aicte_official': {'institution:read', 'institution:write', 'institution:execute'},
        'admin': {'institution:read', 'institution:write', 'institution:execute'},
    }

    allowed = permission in role_permissions.get(role, set())

    return DispatchResult(
        success=True,
        tool_name='check_role_permission',
        status='completed',
        data={
            'allowed': allowed,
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

    import re
    # Redact email addresses
    redacted = re.sub(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', '[REDACTED_EMAIL]', text)
    # Redact phone numbers
    redacted = re.sub(r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b', '[REDACTED_PHONE]', redacted)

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

    import re
    injection_patterns = [
        r'(?i)ignore\s+previous\s+instructions',
        r'(?i)disregard\s+all\s+prior',
        r'(?i)system\s*:\s*you\s+are\s+now',
        r'(?i)jailbreak',
        r'(?i)prompt\s+injection',
        r'(?i)override\s+safety',
    ]

    detected = any(re.search(p, text) for p in injection_patterns)
    risk_level = 'high' if detected else 'low'

    return DispatchResult(
        success=True,
        tool_name='detect_prompt_injection',
        status='completed',
        data={
            'injection_detected': detected,
            'risk_level': risk_level,
        },
    )


# --- validate_grounded_answer ---

async def handle_validate_grounded_answer(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    answer = arguments.get('answer', '')
    evidence = arguments.get('evidence', [])

    if not answer:
        return DispatchResult(
            success=False,
            tool_name='validate_grounded_answer',
            status='invalid_arguments',
            error='answer is required.',
        )

    # Simple heuristic: check if answer contains unsupported claims
    unsupported = []
    if 'genuine' in answer.lower() or 'authentic' in answer.lower():
        unsupported.append('Claim of authenticity not supported by evidence')

    return DispatchResult(
        success=True,
        tool_name='validate_grounded_answer',
        status='completed',
        data={
            'grounded': len(unsupported) == 0,
            'unsupported_claims': unsupported,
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

    violations = []
    if '100%' in response and ('genuine' in response.lower() or 'authentic' in response.lower()):
        violations.append('Absolute authenticity claim prohibited')
    if 'guaranteed' in response.lower() and 'bank' in response.lower():
        violations.append('Bank guarantee claim prohibited')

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
    citations_in_response = set(re.findall(r'\[\d+\]', response))
    source_ids = {s.get('citation_id', '') for s in sources if s.get('citation_id')}

    missing = citations_in_response - source_ids

    return DispatchResult(
        success=True,
        tool_name='check_citation_completeness',
        status='completed',
        data={
            'complete': len(missing) == 0,
            'missing_citations': sorted(missing),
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

    return DispatchResult(
        success=True,
        tool_name='check_tool_allowlist',
        status='completed',
        data={
            'allowed': metadata is not None and metadata.enabled,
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
