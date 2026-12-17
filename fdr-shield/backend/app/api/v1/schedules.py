"""Authenticated ownership-scoped schedule management and dynamic AI scheduling."""

from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import JSONResponse
from datetime import datetime
import base64
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings as _settings
from app.core.database import get_session
from app.core.deps import get_client_ip, get_current_user
from app.core.exceptions import InvalidStateTransition, NotFound
from app.models.user import User
from app.models.workflow import ScheduledEmailDelivery
from app.schemas.schedules import (
    ScheduleAction, ScheduleCreate, SchedulePatch, execution_out, schedule_out,
)
from app.services import schedule_service
from app.services.audit_service import record
from app.services.scheduling_agent import run_scheduling_agent
from app.services.schedule_intent_service import parse_scheduling_intent
from app.services.deadline_service import get_deadline_feasibility
from app.services.command_service import _registered_tool_catalog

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


@router.post('/agent/interpret')
async def agent_interpret_schedule(
    body: dict,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    """Interpret a natural language scheduling request without persisting.

    Returns the parsed intent, trigger definition, and deadline feasibility
    for review before creating a schedule.
    """
    raw_text = body.get('text', '')
    if not raw_text:
        raise HTTPException(status_code=400, detail='Missing "text" field.')

    available_tools = _registered_tool_catalog(user.role)
    intent = await parse_scheduling_intent(
        text=raw_text,
        available_tools=available_tools,
        user_timezone='UTC',
    )

    # Build trigger definition
    trigger = build_trigger_definition(intent)

    # Check deadline feasibility if applicable
    feasibility = None
    if intent.completion_deadline:
        feasibility = await get_deadline_feasibility(
            completion_deadline=intent.completion_deadline,
            tool_name=intent.tools_needed[0] if intent.tools_needed else None,
        )

    return {
        'intent': intent.to_dict(),
        'trigger_definition': trigger,
        'deadline_feasibility': feasibility,
        'requires_confirmation': intent.requires_confirmation if hasattr(intent, 'requires_confirmation') else False,
        'message': 'Intent interpreted. Review before creating schedule.',
    }


@router.post('/agent/create')
async def agent_create_schedule(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    """Create a schedule from natural language using the AI scheduling agent.

    Accepts free-form text like:
    - "Complete FDR verification and send me the email by 12 PM"
    - "Check pending FDRs every 17 hours"
    - "Verify an FDR 30 days before its maturity date"
    """
    raw_text = body.get('text', '')
    if not raw_text:
        raise HTTPException(status_code=400, detail='Missing "text" field.')

    available_tools = _registered_tool_catalog(user.role)

    result = await run_scheduling_agent(
        user_id=user.id,
        raw_text=raw_text,
        user_timezone='UTC',
        ip=get_client_ip(request),
        available_tools=available_tools,
    )

    if result.get('status') in ('failed', 'error'):
        raise HTTPException(status_code=400, detail=result.get('error', 'Scheduling failed.'))

    return {
        'schedule_id': result.get('schedule_id'),
        'execution_id': result.get('execution_id'),
        'status': result.get('status'),
        'message': result.get('message'),
        'intent': result.get('intent'),
    }


@router.post('/agent/deadline-feasibility')
async def agent_deadline_feasibility(
    body: dict,
    session: AsyncSession = Depends(get_session), user=Depends(get_current_user),
):
    """Check if a completion deadline is feasible given current queue and history."""
    deadline_str = body.get('deadline')
    tool_name = body.get('tool_name')

    if not deadline_str:
        raise HTTPException(status_code=400, detail='Missing "deadline" field.')

    try:
        deadline = datetime.fromisoformat(deadline_str)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail='Invalid deadline format. Use ISO-8601.')

    feasibility = await get_deadline_feasibility(
        completion_deadline=deadline,
        tool_name=tool_name,
    )
    return feasibility


def _valid_resend_signature(secret: str, body: bytes, headers) -> bool:
    """Validate Svix HMAC signature from Resend webhooks."""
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
    """Resend webhook for delivery status updates (delivered, bounced, complained, etc.)."""
    secret = _settings().resend_webhook_secret
    raw_body = await request.body()
    if not secret or not _valid_resend_signature(secret, raw_body, request.headers):
        return JSONResponse({'error': 'Invalid webhook signature.'}, status_code=401)
    try:
        event = json.loads(raw_body)
    except (ValueError, AttributeError):
        return JSONResponse({'error': 'Invalid webhook payload.'}, status_code=400)
    event_type = event.get('type', '')
    data = event.get('data', {})
    message_id = data.get('email_id') or data.get('id')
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
        now = datetime.now(timezone.utc)
        if status == 'delivered':
            delivery.email_delivered_at = now
            delivery.delivered_at = now
        elif status == 'bounced':
            delivery.email_failed_at = now
        elif status == 'failed':
            delivery.email_failed_at = now
        await record(
            session, None, 'scheduled_email_delivery', delivery.id,
            'RESEND_DELIVERY_EVENT', 'resend-webhook',
            {'status': [before, status], 'provider_message_id': [message_id, message_id]},
            actor_type='system',
        )
    await session.commit()
    return {'accepted': True, 'matched': True, 'status': delivery.status}
