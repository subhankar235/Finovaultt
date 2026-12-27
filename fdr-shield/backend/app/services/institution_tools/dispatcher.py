"""Central tool dispatcher for the Institutional AI Assistant.

All executable tools must pass through this dispatcher. It enforces:
- Tool allowlisting
- Schema validation
- Authentication and authorization
- Confirmation requirements (PostgreSQL-backed pending actions)
- Idempotency (PostgreSQL-backed, survives restarts and multiple instances)
- Timeouts
- Retry policies
- Structured results
- Audit logging (fail-closed for state-changing tools)
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Callable

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import get_client_ip
from app.models.institution_tool_idempotency import (
    InstitutionToolIdempotency,
    InstitutionToolPendingAction,
)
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


IDEMPOTENCY_TTL_MINUTES = 60
CONFIRMATION_TTL_MINUTES = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _is_expired(expires_at: Any) -> bool:
    """Compare a possibly timezone-naive DB timestamp with current UTC time."""
    if not expires_at:
        return False
    if isinstance(expires_at, str):
        try:
            expires_at = datetime.fromisoformat(expires_at)
        except ValueError:
            return True
    if getattr(expires_at, 'tzinfo', None) is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at < _now()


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


async def _audit_tool_denial(
    session: AsyncSession,
    actor_user: Any,
    tool_name: str,
    action: str,
    ip: str,
    trace_id: str | None,
    *,
    reason: str,
) -> None:
    """Persist a security audit record for a denied tool execution attempt."""
    try:
        actor_id = getattr(actor_user, 'id', None)
        await audit_record(
            session,
            actor_id if isinstance(actor_id, int) else None,
            'user',
            actor_id if isinstance(actor_id, int) else 0,
            action,
            ip,
            {
                'tool': [None, tool_name],
                'reason': [None, reason],
                'trace_id': [None, trace_id],
            },
            institution_id=getattr(actor_user, 'institution_id', None),
        )
    except Exception:
        logger.warning('Failed to audit tool denial for %s.', tool_name, exc_info=True)


def _fingerprint_request(tool_name: str, arguments: dict[str, Any]) -> str:
    """Compute a stable fingerprint for a tool request (excluding internal
    idempotency/confirmation fields)."""
    import hashlib
    import json
    safe = {k: v for k, v in arguments.items()
            if not k.startswith('_')}
    canonical = json.dumps(
        {'tool': tool_name, 'args': safe},
        sort_keys=True, separators=(',', ':'),
    )
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:64]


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
    user_id = str(getattr(actor_user, 'id', 'unknown')) if actor_user else 'unknown'
    institution_id = getattr(actor_user, 'institution_id', None)

    # --- Idempotency check (PostgreSQL-backed) ---
    idempotency_key = arguments.get('_idempotency_key')
    if idempotency_key:
        fingerprint = _fingerprint_request(tool_name, arguments)
        # Try to claim the idempotency row atomically
        existing = (await session.scalars(
            select(InstitutionToolIdempotency).where(
                InstitutionToolIdempotency.idempotency_key == idempotency_key
            ).with_for_update(nowait=True)
        )).first()
        if existing:
            if (existing.user_id == int(user_id) if user_id.isdigit() else False) \
               and existing.tool_name == tool_name \
               and existing.request_fingerprint == fingerprint:
                # Same key, same user, same tool, same request: return cached
                logger.info('Idempotent replay for key %s, tool %s',
                            idempotency_key[:8], tool_name)
                return DispatchResult(
                    success=existing.execution_status == 'completed',
                    tool_name=tool_name,
                    status=existing.execution_status,
                    data=existing.result_reference or {},
                    error=existing.error_code,
                    execution_id=existing.idempotency_key,
                    trace_id=trace_id,
                )
            # Same key but different tool/user/request: conflict
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='conflict',
                error='Idempotency key already used for a different operation.',
                trace_id=trace_id,
            )
        # No existing row: insert a pending idempotency record
        session.add(InstitutionToolIdempotency(
            idempotency_key=idempotency_key,
            user_id=int(user_id) if user_id.isdigit() else 0,
            institution_id=institution_id,
            tool_name=tool_name,
            request_fingerprint=fingerprint,
            execution_status='pending',
            expires_at=_now() + timedelta(minutes=IDEMPOTENCY_TTL_MINUTES),
        ))
        await session.flush()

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
            await _audit_tool_denial(
                session, actor_user, tool_name, 'TOOL_UNAUTHORIZED', ip,
                trace_id, reason=f'missing_permission:{perm}',
            )
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='unauthorized',
                error=f'User lacks required permission: {perm}.',
                trace_id=trace_id,
            )

    # 6. Institution scope enforcement
    if metadata.institution_scope:
        if not institution_id:
            await _audit_tool_denial(
                session, actor_user, tool_name, 'TOOL_UNAUTHORIZED', ip,
                trace_id, reason='missing_institution_scope',
            )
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
            await _audit_tool_denial(
                session, actor_user, tool_name, 'TOOL_UNAUTHORIZED', ip,
                trace_id, reason='fdr_not_authorized',
            )
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='unauthorized',
                error='User does not have access to the specified FDR.',
                trace_id=trace_id,
            )

    # 8. Confirmation requirement for state-changing actions (PostgreSQL-backed)
    if not metadata.read_only and metadata.confirmation_required and require_confirmation:
        confirmation_id = arguments.get('_confirmation_id')
        if not confirmation_id:
            # Update idempotency record to reflect confirmation-required state
            if idempotency_key:
                await session.execute(
                    update(InstitutionToolIdempotency)
                    .where(InstitutionToolIdempotency.idempotency_key == idempotency_key)
                    .values(execution_status='confirmation_required',
                            updated_at=_now())
                )
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='confirmation_required',
                error=f'Action "{tool_name}" requires explicit user confirmation.',
                trace_id=trace_id,
                data={'confirmation_required': True, 'tool_name': tool_name},
            )
        # Validate confirmation token against pending actions (PostgreSQL)
        pending = (await session.scalars(
            select(InstitutionToolPendingAction).where(
                InstitutionToolPendingAction.confirmation_token == confirmation_id
            ).with_for_update(nowait=True)
        )).first()
        if not pending:
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='confirmation_invalid',
                error='Confirmation token not found or expired.',
                trace_id=trace_id,
            )
        if pending.status != 'pending':
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='confirmation_consumed',
                error='Confirmation token has already been used.',
                trace_id=trace_id,
            )
        if pending.user_id != int(user_id) if user_id.isdigit() else False:
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='confirmation_unauthorized',
                error='Confirmation token belongs to a different user.',
                trace_id=trace_id,
            )
        if pending.tool_name != tool_name:
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='confirmation_mismatch',
                error='Confirmation token does not match the requested tool.',
                trace_id=trace_id,
            )
        if pending.institution_id != institution_id:
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='confirmation_unauthorized',
                error='Confirmation token belongs to a different institution.',
                trace_id=trace_id,
            )
        if _is_expired(pending.expires_at):
            return DispatchResult(
                success=False,
                tool_name=tool_name,
                status='confirmation_expired',
                error='Confirmation token has expired.',
                trace_id=trace_id,
            )
        # Mark confirmation as consumed
        pending.status = 'consumed'
        pending.consumed_at = _now()
        await session.flush()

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
        if idempotency_key:
            await session.execute(
                update(InstitutionToolIdempotency)
                .where(InstitutionToolIdempotency.idempotency_key == idempotency_key)
                .values(execution_status='timeout', error_code='timeout',
                        updated_at=_now())
            )
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='timeout',
            error=f'Tool execution timed out after {timeout} seconds.',
            trace_id=trace_id,
        )
    except Exception as exc:
        logger.exception('Tool %s execution failed.', tool_name)
        if idempotency_key:
            await session.execute(
                update(InstitutionToolIdempotency)
                .where(InstitutionToolIdempotency.idempotency_key == idempotency_key)
                .values(execution_status='failed', error_code=str(exc)[:160],
                        updated_at=_now())
            )
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='execution_failed',
            error=str(exc),
            trace_id=trace_id,
        )

    # 10. Audit the execution (fail closed for state-changing tools)
    audit_success = False
    try:
        actor_id = getattr(actor_user, 'id', None)
        await audit_record(
            session,
            actor_id,
            'user',
            int(actor_id) if str(actor_id).isdigit() else 0,
            'TOOL_EXECUTED',
            ip,
            {
                'tool': [None, tool_name],
                'success': [None, result.success if isinstance(result, DispatchResult) else True],
                'trace_id': [None, trace_id],
            },
            institution_id=getattr(actor_user, 'institution_id', None),
        )
        audit_success = True
    except Exception:
        logger.exception('Failed to audit tool execution %s.', tool_name)
        audit_success = False

    # If this is a state-changing tool and audit persistence failed, fail closed
    if not metadata.read_only and not audit_success:
        logger.error('Audit persistence failed for state-changing tool %s; failing closed.', tool_name)
        if idempotency_key:
            await session.execute(
                update(InstitutionToolIdempotency)
                .where(InstitutionToolIdempotency.idempotency_key == idempotency_key)
                .values(execution_status='audit_failed', error_code='audit_failed',
                        updated_at=_now())
            )
        return DispatchResult(
            success=False,
            tool_name=tool_name,
            status='audit_failed',
            error='Internal audit record could not be persisted.',
            trace_id=trace_id,
        )

    if isinstance(result, DispatchResult):
        result.trace_id = trace_id or result.trace_id
        result_dict = result.to_dict()
    else:
        result_dict = DispatchResult(
            success=True,
            tool_name=tool_name,
            status='completed',
            data=result if isinstance(result, dict) else {'result': result},
            trace_id=trace_id,
        ).to_dict()

    # Update idempotency record with result
    if idempotency_key:
        await session.execute(
            update(InstitutionToolIdempotency)
            .where(InstitutionToolIdempotency.idempotency_key == idempotency_key)
            .values(
                execution_status='completed' if result_dict.get('success') else 'failed',
                result_reference=result_dict,
                error_code=result_dict.get('error'),
                updated_at=_now(),
            )
        )

    return DispatchResult(
        success=result_dict.get('success', False),
        tool_name=tool_name,
        status=result_dict.get('status', 'completed'),
        data=result_dict.get('data', {}),
        error=result_dict.get('error'),
        source_references=result_dict.get('source_references', []),
        execution_id=result_dict.get('execution_id'),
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
            elif expected_type == 'integer' and (
                not isinstance(value, int) or isinstance(value, bool)
            ):
                raise ValueError(f'Argument "{field_name}" must be an integer.')
            elif expected_type == 'number' and (
                not isinstance(value, (int, float)) or isinstance(value, bool)
            ):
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


def is_tool_allowed_for_actor(actor_user: Any, metadata: ToolMetadata) -> bool:
    """Return whether the authenticated actor satisfies a tool's permissions."""
    if actor_user is None or not getattr(actor_user, 'is_active', False):
        return False
    return all(_check_permission(actor_user, perm) for perm in metadata.required_permissions)


