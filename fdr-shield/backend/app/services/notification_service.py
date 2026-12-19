"""USP 2 - alert composition & dispatch.

Handles maturity alerts (T-90, T-30, T-0), bureau escalation, and renewal
notifications (submitted, under review, approved, rejected, documents needed).
Duplicate prevention uses FDRAlertOccurrence per maturity cycle.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.core.enums import AlertStage, FDRStatus
from app.models.notification import Notification
from app.models.fdr import FDR
from app.models.user import User
from app.models.institution import Institution
from app.models.renewal import FDRAlertOccurrence
from app.core.deps import Pagination
from app.services.audit_service import record
from app.services.workflow_state_service import sync_legacy_status
from datetime import datetime, timezone
from app.services.outbox_service import enqueue as enqueue_outbox
from app.core.clock import business_today


async def stage_for(days_left: int) -> AlertStage | None:
    # <=0 T_0, <=30 T_30, <=90 T_90 else None
    if days_left <= 0:
        return AlertStage.T_0
    if days_left <= 30:
        return AlertStage.T_30
    if days_left <= 90:
        return AlertStage.T_90
    return None


async def _has_alert_occurrence(
    session: AsyncSession, fdr_id: int, stage: str, maturity_date
) -> bool:
    """Check if an alert already exists for this FDR + stage + maturity cycle."""
    row = await session.scalar(
        select(FDRAlertOccurrence.id).where(
            FDRAlertOccurrence.fdr_id == fdr_id,
            FDRAlertOccurrence.stage == stage,
            FDRAlertOccurrence.maturity_date == maturity_date,
        ).limit(1)
    )
    return row is not None


async def _record_alert_occurrence(
    session: AsyncSession,
    fdr_id: int,
    stage: str,
    maturity_date,
    notification_id: int | None = None,
) -> None:
    """Record that an alert was dispatched for this maturity cycle."""
    session.add(FDRAlertOccurrence(
        fdr_id=fdr_id,
        stage=stage,
        maturity_date=maturity_date,
        notification_id=notification_id,
    ))


async def dispatch_alert(session: AsyncSession, fdr: FDR, stage: AlertStage) -> None:
    """Persist notification intent and delivery work atomically.

    Uses FDRAlertOccurrence for durable duplicate prevention per maturity cycle.
    The same FDR + stage + maturity_date will not generate duplicate alerts.
    """
    stage_val = getattr(stage, 'value', stage)
    inst = await session.get(Institution, fdr.institution_id)
    subject, body = await render_template(stage, fdr)
    channels = [('email', inst.contact_email), ('whatsapp_mock', inst.contact_phone)]
    if inst.telegram_chat_id:
        channels.append(('telegram', inst.telegram_chat_id))
    scheduled_at = datetime.now(timezone.utc)

    # Check alert occurrence for duplicate prevention (per maturity cycle)
    if await _has_alert_occurrence(session, fdr.id, stage_val, fdr.maturity_date):
        return  # Already alerted for this maturity cycle

    for channel, to in channels:
        # Also check existing notification for this channel
        if await session.scalar(select(Notification.id).where(
            Notification.fdr_id == fdr.id,
            Notification.stage == stage_val,
            Notification.channel == channel,
        )):
            continue
        notification = Notification(
            fdr_id=fdr.id, stage=stage_val, channel=channel, recipient=to,
            status='queued', sent_at=None,
        )
        session.add(notification)
        await session.flush()
        await _record_alert_occurrence(
            session, fdr.id, stage_val, fdr.maturity_date, notification.id
        )
        await enqueue_outbox(session, str(fdr.id), 'DELIVER_NOTIFICATION',
            {'notification_id': notification.id, 'channel': channel, 'recipient': to,
             'subject': subject, 'body': body, 'template_version': 'maturity-alert-v1'},
            f'notification:{fdr.id}:{stage_val}:{channel}', not_before=scheduled_at)

    previous_stage = fdr.last_alert_stage
    fdr.last_alert_stage = stage_val
    await record(session, None, 'fdr', fdr.id, 'alert_dispatched', 'system',
        {'last_alert_stage': [previous_stage, stage_val]})


async def dispatch_renewal_notification(
    session: AsyncSession,
    fdr: FDR,
    notification_type: str,
    recipient: str,
    channel: str = 'email',
    subject: str | None = None,
    body: str | None = None,
    template_version: str = 'renewal-notification-v1',
    idempotency_key: str | None = None,
) -> Notification | None:
    """Dispatch a renewal-related notification (submitted, approved, rejected, etc.).

    Uses idempotency key for duplicate prevention.
    """
    if not subject:
        subject = f'Renewal notification: {notification_type}'
    if not body:
        body = f'<p>Renewal update for FDR {fdr.fdr_number}: {notification_type}.</p>'

    inst = await session.get(Institution, fdr.institution_id)

    # Check idempotency
    if idempotency_key:
        existing = await session.scalar(select(Notification.id).where(
            Notification.fdr_id == fdr.id,
            Notification.stage == notification_type,
            Notification.channel == channel,
            Notification.recipient == recipient,
        ).limit(1))
        if existing:
            return await session.get(Notification, existing)

    notification = Notification(
        fdr_id=fdr.id, stage=notification_type, channel=channel, recipient=recipient,
        status='queued', sent_at=None,
    )
    session.add(notification)
    await session.flush()

    await enqueue_outbox(session, str(fdr.id), 'DELIVER_NOTIFICATION',
        {'notification_id': notification.id, 'channel': channel, 'recipient': recipient,
         'subject': subject, 'body': body, 'template_version': template_version},
        idempotency_key or f'notification:{fdr.id}:{notification_type}:{channel}',
        not_before=datetime.now(timezone.utc))
    return notification


async def escalate_to_bureau(session: AsyncSession, fdr: FDR) -> None:
    """On T-0 with no renewal: mark ESCALATED, notify bureau chief users."""
    previous_status = fdr.status
    fdr.status = FDRStatus.EXPIRED.value if fdr.maturity_date < business_today() else fdr.status
    if previous_status != fdr.status:
        await sync_legacy_status(session, fdr, event_type='FDR_EXPIRED_ESCALATION', previous_status=previous_status)
        await record(session, None, 'fdr', fdr.id, 'expired', 'scheduler',
            {'status': [previous_status, fdr.status]})
    chiefs = list(await session.scalars(select(User).where(
        User.role == 'aicte_official', User.is_active.is_(True)
    )))
    if chiefs and not await session.scalar(select(Notification.id).where(
        Notification.fdr_id == fdr.id,
        Notification.stage == AlertStage.ESCALATED.value,
        Notification.channel == 'email',
    )):
        inst = await session.get(Institution, fdr.institution_id)
        recipients = ', '.join(user.email for user in chiefs)
        subject = f'Bureau escalation: FDR {fdr.fdr_number} has matured'
        body = (f'<p>FDR {fdr.fdr_number} at {fdr.bank_name} matured on {fdr.maturity_date}.</p>'
                f'<p>Institution: {inst.name if inst else fdr.institution_id}</p>')
        notification = Notification(
            fdr_id=fdr.id, stage=AlertStage.ESCALATED.value, channel='email',
            recipient=recipients, status='queued', sent_at=None,
        )
        session.add(notification)
        await session.flush()
        await enqueue_outbox(session, str(fdr.id), 'DELIVER_NOTIFICATION',
            {'notification_id': notification.id, 'channel': 'email', 'recipient': recipients,
             'subject': subject, 'body': body, 'template_version': 'bureau-escalation-v1'},
            f'notification:{fdr.id}:{AlertStage.ESCALATED.value}:email')
    await record(session, None, 'fdr', fdr.id, 'bureau_escalation', 'system',
        {'stage': [None, AlertStage.ESCALATED.value]})


async def render_template(stage: AlertStage, fdr: FDR) -> tuple[str, str]:
    """Return (subject, body) for maturity alert templates."""
    templates = {
        AlertStage.T_90: (
            f'Upcoming FDR Maturity — 90-Day Reminder',
            f'<p>FDR {fdr.fdr_number} at {fdr.bank_name} matures on {fdr.maturity_date}.</p>'
            f'<p>Amount: INR {fdr.amount}</p>'
            f'<p>Please review renewal requirements and arrange a valid replacement if required.</p>'
        ),
        AlertStage.T_30: (
            f'FDR Maturity Approaching — 30-Day Reminder',
            f'<p>FDR {fdr.fdr_number} at {fdr.bank_name} matures on {fdr.maturity_date}.</p>'
            f'<p>Amount: INR {fdr.amount}</p>'
            f'<p>Required next steps: submit a renewal request or arrange for fund release.</p>'
        ),
        AlertStage.T_0: (
            f'FDR Has Reached Its Maturity Date',
            f'<p>FDR {fdr.fdr_number} at {fdr.bank_name} reached maturity on {fdr.maturity_date}.</p>'
            f'<p>Amount: INR {fdr.amount}</p>'
            f'<p>This FDR requires attention according to applicable security-deposit requirements.</p>'
        ),
    }
    return templates.get(stage, (f'FDR maturity alert: {stage.value}',
        f'<p>FDR {fdr.fdr_number} at {fdr.bank_name} matures on {fdr.maturity_date}.</p>'
        f'<p>Amount: INR {fdr.amount}</p>'))


async def render_renewal_template(
    notification_type: str, fdr: FDR, replacement_fdr: FDR | None = None,
    remarks: str | None = None,
) -> tuple[str, str]:
    """Return (subject, body) for renewal notification templates."""
    templates = {
        'renewal_submitted': (
            f'Renewal Request Submitted — FDR {fdr.fdr_number}',
            f'<p>Your renewal request for FDR {fdr.fdr_number} has been submitted.</p>'
            f'<p>Replacement FDR: {replacement_fdr.fdr_number if replacement_fdr else "—"}</p>'
            f'<p>New maturity date: {replacement_fdr.maturity_date if replacement_fdr else "—"}</p>'
            f'<p>The request is under AICTE Official review.</p>'
        ),
        'renewal_approved': (
            f'Renewal Approved — FDR {fdr.fdr_number}',
            f'<p>Your renewal request for FDR {fdr.fdr_number} has been approved.</p>'
            f'<p>Replacement FDR: {replacement_fdr.fdr_number if replacement_fdr else "—"}</p>'
            f'<p>The replacement deposit is now the active verified security deposit.</p>'
            + (f'<p>Remarks: {html_escape(remarks)}</p>' if remarks else '')
        ),
        'renewal_rejected': (
            f'Renewal Rejected — FDR {fdr.fdr_number}',
            f'<p>Your renewal request for FDR {fdr.fdr_number} has been rejected.</p>'
            f'<p>The original FDR maturity monitoring continues.</p>'
            + (f'<p>Reason: {html_escape(remarks)}</p>' if remarks else '')
        ),
        'renewal_documents_needed': (
            f'Additional Documents Required — FDR {fdr.fdr_number}',
            f'<p>AICTE Officials require additional documents for your renewal request.</p>'
            f'<p>Please log in to the institution portal to upload the required documents.</p>'
            + (f'<p>Remarks: {html_escape(remarks)}</p>' if remarks else '')
        ),
    }
    return templates.get(notification_type, (f'Renewal notification: {notification_type}',
        f'<p>Renewal update for FDR {fdr.fdr_number}.</p>'))


def html_escape(text: str | None) -> str:
    if not text:
        return ''
    return (text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;').replace("'", '&#x27;'))


async def list_notifications(
    session: AsyncSession,
    fdr_id: int | None = None,
    institution_id: int | None = None,
    page: Pagination | None = None,
    status: str | None = None,
    user_id: int | None = None,
    unread_only: bool = False,
) -> list[Notification]:
    """List notifications with optional filtering.

    If user_id and unread_only are set, excludes notifications already read by the user.
    """
    from app.models.renewal import NotificationReadState
    query = select(Notification).join(FDR)
    if fdr_id is not None:
        query = query.where(Notification.fdr_id == fdr_id)
    if institution_id is not None:
        query = query.where(FDR.institution_id == institution_id)
    if status:
        query = query.where(Notification.status == status)
    if user_id is not None and unread_only:
        query = query.outerjoin(
            NotificationReadState,
            (NotificationReadState.notification_id == Notification.id)
            & (NotificationReadState.user_id == user_id),
        ).where(NotificationReadState.id.is_(None))
    query = query.order_by(Notification.id.desc())
    if page:
        query = query.offset(page.skip).limit(page.limit)
    return list((await session.scalars(query)).all())


async def mark_notification_read(
    session: AsyncSession,
    user_id: int,
    notification_id: int,
) -> None:
    """Mark a notification as read for a user."""
    from app.models.renewal import NotificationReadState
    existing = await session.scalar(select(NotificationReadState.id).where(
        NotificationReadState.user_id == user_id,
        NotificationReadState.notification_id == notification_id,
    ).limit(1))
    if not existing:
        session.add(NotificationReadState(user_id=user_id, notification_id=notification_id))
