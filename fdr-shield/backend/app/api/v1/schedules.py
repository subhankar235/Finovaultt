"""Authenticated ownership-scoped schedule management and Resend delivery webhooks."""
import base64
import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session
from app.core.deps import get_client_ip, get_current_user
from app.core.exceptions import InvalidStateTransition, NotFound
from app.models.workflow import ScheduledEmailDelivery
from app.schemas.schedules import (
    ScheduleAction, ScheduleCreate, SchedulePatch, execution_out, schedule_out,
)
from app.services import schedule_service
from app.services.audit_service import record

router = APIRouter()


@router.post('', status_code=201)
async def create_schedule(
    body: ScheduleCreate, request: Request,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    schedule = await schedule_service.create_schedule(
        session, user, body.model_dump(), get_client_ip(request),
    )
    return schedule_out(schedule)


@router.get('')
async def list_schedules(
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    return [schedule_out(row) for row in await schedule_service.list_schedules(session, user.id)]


@router.get('/{schedule_id}')
async def get_schedule(
    schedule_id: int, session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    schedule = await schedule_service.owned_schedule(session, user.id, schedule_id)
    return schedule_out(schedule)


@router.patch('/{schedule_id}')
async def patch_schedule(
    schedule_id: int, body: SchedulePatch, request: Request,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    schedule = await schedule_service.update_schedule(
        session, user, schedule_id, body.model_dump(exclude_unset=True), get_client_ip(request),
    )
    return schedule_out(schedule)


@router.post('/{schedule_id}/pause')
async def pause_schedule(
    schedule_id: int, body: ScheduleAction, request: Request,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    schedule = await schedule_service.set_schedule_status(
        session, user, schedule_id, 'paused', get_client_ip(request),
    )
    return schedule_out(schedule)


@router.post('/{schedule_id}/resume')
async def resume_schedule(
    schedule_id: int, body: ScheduleAction, request: Request,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    schedule = await schedule_service.set_schedule_status(
        session, user, schedule_id, 'active', get_client_ip(request),
    )
    return schedule_out(schedule)


@router.delete('/{schedule_id}')
async def cancel_schedule(
    schedule_id: int, request: Request,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    schedule = await schedule_service.set_schedule_status(
        session, user, schedule_id, 'cancelled', get_client_ip(request),
    )
    return schedule_out(schedule)


@router.get('/{schedule_id}/executions')
async def schedule_executions(
    schedule_id: int, limit: int = 100,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    if limit < 1 or limit > 200:
        raise InvalidStateTransition('Execution history limit must be between 1 and 200.')
    rows = await schedule_service.get_executions(session, user.id, schedule_id, limit)
    response = []
    for row in rows:
        delivery = await session.scalar(select(ScheduledEmailDelivery).where(
            ScheduledEmailDelivery.scheduled_execution_id == row.id,
            ScheduledEmailDelivery.notification_type == 'execution_terminal',
        ))
        item = execution_out(row)
        item['email_delivery'] = ({
            'recipient': delivery.recipient,
            'provider': delivery.provider,
            'status': delivery.status,
            'provider_message_id': delivery.provider_message_id,
            'attempt_count': delivery.attempt_count,
            'error': delivery.error,
            'sent_at': delivery.sent_at.isoformat() if delivery.sent_at else None,
            'delivered_at': delivery.delivered_at.isoformat() if delivery.delivered_at else None,
        } if delivery else None)
        response.append(item)
    return response


def _valid_resend_signature(secret: str, body: bytes, headers) -> bool:
    message_id = headers.get('svix-id', '')
    timestamp = headers.get('svix-timestamp', '')
    signature_header = headers.get('svix-signature', '')
    try:
        timestamp_int = int(timestamp)
        if abs(time.time() - timestamp_int) > 300:
            return False
        key = secret.removeprefix('whsec_')
        key = key.strip()
        key += '=' * (-len(key) % 4)
        key_bytes = base64.b64decode(key)
        signed = f'{message_id}.{timestamp}.'.encode() + body
        expected = base64.b64encode(hmac.new(key_bytes, signed, hashlib.sha256).digest()).decode()
    except Exception:
        return False
    return any(
        hmac.compare_digest(signature, expected)
        for item in signature_header.split()
        for version, separator, signature in [item.partition(',')]
        if separator and version == 'v1'
    )


@router.post('/webhooks/resend')
async def resend_webhook(request: Request, session: AsyncSession = Depends(get_session)):
    secret = get_settings().resend_webhook_secret
    raw_body = await request.body()
    if not secret or not _valid_resend_signature(secret, raw_body, request.headers):
        return JSONResponse({'error': 'Invalid webhook signature.'}, status_code=401)
    try:
        event = json.loads(raw_body)
        message_id = event.get('data', {}).get('email_id') or event.get('data', {}).get('id')
        event_type = event.get('type')
    except (ValueError, AttributeError):
        return JSONResponse({'error': 'Invalid webhook payload.'}, status_code=400)
    if not message_id:
        return {'accepted': True, 'matched': False}
    delivery = await session.scalar(select(ScheduledEmailDelivery).where(
        ScheduledEmailDelivery.provider_message_id == message_id,
    ).with_for_update())
    if not delivery:
        return {'accepted': True, 'matched': False}
    before = delivery.status
    event_to_status = {
        'email.sent': 'sent',
        'email.delivery_delayed': 'delayed',
        'email.delivered': 'delivered',
        'email.bounced': 'bounced',
        'email.complained': 'complained',
        'email.failed': 'failed',
    }
    status = event_to_status.get(event_type)
    if status:
        if delivery.status == status:
            return {'accepted': True, 'matched': True, 'status': status}
        delivery.status = status
        if status == 'delivered':
            from datetime import datetime, timezone
            delivery.delivered_at = datetime.now(timezone.utc)
        await record(
            session, None, 'scheduled_email_delivery', delivery.id,
            'RESEND_DELIVERY_EVENT', 'resend-webhook',
            {'status': [before, status], 'provider_message_id': [message_id, message_id]},
            actor_type='system',
        )
    await session.commit()
    return {'accepted': True, 'matched': True, 'status': delivery.status}
