"""Renewal request API routes.

Institution: submit renewal requests, view own requests.
AICTE Official: review and approve/reject renewal requests.
Admin: view all requests.
"""

from fastapi import APIRouter, Depends, HTTPException, Header
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.database import get_session
from app.core.deps import get_current_user, require_roles, pagination, Pagination, get_client_ip
from app.schemas.renewal import RenewalCreate, RenewalDecision, RenewalOut
from app.services import renewal_service
from app.models.user import User
from app.services.audit_service import record

router = APIRouter()


@router.post('', response_model=RenewalOut)
async def create_renewal(
    body: RenewalCreate,
    session: AsyncSession = Depends(get_session),
    user=Depends(require_roles('institution')),
):
    """Submit a renewal request for an eligible FDR."""
    renewal = await renewal_service.create_renewal_request(
        session,
        original_fdr_id=body.original_fdr_id,
        requested_by=user.id,
        new_fdr_number=body.new_fdr_number,
        bank_name=body.bank_name,
        branch=body.branch or '',
        amount=body.amount,
        issue_date=body.issue_date,
        maturity_date=body.maturity_date,
        holder=body.holder or '',
        reason=body.reason,
        idempotency_key=body.idempotency_key,
    )
    return RenewalOut.model_validate(renewal)


@router.get('', response_model=list[RenewalOut])
async def list_renewals(
    status: str | None = None,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
    page: Pagination = Depends(pagination),
):
    """List renewal requests.
    
    Institution: sees only its own requests.
    AICTE Official/Admin: sees all requests.
    """
    institution_id = user.institution_id if user.role == 'institution' else None
    requested_by = user.id if user.role == 'institution' else None
    rows = await renewal_service.list_renewal_requests(
        session,
        status=status,
        institution_id=institution_id,
        requested_by=requested_by,
        skip=page.skip,
        limit=page.limit,
    )
    return [RenewalOut.model_validate(row) for row in rows]


@router.get('/{renewal_id}', response_model=RenewalOut)
async def get_renewal(
    renewal_id: int,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
):
    """Get a single renewal request by ID."""
    renewal = await renewal_service.get_renewal_request(session, renewal_id, user)
    return RenewalOut.model_validate(renewal)


@router.post('/{renewal_id}/decision', response_model=RenewalOut)
async def decide_renewal(
    renewal_id: int,
    body: RenewalDecision,
    session: AsyncSession = Depends(get_session),
    user=Depends(require_roles('aicte_official')),
):
    """AICTE Official approves or rejects a renewal request."""
    renewal = await renewal_service.decide_renewal(
        session,
        renewal_id=renewal_id,
        decision=body.decision,
        remarks=body.remarks,
        reviewer_user_id=user.id,
        idempotency_key=body.idempotency_key,
    )
    await record(
        session, user.id, 'renewal', renewal_id, 'official_decision', '',
        {'decision': [None, body.decision], 'remarks': [None, body.remarks]},
        institution_id=renewal.original_fdr.institution_id if renewal.original_fdr else None,
    )
    return RenewalOut.model_validate(renewal)
