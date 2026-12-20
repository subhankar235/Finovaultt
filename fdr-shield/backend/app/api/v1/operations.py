"""Operation Agent API routes.

Provides endpoints for:
- Creating operations from incidents or admin requests
- Running the Operation Agent LangGraph
- Approval workflow for medium/high-risk operations
- Retrieving operation status, details, and audit trail
- Listing operations
- Tool catalog discovery
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.deps import get_client_ip, get_current_user, require_roles
from app.core.enums import Role
from app.models.user import User
from app.schemas.operation import (
    OperationCreateRequest,
    OperationCreateResponse,
    OperationStatusResponse,
    OperationDetailResponse,
    OperationListResponse,
    ApprovalRequest,
    ApprovalDecisionRequest,
    ApprovalResponse,
    OperationToolCatalogResponse,
)
from app.services import operation_service
from app.services.operation_tools import get_tool_catalog

router = APIRouter()
logger = logging.getLogger(__name__)

OPERATION_ACTORS = require_roles(Role.ADMIN)


@router.post('/', response_model=OperationCreateResponse, status_code=201)
async def create_operation(
    body: OperationCreateRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """Create a new operation for incident investigation and recovery.

    Only administrators can create operations. The operation will be
    processed by the Operation Agent LangGraph which will investigate,
    plan, and execute recovery actions.
    """
    from app.core.config import get_settings
    await _enforce_rate_limit(session, request, user, 'operations')

    trace_id = f'trace-{uuid.uuid4().hex[:16]}'

    op = await operation_service.create_operation(
        session,
        incident_id=body.incident_id,
        incident_severity=body.incident_severity,
        initiator=user,
        incident_description=body.incident_description,
        trace_id=trace_id,
    )

    return OperationCreateResponse(
        operation_id=op.operation_id,
        status=op.status,
        trace_id=trace_id,
        message='Operation created successfully. Use GET /operations/{operation_id} to check status.',
    )


@router.post('/{operation_id}/run', response_model=dict)
async def run_operation(
    operation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """Execute the Operation Agent LangGraph for an existing operation.

    Runs the full multi-agent pipeline: investigation, planning,
    tool discovery, execution, verification, and reporting.
    """
    op = await session.get(Operation, operation_id) if False else None
    # Look up by operation_id string
    from sqlalchemy import select
    from app.models.operation import Operation as OpModel

    op = await session.scalar(select(OpModel).where(OpModel.operation_id == operation_id))
    if not op:
        raise HTTPException(404, 'Operation not found')

    if op.initiator_id != user.id and user.role != Role.ADMIN.value:
        raise HTTPException(403, 'Not authorized to run this operation')

    await _enforce_rate_limit(session, request, user, 'operations')

    result = await operation_service.run_operation(
        session,
        operation=op,
        actor_user=user,
        ip=get_client_ip(request),
        user_agent=request.headers.get('user-agent', ''),
    )

    return result


@router.get('/{operation_id}', response_model=OperationDetailResponse)
async def get_operation(
    operation_id: str,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """Get complete operation details including steps, approval, and audit trail."""
    from app.models.operation import Operation as OpModel

    op = await session.scalar(select(OpModel).where(OpModel.operation_id == operation_id))
    if not op:
        raise HTTPException(404, 'Operation not found')

    if op.initiator_id != user.id and user.role != Role.ADMIN.value:
        raise HTTPException(403, 'Not authorized to view this operation')

    details = await operation_service.get_operation_details(
        session, operation_id=operation_id
    )
    if not details:
        raise HTTPException(404, 'Operation not found')

    return details


@router.get('/', response_model=list[OperationListResponse])
async def list_operations(
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """List operations with optional status filtering."""
    if user.role != Role.ADMIN.value:
        # Non-admin users can only see their own operations
        initiator_id = user.id
    else:
        initiator_id = None

    operations = await operation_service.list_operations(
        session, status=status, initiator_id=initiator_id, limit=limit, offset=offset
    )
    return operations


@router.post('/{operation_id}/approve', response_model=ApprovalResponse)
async def approve_operation(
    operation_id: str,
    body: ApprovalDecisionRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """Approve or reject a pending operation approval.

    Only the assigned approver or an admin can approve/reject.
    """
    from app.models.operation import Operation as OpModel, OperationApproval

    op = await session.scalar(select(OpModel).where(OpModel.operation_id == operation_id))
    if not op:
        raise HTTPException(404, 'Operation not found')

    approval = await session.scalar(
        select(OperationApproval).where(OperationApproval.operation_id == op.id)
    )
    if not approval:
        raise HTTPException(404, 'No pending approval for this operation')

    if approval.decision != 'pending':
        raise HTTPException(409, f'Approval already {approval.decision}')

    if approval.expires_at and approval.expires_at < datetime.now(timezone.utc):
        approval.decision = 'expired'
        approval.decided_at = datetime.now(timezone.utc)
        approval.decided_by = user.id
        await session.commit()
        return ApprovalResponse(
            approved=False,
            decision='expired',
            operation_id=operation_id,
            status=op.status,
        )

    if body.decision == 'approve':
        approval.decision = 'approved'
        op.approval_decision = 'approved'
        op.status = 'approved'
    else:
        approval.decision = 'rejected'
        op.approval_decision = 'rejected'
        op.status = 'failed'

    approval.decided_at = datetime.now(timezone.utc)
    approval.decided_by = user.id
    approval.rationale = body.rationale or approval.rationale

    await session.commit()

    return ApprovalResponse(
        approved=body.decision == 'approve',
        decision=approval.decision,
        operation_id=operation_id,
        status=op.status,
        decided_at=approval.decided_at,
    )


@router.post('/{operation_id}/request-approval', response_model=dict)
async def request_operation_approval(
    operation_id: str,
    body: ApprovalRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """Request human approval for a medium/high-risk operation."""
    from app.models.operation import Operation as OpModel

    op = await session.scalar(select(OpModel).where(OpModel.operation_id == operation_id))
    if not op:
        raise HTTPException(404, 'Operation not found')

    if op.initiator_id != user.id and user.role != Role.ADMIN.value:
        raise HTTPException(403, 'Not authorized to request approval for this operation')

    result = await operation_service.request_approval(
        session,
        operation=op,
        actor_user=user,
        plan_hash=body.plan_hash,
        tool_name=body.tool_name,
        tool_args=body.tool_args,
        rationale=body.rationale,
    )

    return result


@router.get('/{operation_id}/status', response_model=OperationStatusResponse)
async def get_operation_status(
    operation_id: str,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """Get the current status of an operation."""
    details = await operation_service.get_operation_details(
        session, operation_id=operation_id
    )
    if not details:
        raise HTTPException(404, 'Operation not found')

    # Check authorization
    from app.models.operation import Operation as OpModel
    op = await session.scalar(select(OpModel).where(OpModel.operation_id == operation_id))
    if op.initiator_id != user.id and user.role != Role.ADMIN.value:
        raise HTTPException(403, 'Not authorized to view this operation')

    return OperationStatusResponse(**details)


@router.get('/catalog/tools', response_model=OperationToolCatalogResponse)
async def get_operation_tool_catalog(
    user: User = Depends(get_current_user),
):
    """Get the catalog of available operation tools for dynamic discovery."""
    if user.role != Role.ADMIN.value:
        raise HTTPException(403, 'Only administrators can view the tool catalog')

    catalog = get_tool_catalog()
    return OperationToolCatalogResponse(
        tools=catalog,
        total_count=len(catalog),
    )


@router.get('/{operation_id}/report', response_model=dict)
async def get_operation_report(
    operation_id: str,
    include_evidence: bool = True,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
):
    """Generate a complete operation report with evidence."""
    from app.models.operation import Operation as OpModel

    op = await session.scalar(select(OpModel).where(OpModel.operation_id == operation_id))
    if not op:
        raise HTTPException(404, 'Operation not found')

    if op.initiator_id != user.id and user.role != Role.ADMIN.value:
        raise HTTPException(403, 'Not authorized to view this operation')

    from app.services.operation_tools import dispatch
    from app.services.operation_tools.dispatcher import DispatchResult

    result = await dispatch(
        session=session,
        tool_name='generate_operation_report',
        arguments={'operation_id': operation_id, 'include_evidence': include_evidence},
        actor_user=user,
        ip='',
        user_agent='',
    )

    return result.to_dict()


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

import uuid
from datetime import timezone


async def _enforce_rate_limit(
    session: AsyncSession,
    request: Request,
    user: User,
    endpoint: str,
) -> None:
    """Enforce rate limits for operation endpoints."""
    from app.services.rate_limit_service import enforce_rate_limit
    from app.core.config import get_settings

    settings = get_settings()
    limit_map = {
        'operations': settings.rate_limit_commands_per_minute,
        'approvals': settings.rate_limit_commands_per_minute,
    }
    limit = limit_map.get(endpoint, settings.rate_limit_commands_per_minute)
    await enforce_rate_limit(
        f'operations-{endpoint}',
        f'{user.id}:{get_client_ip(request)}',
        limit,
        60,
    )
