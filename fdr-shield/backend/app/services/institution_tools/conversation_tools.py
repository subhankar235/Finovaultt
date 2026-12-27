"""Category C — Conversation and Memory Tools.

Support contextual conversations and follow-up questions.
Store relevant summaries and references in persistent storage.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult
from app.services.institution_tools.lookup import scoped_fdr_lookup
from app.services.institution_tools.registry import get_tool_metadata


# --- get_conversation_history ---

async def handle_get_conversation_history(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    conversation_id = arguments.get('conversation_id', '')
    try:
        limit = max(1, min(int(arguments.get('limit', 50) or 50), 200))
    except (TypeError, ValueError):
        limit = 50

    from app.services.institution_conversation import (
        get_conversation_messages,
        get_conversation_summary,
    )
    messages = await get_conversation_messages(
        user_id=actor_user.id,
        conversation_id=conversation_id or None,
        limit=limit,
        session=session,
    )
    summary = None
    if conversation_id:
        summary = await get_conversation_summary(
            user_id=actor_user.id,
            conversation_id=conversation_id,
            session=session,
        )

    return DispatchResult(
        success=True,
        tool_name='get_conversation_history',
        status='completed',
        data={
            'conversation_id': conversation_id,
            'messages': messages,
            'summary': summary,
        },
    )


# --- save_conversation_summary ---

async def handle_save_conversation_summary(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    conversation_id = arguments.get('conversation_id', '')
    summary = arguments.get('summary', '')

    if not conversation_id or not summary:
        return DispatchResult(
            success=False,
            tool_name='save_conversation_summary',
            status='invalid_arguments',
            error='conversation_id and summary are required.',
        )

    from app.services.institution_conversation import save_conversation_summary
    saved = await save_conversation_summary(
        user_id=actor_user.id,
        conversation_id=conversation_id,
        summary=summary,
        session=session,
        institution_id=actor_user.institution_id,
        ip=ip,
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='save_conversation_summary',
        status='completed',
        data={
            'success': True,
            'conversation_id': conversation_id,
            'updated_at': saved.get('updated_at'),
        },
    )


# --- resolve_fdr_reference ---

async def handle_resolve_fdr_reference(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    reference = arguments.get('reference', '')
    if not reference:
        return DispatchResult(
            success=False,
            tool_name='resolve_fdr_reference',
            status='invalid_arguments',
            error='reference is required.',
        )

    fdr = await scoped_fdr_lookup(session, actor_user.institution_id, reference)
    if fdr is not None:
        return DispatchResult(
            success=True,
            tool_name='resolve_fdr_reference',
            status='completed',
            data={
                'resolved': True,
                'fdr_ref': fdr.fdr_number,
                'fdr_id': fdr.id,
            },
            source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
        )

    return DispatchResult(
        success=False,
        tool_name='resolve_fdr_reference',
        status='not_found',
        error=f'FDR reference "{reference}" could not be resolved.',
        data={'resolved': False},
    )


# --- clarify_missing_information ---

async def handle_clarify_missing_information(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    missing_fields = arguments.get('missing_fields', [])
    context = arguments.get('context', '')

    if not missing_fields:
        return DispatchResult(
            success=False,
            tool_name='clarify_missing_information',
            status='invalid_arguments',
            error='missing_fields is required.',
        )

    return DispatchResult(
        success=True,
        tool_name='clarify_missing_information',
        status='completed',
        data={
            'clarification_requested': True,
            'missing_fields': missing_fields,
            'context': context,
        },
    )


# --- get_user_preferences ---

async def handle_get_user_preferences(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.agent_memory_service import get_preference
    pref = await get_preference(session, actor_user.id)
    return DispatchResult(
        success=True,
        tool_name='get_user_preferences',
        status='completed',
        data={
            'preferences': {
                'preference_text': pref.preference_text if pref else '',
                'has_preference': pref is not None,
            },
        },
    )


# --- set_user_preferences ---

async def handle_set_user_preferences(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.agent_memory_service import save_preference

    preference_text = arguments.get('preference_text', '')
    if not preference_text:
        return DispatchResult(
            success=False,
            tool_name='set_user_preferences',
            status='invalid_arguments',
            error='preference_text is required.',
        )

    await save_preference(
        session=session,
        user_id=actor_user.id,
        preference_text=preference_text,
        ip=ip,
    )

    return DispatchResult(
        success=True,
        tool_name='set_user_preferences',
        status='completed',
        data={'success': True},
    )


# --- translate_response ---

async def handle_translate_response(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    text = arguments.get('text', '')
    target_language = (arguments.get('target_language', '') or '').strip()

    if not text:
        return DispatchResult(
            success=False,
            tool_name='translate_response',
            status='invalid_arguments',
            error='text is required.',
        )
    if not target_language:
        return DispatchResult(
            success=False,
            tool_name='translate_response',
            status='invalid_arguments',
            error='target_language is required.',
        )

    from app.core.config import get_settings
    from app.services.institution_llm_service import request_institution_llm

    settings = get_settings()
    payload = {
        'temperature': 0.0,
        'max_tokens': 2000,
        'messages': [
            {
                'role': 'system',
                'content': (
                    'You are a translation engine. Translate the user text into '
                    f'the requested target language ({target_language}). Preserve '
                    'numbers, FDR references, and formatting. Return only the '
                    'translated text with no commentary.'
                ),
            },
            {'role': 'user', 'content': text},
        ],
    }
    content, provider, error = await request_institution_llm(settings, payload)
    if not content:
        return DispatchResult(
            success=False,
            tool_name='translate_response',
            status='unavailable',
            error='Translation provider is not configured or unavailable.',
            data={
                'target_language': target_language,
                'translation_available': False,
            },
        )

    return DispatchResult(
        success=True,
        tool_name='translate_response',
        status='completed',
        data={
            'translated_text': content,
            'target_language': target_language,
            'source_language': 'auto',
            'provider': provider,
        },
    )


# Register all Category C handlers
register_tool_handler('get_conversation_history', handle_get_conversation_history)
register_tool_handler('save_conversation_summary', handle_save_conversation_summary)
register_tool_handler('resolve_fdr_reference', handle_resolve_fdr_reference)
register_tool_handler('clarify_missing_information', handle_clarify_missing_information)
register_tool_handler('get_user_preferences', handle_get_user_preferences)
register_tool_handler('set_user_preferences', handle_set_user_preferences)
register_tool_handler('translate_response', handle_translate_response)
