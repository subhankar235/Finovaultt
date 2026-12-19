"""Escalation scheduler (USP 2) with alert occurrence tracking and eligibility checks."""

from .celery_app import celery_app, run_async_task
from datetime import timedelta
from sqlalchemy import select
from app.core.database import SessionLocal
from app.core.clock import business_today
from app.models.fdr import FDR
from app.core.enums import FDRStatus
from app.services import notification_service
from app.services.audit_service import record
from app.services.workflow_state_service import sync_legacy_status
from app.models.renewal import FDRAlertOccurrence


@celery_app.task(name='app.workers.tasks_maturity.scan_maturities')
def scan_maturities() -> None:
    """Daily scan: detect T-90/T-30/T-0 alert conditions and dispatch notifications.

    Eligibility:
    - Only active FDRs (submitted, under_scrutiny, verified, mismatch)
    - Excludes expired, released, and renewal_requested (unless replacement is not verified)
    - Excludes FDRs with a verified replacement (original already replaced)
    - Duplicate prevention via FDRAlertOccurrence per maturity cycle
    """
    run_async_task(_scan())


@celery_app.task(name='app.workers.tasks_maturity.send_alert_task')
def send_alert_task(fdr_id: int, stage: str) -> None:
    """Manual test alert endpoint wrapper."""
    run_async_task(_send(fdr_id, stage))


async def _scan():
    async with SessionLocal() as session:
        today = business_today()
        # Only FDRs that are active and have a maturity date within 90 days
        relevant_statuses = [
            FDRStatus.VERIFIED.value, FDRStatus.SUBMITTED.value,
            FDRStatus.UNDER_SCRUTINY.value, FDRStatus.MISMATCH.value,
        ]
        rows = list(await session.scalars(
            select(FDR).where(
                FDR.status.in_(relevant_statuses),
                FDR.maturity_date <= today + timedelta(days=90),
            ).order_by(FDR.maturity_date)
        ))

        for f in rows:
            days = (f.maturity_date - today).days

            # Mark expired if past maturity and not in a renewal/terminal state
            if days < 0 and f.status not in (
                FDRStatus.EXPIRED.value, FDRStatus.RENEWAL_REQUESTED.value,
                FDRStatus.RELEASED.value,
            ):
                previous = f.status
                f.status = FDRStatus.EXPIRED.value
                await sync_legacy_status(session, f, event_type='FDR_EXPIRED',
                                         previous_status=previous)
                await record(session, None, 'fdr', f.id, 'expired', 'scheduler',
                    {'status': [previous, f.status]})

            # Skip if a verified replacement exists (original has been replaced)
            replacement = await session.scalar(
                select(FDR).where(
                    FDR.replaces_fdr_id == f.id,
                    FDR.status == FDRStatus.VERIFIED.value,
                ).limit(1)
            )
            if replacement:
                continue  # Original is replaced; no more alerts for it

            stage = await notification_service.stage_for(days)
            if stage:
                await notification_service.dispatch_alert(session, f, stage)
                if stage.value == 'T-0':
                    await notification_service.escalate_to_bureau(session, f)

        await session.commit()


async def _send(fdr_id, stage):
    async with SessionLocal() as session:
        f = await session.get(FDR, fdr_id)
        if f:
            await notification_service.dispatch_alert(session, f, stage)
            await session.commit()
