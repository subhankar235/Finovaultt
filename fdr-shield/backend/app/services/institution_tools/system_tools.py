"""Category F - Execution and System Management Tools.

Expose operational capabilities to authorized users. All metrics are derived
from real registry/audit/configuration state; unsupported capabilities report
an honest unavailable status rather than fabricated values.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult

logger = logging.getLogger(__name__)


# --- execute_institution_tool ---

async def handle_execute_institution_tool(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_tools.dispatcher import dispatch

    tool_name = arguments.get('tool_name', '')
    raw_args = arguments.get('arguments', {})
    if not isinstance(raw_args, dict):
        return DispatchResult(
            success=False,
            tool_name='execute_institution_tool',
            status='invalid_arguments',
            error='arguments must be an object.',
        )
    if tool_name == 'execute_institution_tool':
        return DispatchResult(
            success=False,
            tool_name='execute_institution_tool',
            status='invalid_arguments',
            error='Recursive tool execution is not permitted.',
        )

    # Never mutate the caller-provided dict; strip internal-only fields.
    tool_args = {
        key: value for key, value in raw_args.items()
        if not str(key).startswith('_')
    }

    result = await dispatch(
        session=session,
        tool_name=tool_name,
        arguments=tool_args,
        actor_user=actor_user,
        ip=ip,
        user_agent=user_agent,
    )

    if result.status == 'confirmation_required':
        from app.services.institution_tools.dispatcher import (
            create_pending_action, is_confirmation_required,
        )

        if await is_confirmation_required(tool_name):
            pending_result = await create_pending_action(
                tool_name=tool_name,
                arguments=tool_args,
                actor_user=actor_user,
            )
            session.add(pending_result['pending_action'])
            await session.flush()
            await session.commit()
            return DispatchResult(
                success=False,
                tool_name='execute_institution_tool',
                status='confirmation_required',
                error=result.error,
                data={
                    'confirmation_required': True,
                    'tool_name': tool_name,
                    'confirmation_token': pending_result['confirmation_token'],
                    'expires_at': pending_result['expires_at'].isoformat(),
                    'arguments': tool_args,
                },
            )

    return result


# --- get_tool_health ---

async def handle_get_tool_health(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_tools.dispatcher import get_tool_handler
    from app.services.institution_tools.registry import TOOL_REGISTRY

    health = {}
    for name, meta in TOOL_REGISTRY.items():
        health[name] = {
            'enabled': meta.enabled,
            'available': meta.available_to_institution_users,
            'handler_registered': get_tool_handler(name) is not None,
            'read_only': meta.read_only,
            'risk_level': meta.risk_level,
            'confirmation_required': meta.confirmation_required,
        }

    return DispatchResult(
        success=True,
        tool_name='get_tool_health',
        status='completed',
        data={'health': health},
    )


# --- get_provider_health ---

async def handle_get_provider_health(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_llm_service import (
        institution_llm_providers,
        request_institution_llm,
    )

    settings = get_settings()
    providers = institution_llm_providers(settings)
    configured = [p[0] for p in providers]
    if not providers or not settings.institution_ai_enabled:
        return DispatchResult(
            success=True,
            tool_name='get_provider_health',
            status='completed',
            data={
                'provider': configured[0] if configured else 'none',
                'healthy': False,
                'enabled': settings.institution_ai_enabled,
                'configured_providers': configured,
                'probe_performed': False,
                'detail': (
                    'Institution Assistant AI is disabled.'
                    if not settings.institution_ai_enabled
                    else 'No institutional LLM provider is configured.'
                ),
            },
        )

    probe_payload = {
        'temperature': 0.0,
        'max_tokens': 1,
        'messages': [{'role': 'user', 'content': 'ping'}],
    }
    healthy = False
    active_provider = 'none'
    detail = ''
    try:
        content, provider, error = await asyncio.wait_for(
            request_institution_llm(settings, probe_payload), timeout=10.0,
        )
        if content:
            healthy = True
            active_provider = provider or 'unknown'
        else:
            active_provider = configured[0] if configured else 'none'
            detail = 'Provider probe returned no content.'
    except asyncio.TimeoutError:
        active_provider = configured[0] if configured else 'none'
        detail = 'Provider probe timed out.'
    except Exception as exc:
        active_provider = configured[0] if configured else 'none'
        detail = f'Provider probe failed: {type(exc).__name__}.'

    return DispatchResult(
        success=True,
        tool_name='get_provider_health',
        status='completed',
        data={
            'provider': active_provider,
            'healthy': healthy,
            'enabled': settings.institution_ai_enabled,
            'configured_providers': configured,
            'probe_performed': True,
            'detail': detail,
        },
    )


# --- route_llm_provider ---

async def handle_route_llm_provider(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_llm_service import institution_llm_providers

    settings = get_settings()
    providers = institution_llm_providers(settings)
    preferred = (getattr(settings, 'institution_ai_provider', '') or '').strip().lower()
    selected = None
    for provider in providers:
        if provider[0].lower() == preferred:
            selected = provider
            break
    if selected is None and providers:
        selected = providers[0]

    return DispatchResult(
        success=True,
        tool_name='route_llm_provider',
        status='completed',
        data={
            'enabled': settings.institution_ai_enabled,
            'preferred_provider': preferred or 'auto',
            'provider': selected[0] if selected else 'none',
            'model': selected[3] if selected else '',
            'base_url': selected[1] if selected else '',
            'fallback_order': [p[0] for p in providers],
        },
    )


# --- retry_read_tool ---

async def handle_retry_read_tool(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_tools.dispatcher import dispatch
    from app.services.institution_tools.registry import get_tool_metadata

    tool_name = arguments.get('tool_name', '')
    metadata = get_tool_metadata(tool_name)
    if metadata is None:
        return DispatchResult(
            success=False,
            tool_name='retry_read_tool',
            status='invalid_arguments',
            error=f'Tool "{tool_name}" is not registered.',
        )
    if not metadata.read_only:
        return DispatchResult(
            success=False,
            tool_name='retry_read_tool',
            status='invalid_arguments',
            error='retry_read_tool only retries read-only tools.',
        )
    if tool_name == 'retry_read_tool':
        return DispatchResult(
            success=False,
            tool_name='retry_read_tool',
            status='invalid_arguments',
            error='Recursive tool retry is not permitted.',
        )
    raw_args = arguments.get('arguments', {})
    if not isinstance(raw_args, dict):
        return DispatchResult(
            success=False,
            tool_name='retry_read_tool',
            status='invalid_arguments',
            error='arguments must be an object.',
        )
    tool_args = {
        key: value for key, value in raw_args.items()
        if not str(key).startswith('_')
    }

    return await dispatch(
        session=session,
        tool_name=tool_name,
        arguments=tool_args,
        actor_user=actor_user,
        ip=ip,
        user_agent=user_agent,
    )


# --- get_request_trace ---

async def handle_get_request_trace(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.core.request_context import request_id_context
    from app.services.institution_agent.runtime import get_trace_id

    trace_id = get_trace_id()
    request_id = request_id_context.get()
    return DispatchResult(
        success=True,
        tool_name='get_request_trace',
        status='completed',
        data={
            'trace_id': trace_id,
            'request_id': request_id,
            'trace_available': bool(trace_id),
        },
    )


# --- get_rate_limit_status ---

async def handle_get_rate_limit_status(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    settings = get_settings()
    return DispatchResult(
        success=True,
        tool_name='get_rate_limit_status',
        status='completed',
        data={
            'rate_limit': {
                'assistant_per_minute': settings.rate_limit_assistant_per_minute,
                'commands_per_minute': settings.rate_limit_commands_per_minute,
                'ocr_per_minute': settings.rate_limit_ocr_per_minute,
            },
        },
    )


# --- get_queue_status ---

async def handle_get_queue_status(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.core.redis_config import redis_health_check

    settings = get_settings()
    redis_configured = bool((settings.redis_url or '').strip())
    redis_reachable = False
    try:
        health = await asyncio.wait_for(redis_health_check(), timeout=5.0)
        redis_reachable = bool(health.get('ping'))
    except Exception:
        redis_reachable = False

    celery_configured = redis_configured
    eager = bool(settings.celery_task_always_eager)
    return DispatchResult(
        success=True,
        tool_name='get_queue_status',
        status='completed',
        data={
            'queue': {
                'celery_configured': celery_configured,
                'celery_task_always_eager': eager,
                'background_tasks_enabled': celery_configured and not eager,
                'redis_configured': redis_configured,
                'redis_reachable': redis_reachable,
            },
        },
    )


# --- get_system_status ---

async def handle_get_system_status(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    settings = get_settings()
    return DispatchResult(
        success=True,
        tool_name='get_system_status',
        status='completed',
        data={
            'status': {
                'app_env': settings.app_env,
                'institution_ai_enabled': settings.institution_ai_enabled,
                'database_configured': bool(settings.database_url),
                'redis_configured': bool(settings.redis_url),
                'celery_task_always_eager': settings.celery_task_always_eager,
            },
        },
    )


# --- get_cost_usage ---

async def handle_get_cost_usage(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_llm_service import institution_llm_providers

    settings = get_settings()
    providers = [p[0] for p in institution_llm_providers(settings)]
    return DispatchResult(
        success=True,
        tool_name='get_cost_usage',
        status='completed',
        data={
            'cost': {
                'tracking_available': False,
                'estimated_monthly_cost_usd': None,
                'llm_providers_configured': providers,
                'enabled': settings.institution_ai_enabled,
                'detail': (
                    'No LLM token/billing meter is configured in this deployment; '
                    'cost figures cannot be reported.'
                ),
            },
        },
    )


# --- get_tool_metrics ---

async def handle_get_tool_metrics(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.audit_log import AuditLog
    from app.services.institution_tools.registry import TOOL_REGISTRY

    categories: dict[str, int] = {}
    enabled = 0
    read_only = 0
    for meta in TOOL_REGISTRY.values():
        categories[meta.category] = categories.get(meta.category, 0) + 1
        if meta.enabled:
            enabled += 1
        if meta.read_only:
            read_only += 1

    executed = await session.scalar(
        select(func.count(AuditLog.id)).where(
            AuditLog.action == 'TOOL_EXECUTED',
            AuditLog.institution_id == actor_user.institution_id,
        )
    )

    return DispatchResult(
        success=True,
        tool_name='get_tool_metrics',
        status='completed',
        data={
            'metrics': {
                'total_tools_registered': len(TOOL_REGISTRY),
                'enabled_tools': enabled,
                'read_only_tools': read_only,
                'state_changing_tools': len(TOOL_REGISTRY) - read_only,
                'categories': categories,
                'institution_tool_executions': executed or 0,
            },
        },
    )


# --- get_safety_metrics ---

async def handle_get_safety_metrics(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.audit_log import AuditLog

    async def _count(action: str) -> int:
        value = await session.scalar(
            select(func.count(AuditLog.id)).where(
                AuditLog.action == action,
                AuditLog.institution_id == actor_user.institution_id,
            )
        )
        return int(value or 0)

    injections = await _count('PROMPT_INJECTION_DETECTED')
    redactions = await _count('SENSITIVE_DATA_REDACTED')
    rejected = (
        await _count('TOOL_REJECTED')
        + await _count('TOOL_UNAUTHORIZED')
    )
    executions = await _count('TOOL_EXECUTED')

    return DispatchResult(
        success=True,
        tool_name='get_safety_metrics',
        status='completed',
        data={
            'safety': {
                'prompt_injection_detections': injections,
                'sensitive_data_redactions': redactions,
                'unauthorized_attempts': rejected,
                'tool_executions_audited': executions,
                'source': 'audit_logs',
            },
        },
    )


# --- get_user_feedback ---

async def handle_get_user_feedback(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.agent_memory_service import list_feedback

    feedback = await list_feedback(session, actor_user.id)
    return DispatchResult(
        success=True,
        tool_name='get_user_feedback',
        status='completed',
        data={
            'feedback': [
                {
                    'id': f.id,
                    'command_id': f.command_id,
                    'rating': f.rating,
                    'comment': f.comment,
                    'created_at': f.created_at.isoformat() if f.created_at else None,
                }
                for f in feedback
            ],
        },
    )


# --- submit_user_feedback ---

async def handle_submit_user_feedback(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.core.exceptions import NotFound
    from app.services.agent_memory_service import add_feedback

    rating = arguments.get('rating', '')
    comment = arguments.get('comment')
    command_id_raw = arguments.get('command_id')

    if rating not in ('helpful', 'not_helpful'):
        return DispatchResult(
            success=False,
            tool_name='submit_user_feedback',
            status='invalid_arguments',
            error='rating must be "helpful" or "not_helpful".',
        )

    try:
        if isinstance(command_id_raw, bool):
            raise ValueError
        command_id = int(command_id_raw)
    except (TypeError, ValueError):
        return DispatchResult(
            success=False,
            tool_name='submit_user_feedback',
            status='invalid_arguments',
            error='command_id must be an integer.',
        )

    try:
        row = await add_feedback(
            session=session,
            user_id=actor_user.id,
            command_id=command_id,
            rating=rating,
            comment=comment,
            ip=ip,
        )
    except NotFound:
        return DispatchResult(
            success=False,
            tool_name='submit_user_feedback',
            status='not_found',
            error='Command not found or not owned by the current user.',
        )

    return DispatchResult(
        success=True,
        tool_name='submit_user_feedback',
        status='completed',
        data={
            'success': True,
            'feedback_id': row.id,
            'command_id': command_id,
            'rating': rating,
        },
    )


# Register all Category F handlers
register_tool_handler('execute_institution_tool', handle_execute_institution_tool)
register_tool_handler('get_tool_health', handle_get_tool_health)
register_tool_handler('get_provider_health', handle_get_provider_health)
register_tool_handler('route_llm_provider', handle_route_llm_provider)
register_tool_handler('retry_read_tool', handle_retry_read_tool)
register_tool_handler('get_request_trace', handle_get_request_trace)
register_tool_handler('get_rate_limit_status', handle_get_rate_limit_status)
register_tool_handler('get_queue_status', handle_get_queue_status)
register_tool_handler('get_system_status', handle_get_system_status)
register_tool_handler('get_cost_usage', handle_get_cost_usage)
register_tool_handler('get_tool_metrics', handle_get_tool_metrics)
register_tool_handler('get_safety_metrics', handle_get_safety_metrics)
register_tool_handler('get_user_feedback', handle_get_user_feedback)
register_tool_handler('submit_user_feedback', handle_submit_user_feedback)
