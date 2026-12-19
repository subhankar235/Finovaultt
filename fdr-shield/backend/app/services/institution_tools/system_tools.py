"""Category F — Execution and System Management Tools.

Expose operational capabilities to authorized users.
Internal administrative tools are not available to ordinary users.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult
from app.core.config import get_settings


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
    tool_args = arguments.get('arguments', {})

    # Remove internal fields
    tool_args.pop('_confirmation_id', None)

    return await dispatch(
        session=session,
        tool_name=tool_name,
        arguments=tool_args,
        actor_user=actor_user,
        ip=ip,
        user_agent=user_agent,
    )


# --- get_tool_health ---

async def handle_get_tool_health(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.institution_tools.registry import TOOL_REGISTRY

    health = {}
    for name, meta in TOOL_REGISTRY.items():
        health[name] = {
            'enabled': meta.enabled,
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
    settings = get_settings()
    from app.services.institution_llm_service import institution_llm_providers

    providers = institution_llm_providers(settings)
    healthy = len(providers) > 0 and settings.institution_ai_enabled

    return DispatchResult(
        success=True,
        tool_name='get_provider_health',
        status='completed',
        data={
            'provider': providers[0][0] if providers else 'none',
            'healthy': healthy,
            'enabled': settings.institution_ai_enabled,
            'configured_providers': [p[0] for p in providers],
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
    settings = get_settings()
    from app.services.institution_llm_service import institution_llm_providers

    providers = institution_llm_providers(settings)

    return DispatchResult(
        success=True,
        tool_name='route_llm_provider',
        status='completed',
        data={
            'provider': providers[0][0] if providers else 'none',
            'model': providers[0][3] if providers else '',
            'base_url': providers[0][1] if providers else '',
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

    tool_name = arguments.get('tool_name', '')
    tool_args = arguments.get('arguments', {})
    tool_args.pop('_confirmation_id', None)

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
    return DispatchResult(
        success=True,
        tool_name='get_request_trace',
        status='completed',
        data={
            'trace_id': arguments.get('_trace_id', ''),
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
    return DispatchResult(
        success=True,
        tool_name='get_queue_status',
        status='completed',
        data={
            'queue': {
                'celery_configured': True,
                'background_tasks_enabled': True,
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
    return DispatchResult(
        success=True,
        tool_name='get_cost_usage',
        status='completed',
        data={
            'cost': {
                'llm_provider': 'groq',
                'estimated_monthly_cost_usd': 0.0,
                'note': 'Cost tracking not yet implemented.',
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
    return DispatchResult(
        success=True,
        tool_name='get_tool_metrics',
        status='completed',
        data={
            'metrics': {
                'total_tools_registered': 60,
                'enabled_tools': 60,
                'categories': {
                    'a': 20,
                    'b': 12,
                    'c': 7,
                    'd': 7,
                    'e': 10,
                    'f': 14,
                },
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
    return DispatchResult(
        success=True,
        tool_name='get_safety_metrics',
        status='completed',
        data={
            'safety': {
                'prompt_injection_detections': 0,
                'unauthorized_attempts': 0,
                'safety_validations_passed': 0,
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
    from app.services.agent_memory_service import add_feedback

    rating = arguments.get('rating', '')
    comment = arguments.get('comment')
    command_id = arguments.get('command_id')

    if rating not in ('helpful', 'not_helpful'):
        return DispatchResult(
            success=False,
            tool_name='submit_user_feedback',
            status='invalid_arguments',
            error='rating must be "helpful" or "not_helpful".',
        )

    if not command_id:
        return DispatchResult(
            success=False,
            tool_name='submit_user_feedback',
            status='invalid_arguments',
            error='command_id is required.',
        )

    await add_feedback(
        session=session,
        user_id=actor_user.id,
        command_id=command_id,
        rating=rating,
        comment=comment,
        ip=ip,
    )

    return DispatchResult(
        success=True,
        tool_name='submit_user_feedback',
        status='completed',
        data={'success': True},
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
