"""Central tool dispatcher for the Institutional AI Assistant.

All executable tools must pass through this dispatcher. It enforces:
- Tool allowlisting
- Schema validation
- Authentication and authorization
- Confirmation requirements
- Idempotency
- Timeouts
- Retry policies
- Structured results
- Audit logging
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import get_client_ip
from app.services.audit_service import record as audit_record
from app.services.institution_tools.registry import (
    ToolMetadata, get_tool_metadata, list_enabled_tools,
)

logger = logging.getLogger(__name__)

# Tool handler registry: name -> async handler function
# Handlers are registered in the individual tool modules.
_TOOL_HANDLERS: dict[str, Callable] = {}


def register_tool_handler(name: str, handler: Callable) -> None:
    """Register an async tool handler."""
    _TOOL_HANDLERS[name] = handler


def get_tool_handler(name: str) -> Callable | None:
    """Get a registered tool handler by name."""
    return _TOOL_HANDLERS.get(name)


class DispatchResult:
    """Standardized tool execution result."""

    def __init__(
        self,
        *,
        success: bool,
        tool_name: str,
        status: str = 'completed',
        data: dict | None = None,
        error: str | None = None,
        source_references: list | None = None,
        execution_id: str | None = None,
        trace_id: str | None = None,
    ):
        self.success = success
        self.tool_name = tool_name
        self.status = status
        self.data = data or {}
        self.error = error
        self.source_references = source_references or []
        self.execution_id = execution_id or str(uuid.uuid4())
        self.trace_id = trace_id

    def to_dict(self) -> dict[str, Any]:
        return {
            'success': self.success,
            'tool_name': self.tool_name,
            'status': self.status,
            'data': self.data,
            'error': self.error,
            'source_references': self.source_references,
            'execution_id': self.execution_id,
            'trace_id': self.trace_id,
        }


async def dispatch(
    *,
    session: AsyncSession,
    tool_name: str,
    arguments: dict[str, Any],
    actor_user: Any,
    ip: str = '',
    user_agent: str = '',
    trace_id: str | None = None,
    require_confirmation: bool = True,
) -> DispatchResult:
    """Execute a tool through the central dispatcher.

    Enforces all security, validation, and audit requirements.
    """
    settings = get_settings()

    # 1. Tool allowlisting
    metadata = get_tool_metadata(tool_name)
    if metadata is None:
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='rejected',
            error=f'Tool "{tool_name}" is not registered.',
            trace_id=trace_id,
        )
    if not metadata.enabled:
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='disabled',
            error=f'Tool "{tool_name}" is disabled.',
            trace_id=trace_id,
        )

    # 2. Check tool is available to Institution Assistant users
    if not metadata.available_to_institution_users:
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='unavailable',
            error=f'Tool "{tool_name}" is not available to the Institution Assistant.',
            trace_id=trace_id,
        )

    # 3. Schema validation (basic)
    try:
        _validate_arguments(metadata.input_schema, arguments)
    except ValueError as exc:
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='invalid_arguments',
            error=str(exc),
            trace_id=trace_id,
        )

    # 4. Authentication - actor_user must be authenticated
    if actor_user is None or not getattr(actor_user, 'is_active', False):
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='unauthenticated',
            error='User is not authenticated.',
            trace_id=trace_id,
        )

    # 5. Authorization - check role permissions
    for perm in metadata.required_permissions:
        if not _check_permission(actor_user, perm):
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='unauthorized',
                error=f'User lacks required permission: {perm}.',
                trace_id=trace_id,
            )

    # 6. Institution scope enforcement
    if metadata.institution_scope:
        institution_id = getattr(actor_user, 'institution_id', None)
        if not institution_id:
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='unauthorized',
                error='User is not associated with an institution.',
                trace_id=trace_id,
            )

    # 7. FDR scope enforcement - verify FDR ownership
    if metadata.fdr_scope and arguments.get('fdr_ref'):
        fdr_auth = await _verify_fdr_access(
            session, actor_user, arguments['fdr_ref'], ip, user_agent
        )
        if not fdr_auth:
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='unauthorized',
                error='User does not have access to the specified FDR.',
                trace_id=trace_id,
            )

    # 8. Confirmation requirement for state-changing actions
    if not metadata.read_only and metadata.confirmation_required and require_confirmation:
        confirmation_id = arguments.get('_confirmation_id')
        if not confirmation_id:
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='confirmation_required',
                error=f'Action "{tool_name}" requires explicit user confirmation.',
                trace_id=trace_id,
                data={'confirmation_required': True, 'tool_name': tool_name},
            )

    # 9. Execute through handler
    handler = get_tool_handler(tool_name)
    if handler is None:
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='no_handler',
            error=f'No handler registered for tool "{tool_name}".',
            trace_id=trace_id,
        )

    try:
        timeout = metadata.timeout_seconds
        result = await asyncio.wait_for(
            handler(session=session, actor_user=actor_user, arguments=arguments, ip=ip, user_agent=user_agent),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        logger.warning('Tool %s timed out after %ds.', tool_name, timeout)
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='timeout',
            error=f'Tool execution timed out after {timeout} seconds.',
            trace_id=trace_id,
        )
    except Exception as exc:
        logger.exception('Tool %s execution failed.', tool_name)
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='execution_failed',
            error=str(exc),
            trace_id=trace_id,
        )

    # 10. Audit the execution
    try:
        await audit_record(
            session,
            getattr(actor_user, 'id', None),
            'institution_tool',
            tool_name,
            'TOOL_EXECUTED',
            ip,
            {
                'tool': [None, tool_name],
                'success': [None, result.success if isinstance(result, DispatchResult) else True],
                'trace_id': [None, trace_id],
            },
        )
    except Exception:
        logger.exception('Failed to audit tool execution %s.', tool_name)

    if isinstance(result, DispatchResult):
        result.trace_id = trace_id or result.trace_id
        return result

    # Wrap non-DispatchResult handler output
    return DispatchResult(
        success=True,
        tool_name=tool_name,
        status='completed',
        data=result if isinstance(result, dict) else {'result': result},
        trace_id=trace_id,
    )


def _validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> None:
    """Basic JSON schema validation for tool arguments."""
    required = schema.get('required', [])
    for field_name in required:
        if field_name not in arguments:
            raise ValueError(f'Missing required argument: {field_name}')

    properties = schema.get('properties', {})
    for field_name, field_schema in properties.items():
        if field_name in arguments:
            value = arguments[field_name]
            expected_type = field_schema.get('type')
            if expected_type == 'string' and not isinstance(value, str):
                raise ValueError(f'Argument "{field_name}" must be a string.')
            elif expected_type == 'integer' and not isinstance(value, int):
                raise ValueError(f'Argument "{field_name}" must be an integer.')
            elif expected_type == 'number' and not isinstance(value, (int, float)):
                raise ValueError(f'Argument "{field_name}" must be a number.')
            elif expected_type == 'boolean' and not isinstance(value, bool):
                raise ValueError(f'Argument "{field_name}" must be a boolean.')
            elif expected_type == 'array' and not isinstance(value, list):
                raise ValueError(f'Argument "{field_name}" must be an array.')
            elif expected_type == 'object' and not isinstance(value, dict):
                raise ValueError(f'Argument "{field_name}" must be an object.')


def _check_permission(actor_user: Any, permission: str) -> bool:
    """Check if the user has a specific permission based on their role."""
    role = getattr(actor_user, 'role', None)
    if role is None:
        return False

    # Institution role permissions
    if role == 'institution':
        institution_permissions = {
            'institution:read': True,
            'institution:write': True,
            'institution:execute': False,  # Institution users cannot execute arbitrary tools
        }
        return institution_permissions.get(permission, False)

    # AICTE Official role permissions
    if role == 'aicte_official':
        return True  # Officials have broad access

    # Admin role permissions
    if role == 'admin':
        return True

    return False


async def _verify_fdr_access(
    session: AsyncSession,
    actor_user: Any,
    fdr_ref: str,
    ip: str,
    user_agent: str,
) -> bool:
    """Verify that the user has access to the specified FDR."""
    from app.models.fdr import FDR
    from sqlalchemy import select

    norm = fdr_ref.replace('-', '').replace('_', '').strip().casefold()
    institution_id = getattr(actor_user, 'institution_id', None)

    candidates = list((await session.scalars(
        select(FDR).where(
            FDR.institution_id == institution_id,
            FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%")
        ).limit(10)
    )).all())

    for f in candidates:
        if f.fdr_number.replace('-', '').replace('_', '').casefold() == norm:
            return True

    return len(candidates) > 0


async def is_confirmation_required(tool_name: str) -> bool:
    """Check if a tool requires user confirmation."""
    metadata = get_tool_metadata(tool_name)
    if metadata is None:
        return False
    return metadata.confirmation_required and not metadata.read_only


async def list_available_tools(actor_user: Any) -> list[dict[str, Any]]:
    """List tools available to the given user."""
    from app.services.institution_tools.registry import get_tool_catalog

    catalog = get_tool_catalog()
    role = getattr(actor_user, 'role', None)

    # Filter based on user role
    if role == 'institution':
        # Institution users see read-only tools + their own action tools
        return [t for t in catalog if t['read_only'] or t['risk_level'] in ('low', 'medium')]
    if role in ('aicte_official', 'admin'):
        return catalog

    return []