async def _verify_fdr_access(
    session: AsyncSession,
    actor_user: Any,
    fdr_ref: str,
    ip: str,
    user_agent: str,
) -> bool:
    """Verify that the user has access to the specified FDR.

    Only an exact normalized FDR number match within the caller's institution
    is accepted; partial/ambiguous matches are never treated as authorized.
    """
    from app.models.fdr import FDR
    from sqlalchemy import select as _select

    if not isinstance(fdr_ref, str) or not fdr_ref.strip():
        return False
    norm = fdr_ref.replace('-', '').replace('_', '').strip().casefold()
    institution_id = getattr(actor_user, 'institution_id', None)
    if not institution_id:
        return False

    candidates = list((await session.scalars(
        _select(FDR).where(
            FDR.institution_id == institution_id,
            FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%")
        ).limit(10)
    )).all())

    for f in candidates:
        if f.fdr_number.replace('-', '').replace('_', '').casefold() == norm:
            return True

    return False


async def is_confirmation_required(tool_name: str) -> bool:
    """Check if a tool requires user confirmation."""
    metadata = get_tool_metadata(tool_name)
    if metadata is None:
        return False
    return metadata.confirmation_required and not metadata.read_only


async def create_pending_action(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    actor_user: Any,
) -> dict[str, Any]:
    """Create a pending confirmation action and return its token."""
    token = str(uuid.uuid4())
    user_id = str(getattr(actor_user, 'id', 'unknown'))
    institution_id = getattr(actor_user, 'institution_id', None)
    now = _now()
    session = None
    # We need a session to persist. The caller (tool_execution_agent) has one.
    # Create a lightweight record that will be flushed by the caller's session.
    # We return the token and let the caller persist via the same session.
    return {
        'confirmation_token': token,
        'tool_name': tool_name,
        'expires_at': now + timedelta(minutes=CONFIRMATION_TTL_MINUTES),
        'pending_action': InstitutionToolPendingAction(
            confirmation_token=token,
            user_id=int(user_id) if user_id.isdigit() else 0,
            institution_id=institution_id,
            tool_name=tool_name,
            arguments=arguments,
            status='pending',
            expires_at=now + timedelta(minutes=CONFIRMATION_TTL_MINUTES),
        ),
    }


async def list_available_tools(actor_user: Any) -> list[dict[str, Any]]:
    """List enabled tools the given user is actually permitted to execute."""
    from app.services.institution_tools.registry import (
        TOOL_REGISTRY, get_tool_catalog,
    )

    if actor_user is None or not getattr(actor_user, 'is_active', False):
        return []

    catalog = get_tool_catalog()
    allowed: list[dict[str, Any]] = []
    for tool in catalog:
        meta = TOOL_REGISTRY.get(tool['name'])
        if meta is None or not meta.enabled or not meta.available_to_institution_users:
            continue
        if not is_tool_allowed_for_actor(actor_user, meta):
            continue
        if meta.institution_scope and not getattr(actor_user, 'institution_id', None):
            continue
        allowed.append(tool)
    return allowed
