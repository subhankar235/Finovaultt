"""Renewal request service - institution submission through AICTE approval/rejection.

Handles the complete renewal lifecycle:
1. Institution submits renewal request for an eligible FDR
2. AICTE Official reviews and approves or rejects
3. On approval, replacement FDR is linked and original FDR status updated
4. On rejection, original FDR monitoring continues
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from datetime import date, timezone

from app.models.fdr import FDR
from app.models.renewal import RenewalRequest
from app.models.user import User
from app.models.institution import Institution
from app.models.workflow import ApprovalRecord
from app.core.enums import FDRStatus, Role, LifecycleState, VerificationLevel, TrustBadge
from app.core.exceptions import NotFound, InvalidStateTransition
from app.services.audit_service import record
from app.services.workflow_state_service import sync_legacy_status, record_human_decision
from app.core.clock import business_today
import html

# Renewal status values (distinct from RefundRequest status)
RENEWAL_SUBMITTED = 'submitted'
RENEWAL_UNDER_REVIEW = 'under_review'
RENEWAL_APPROVED = 'approved'
RENEWAL_REJECTED = 'rejected'

# Eligible FDR statuses for renewal (must be verified)
RENEWAL_ELIGIBLE_STATUSES = {
    FDRStatus.VERIFIED.value,
    LifecycleState.ACCEPTED.value,
}


async def create_renewal_request(
    session: AsyncSession,
    *,
    original_fdr_id: int,
    requested_by: int,
    new_fdr_number: str,
    bank_name: str,
    branch: str | None,
    amount: float,
    issue_date: date,
    maturity_date: date,
    holder: str | None,
    reason: str | None,
    idempotency_key: str | None = None,
) -> RenewalRequest:
    """Create a renewal request for an eligible FDR.

    The original FDR remains unchanged; its status moves to RENEWAL_REQUESTED.
    A replacement FDR (SUBMITTED) is created and linked via replaces_fdr_id.
    """
    # Idempotency check
    if idempotency_key:
        existing = await session.scalar(
            select(RenewalRequest.id).where(
                RenewalRequest.idempotency_key == idempotency_key
            )
        )
        if existing:
            return await session.get(RenewalRequest, existing)

    # Load original FDR with lock
    original = await session.scalar(
        select(FDR).where(FDR.id == original_fdr_id).with_for_update()
    )
    if not original:
        raise NotFound('Original FDR not found')

    # Verify ownership via user
    requester = await session.get(User, requested_by)
    if not requester:
        raise NotFound('Requesting user not found')
    if requester.role != 'institution':
        raise InvalidStateTransition('Only institutions can request renewals')
    if original.institution_id != requester.institution_id:
        raise InvalidStateTransition('Cannot renew another institution\'s FDR')

    # Check eligibility: must be verified or accepted
    if original.status not in RENEWAL_ELIGIBLE_STATUSES and original.lifecycle_state not in RENEWAL_ELIGIBLE_STATUSES:
        raise InvalidStateTransition(
            f'Renewal requires a verified or accepted FDR. Current status: {original.status}, lifecycle: {original.lifecycle_state}'
        )

    # Check no existing replacement
    existing_replacement = await session.scalar(
        select(FDR.id).where(FDR.replaces_fdr_id == original.id).limit(1)
    )
    if existing_replacement:
        raise InvalidStateTransition('A replacement FDR already exists for this FDR.')

    # Check no existing pending renewal request
    existing_request = await session.scalar(
        select(RenewalRequest.id).where(
            RenewalRequest.original_fdr_id == original.id,
            RenewalRequest.status.in_([RENEWAL_SUBMITTED, RENEWAL_UNDER_REVIEW]),
        ).limit(1)
    )
    if existing_request:
        raise InvalidStateTransition(
            'A renewal request is already pending for this FDR.'
        )

    # Create the replacement FDR
    replacement = FDR(
        institution_id=original.institution_id,
        fdr_number=new_fdr_number,
        bank_name=bank_name,
        branch=branch or '',
        amount=amount,
        issue_date=issue_date,
        maturity_date=maturity_date,
        status=FDRStatus.SUBMITTED.value,
        lifecycle_state=LifecycleState.SUBMITTED.value,
        verification_level=VerificationLevel.DECLARED.value,
        trust_badge=TrustBadge.SELF_DECLARED.value,
        declared_data={
            **original.declared_data,
            'fdr_number': new_fdr_number,
            'bank_name': bank_name,
            'amount': float(amount),
            'maturity_date': maturity_date.isoformat(),
        },
        replaces_fdr_id=original.id,
        is_synthetic=original.is_synthetic,
    )
    session.add(replacement)
    await session.flush()

    # Create the renewal request
    renewal = RenewalRequest(
        original_fdr_id=original.id,
        replacement_fdr_id=replacement.id,
        requested_by=requested_by,
        status=RENEWAL_SUBMITTED,
        new_fdr_number=new_fdr_number,
        bank_name=bank_name,
        branch=branch or '',
        amount=amount,
        issue_date=issue_date,
        maturity_date=maturity_date,
        holder=holder,
        reason=reason,
        idempotency_key=idempotency_key,
    )
    session.add(renewal)
    await session.flush()

    # Update original FDR status
    previous_status = original.status
    original.status = FDRStatus.RENEWAL_REQUESTED.value
    await sync_legacy_status(
        session, original, actor_id=requested_by,
        event_type='FDR_RENEWAL_REQUESTED', previous_status=previous_status,
    )
    await record(
        session, requested_by, 'fdr', original.id, 'renewal_requested', '',
        {'status': [previous_status, original.status],
         'replacement_id': [None, replacement.id]},
        institution_id=original.institution_id,
    )
    await record(
        session, requested_by, 'renewal', renewal.id, 'created', '',
        {'status': [None, renewal.status]},
        institution_id=original.institution_id,
    )

    await session.commit()
    return renewal


async def list_renewal_requests(
    session: AsyncSession,
    *,
    status: str | None = None,
    institution_id: int | None = None,
    requested_by: int | None = None,
    skip: int = 0,
    limit: int = 20,
) -> list[RenewalRequest]:
    """List renewal requests with optional filters.

    Institution: sees only its own requests.
    AICTE Official/Admin: sees all requests.
    """
    query = select(RenewalRequest).order_by(RenewalRequest.created_at.desc())

    if status:
        query = query.where(RenewalRequest.status == status)
    if institution_id is not None:
        query = query.join(FDR, FDR.id == RenewalRequest.original_fdr_id).where(
            FDR.institution_id == institution_id
        )
    if requested_by is not None:
        query = query.where(RenewalRequest.requested_by == requested_by)

    query = query.offset(skip).limit(limit)
    return list((await session.scalars(query)).all())


async def get_renewal_request(
    session: AsyncSession,
    renewal_id: int,
    user: User | None = None,
) -> RenewalRequest:
    """Get a renewal request by ID with ownership check."""
    renewal = await session.get(RenewalRequest, renewal_id)
    if not renewal:
        raise NotFound('Renewal request not found')

    if user and user.role == 'institution':
        original = await session.get(FDR, renewal.original_fdr_id)
        if not original or original.institution_id != user.institution_id:
            raise NotFound('Renewal request not found')

    return renewal


async def decide_renewal(
    session: AsyncSession,
    *,
    renewal_id: int,
    decision: str,
    remarks: str,
    reviewer_user_id: int,
    idempotency_key: str | None = None,
) -> RenewalRequest:
    """AICTE Official approves or rejects a renewal request.

    On approval:
    - Replacement FDR status moves through verification workflow
    - Original FDR stays RENEWAL_REQUESTED (historical record)
    - Renewal request status = approved
    - No future alerts for original FDR at same maturity

    On rejection:
    - Replacement FDR stays SUBMITTED
    - Original FDR goes back to VERIFIED (monitoring continues)
    - Renewal request status = rejected
    """
    if decision not in {RENEWAL_APPROVED, RENEWAL_REJECTED}:
        raise InvalidStateTransition('Decision must be approved or rejected')

    if not remarks or not remarks.strip():
        raise InvalidStateTransition('An official decision rationale is required.')

    # Idempotency check
    if idempotency_key:
        existing = await session.scalar(
            select(ApprovalRecord.id).where(
                ApprovalRecord.idempotency_key == idempotency_key
            )
        )
        if existing:
            return await session.get(RenewalRequest, renewal_id)

    renewal = await session.scalar(
        select(RenewalRequest).where(RenewalRequest.id == renewal_id).with_for_update()
    )
    if not renewal:
        raise NotFound('Renewal request not found')
    if renewal.status != RENEWAL_SUBMITTED:
        raise InvalidStateTransition(
            f'Renewal request is already {renewal.status}.'
        )

    original = await session.get(FDR, renewal.original_fdr_id)
    replacement = await session.get(FDR, renewal.replacement_fdr_id) if renewal.replacement_fdr_id else None

    reviewer = await session.get(User, reviewer_user_id)
    if not reviewer or reviewer.role != 'aicte_official':
        raise InvalidStateTransition('Only AICTE Officials can decide renewals.')

    now = datetime.now(timezone.utc)
    renewal.status = decision
    renewal.reviewed_by = reviewer_user_id
    renewal.reviewed_at = now
    renewal.remarks = remarks.strip()

    if decision == RENEWAL_APPROVED:
        # Replacement FDR is now the active verified deposit
        if replacement:
            replacement.status = FDRStatus.VERIFIED.value
            replacement.lifecycle_state = LifecycleState.ACCEPTED.value
            replacement.verification_level = VerificationLevel.HUMAN_SCRUTINIZED.value
            replacement.authorization_state = 'approved'
        # Original stays RENEWAL_REQUESTED (historical)
        original_status_before = original.status
        # original already RENEWAL_REQUESTED from submission
        await record_human_decision(
            session, original, reviewer_user_id, 'aicte_official', 'approve',
            remarks.strip(), request_type='renewal',
            refund_request_id=renewal.id, idempotency_key=idempotency_key,
        )
    else:
        # Rejected: replacement stays SUBMITTED, original goes back to VERIFIED
        if replacement:
            replacement.status = FDRStatus.SUBMITTED.value
            replacement.lifecycle_state = LifecycleState.SUBMITTED.value
        original.status = FDRStatus.VERIFIED.value
        await record_human_decision(
            session, original, reviewer_user_id, 'aicte_official', 'reject',
            remarks.strip(), request_type='renewal',
            refund_request_id=renewal.id, idempotency_key=idempotency_key,
        )

    await record(
        session, reviewer_user_id, 'renewal', renewal.id, 'decision', '',
        {'status': [renewal.status if decision == RENEWAL_REJECTED else 'submitted', decision],
         'remarks': [None, remarks.strip()]},
        institution_id=original.institution_id,
    )
    await record(
        session, reviewer_user_id, 'fdr', original.id, 'renewal_' + decision, '',
        {'status': [original.status, original.status],
         'replacement_id': [None, replacement.id if replacement else None]},
        institution_id=original.institution_id,
    )

    await session.commit()
    return renewal


async def get_eligible_renewal_fdrs(
    session: AsyncSession,
    institution_id: int,
) -> list[FDR]:
    """Get FDRs eligible for renewal (verified/accepted, no existing replacement)."""
    # Subquery: FDRs that already have a replacement
    has_replacement = select(FDR.id).where(FDR.replaces_fdr_id == FDR.id)
    # Actually: FDRs where replaces_fdr_id points to them
    is_replaced_target = select(FDR.id).where(
        FDR.replaces_fdr_id.is_not(None)
    )

    query = select(FDR).where(
        FDR.institution_id == institution_id,
        FDR.status.in_([FDRStatus.VERIFIED.value, LifecycleState.ACCEPTED.value]),
        ~FDR.id.in_(select(FDR.replaces_fdr_id).where(FDR.replaces_fdr_id.is_not(None))),
    ).order_by(FDR.maturity_date)

    return list((await session.scalars(query)).all())
