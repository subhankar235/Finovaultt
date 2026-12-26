"""Category D — Notification Tools.

Use the existing notification infrastructure.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult


# --- get_notifications ---

async def handle_get_notifications(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.notification import Notification
    from app.models.fdr import FDR
    from sqlalchemy import select

    limit = min(arguments.get('limit', 50), 200)
    institution_id = actor_user.institution_id

    rows = list((await session.scalars(
        select(Notification).join(FDR, FDR.id == Notification.fdr_id)
        .where(FDR.institution_id == institution_id)
        .order_by(Notification.sent_at.desc()).limit(limit)
    )).all())

    notifications = []
    for n in rows:
        notifications.append({
            'id': n.id,
            'stage': n.stage,
            'channel': n.channel,
            'recipient': n.recipient,
            'status': n.status,
            'sent_at': n.sent_at.isoformat() if n.sent_at else None,
            'fdr_id': n.fdr_id,
        })

    return DispatchResult(
        success=True,
        tool_name='get_notifications',
        status='completed',
        data={
            'notifications': notifications,
        },
    )


# --- create_notification ---

async def handle_create_notification(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    title = arguments.get('title', '')
    message = arguments.get('message', '')
    fdr_ref = arguments.get('fdr_ref', '')

    if not title or not message or not fdr_ref:
        return DispatchResult(
            success=False,
            tool_name='create_notification',
            status='invalid_arguments',
            error='title, message, and fdr_ref are required.',
        )

    import uuid

    from sqlalchemy import select

    from app.models.fdr import FDR
    from app.models.notification import Notification
    from app.services import audit_service
    from app.services.outbox_service import enqueue as enqueue_outbox

    norm = fdr_ref.replace('-', '').replace('_', '').strip().casefold()
    candidates = list((await session.scalars(
        select(FDR).where(
            FDR.institution_id == actor_user.institution_id,
            FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%")
        ).limit(10)
    )).all())
    fdr = next(
        (f for f in candidates
         if f.fdr_number.replace('-', '').replace('_', '').casefold() == norm),
        None,
    ) or (candidates[0] if candidates else None)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='create_notification',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    recipient = getattr(actor_user, 'email', '') or ''
    stage = f'custom-{uuid.uuid4().hex[:8]}'
    notification = Notification(
        fdr_id=fdr.id,
        stage=stage,
        channel='email',
        recipient=recipient,
        status='queued',
        sent_at=None,
    )
    session.add(notification)
    await session.flush()

    await enqueue_outbox(
        session,
        str(fdr.id),
        'DELIVER_NOTIFICATION',
        {
            'notification_id': notification.id,
            'channel': 'email',
            'recipient': recipient,
            'subject': title,
            'body': message,
            'template_version': 'institution-custom-v1',
        },
        f'custom-notification:{notification.id}',
    )

    await audit_service.record(
        session, actor_user.id, 'notification', notification.id,
        'NOTIFICATION_CREATED', ip,
        {'title': [None, title], 'fdr_id': [None, fdr.id], 'stage': [None, stage]},
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='create_notification',
        status='completed',
        data={
            'success': True,
            'notification_id': notification.id,
            'fdr_number': fdr.fdr_number,
            'status': 'queued',
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}],
    )


# --- mark_notification_read ---

async def handle_mark_notification_read(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    notification_id = arguments.get('notification_id')
    if not notification_id:
        return DispatchResult(
            success=False,
            tool_name='mark_notification_read',
            status='invalid_arguments',
            error='notification_id is required.',
        )

    from app.models.notification import Notification
    from app.models.fdr import FDR
    from sqlalchemy import select

    notification = await session.scalar(
        select(Notification).join(FDR, FDR.id == Notification.fdr_id)
        .where(Notification.id == notification_id)
        .where(FDR.institution_id == actor_user.institution_id)
    )
    if not notification:
        return DispatchResult(
            success=False,
            tool_name='mark_notification_read',
            status='not_found',
            error='Notification not found.',
        )

    notification.status = 'read'
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='mark_notification_read',
        status='completed',
        data={'success': True},
    )


# --- get_notification_preferences ---

async def handle_get_notification_preferences(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.services.notification_email_preference_service import resolve_recipient
    recipient = await resolve_recipient(session, actor_user.id)
    return DispatchResult(
        success=True,
        tool_name='get_notification_preferences',
        status='completed',
        data={
            'preferences': {
                'recipient_email': recipient,
            },
        },
    )


# --- update_notification_preferences ---

async def handle_update_notification_preferences(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.core.exceptions import InvalidStateTransition
    from app.services.notification_email_preference_service import set_preference

    recipient_mode = arguments.get('recipient_mode', '')
    custom_email = arguments.get('custom_email')

    if recipient_mode not in ('account', 'custom'):
        return DispatchResult(
            success=False,
            tool_name='update_notification_preferences',
            status='invalid_arguments',
            error='recipient_mode must be "account" or "custom".',
        )

    try:
        preferences, token = await set_preference(
            session, actor_user, recipient_mode, custom_email, ip,
        )
    except InvalidStateTransition as exc:
        await session.rollback()
        return DispatchResult(
            success=False,
            tool_name='update_notification_preferences',
            status='invalid_arguments',
            error=str(exc) or 'Notification preference could not be updated.',
        )

    return DispatchResult(
        success=True,
        tool_name='update_notification_preferences',
        status='completed',
        data={
            'success': True,
            'preferences': preferences,
            'verification_required': bool(token),
        },
    )


# --- send_action_reminder ---

async def handle_send_action_reminder(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    action_id = arguments.get('action_id')
    reminder_type = arguments.get('reminder_type', 'general')

    if action_id is None or str(action_id).strip() == '':
        return DispatchResult(
            success=False,
            tool_name='send_action_reminder',
            status='invalid_arguments',
            error='action_id is required.',
        )
    try:
        action_id_int = int(action_id)
    except (TypeError, ValueError):
        return DispatchResult(
            success=False,
            tool_name='send_action_reminder',
            status='invalid_arguments',
            error='action_id must be an integer.',
        )

    import uuid

    from sqlalchemy import select

    from app.models.fdr import FDR
    from app.models.institution import Institution
    from app.models.notification import Notification
    from app.models.workflow import (
        CommandExecution, CommandWorkflowReference, WorkflowInstance,
    )
    from app.services import audit_service
    from app.services.outbox_service import enqueue as enqueue_outbox

    cmd = await session.scalar(
        select(CommandExecution).where(
            CommandExecution.id == action_id_int,
            CommandExecution.user_id == actor_user.id,
        )
    )
    if not cmd:
        return DispatchResult(
            success=False,
            tool_name='send_action_reminder',
            status='not_found',
            error='Action not found.',
        )

    fdr = await session.scalar(
        select(FDR)
        .join(WorkflowInstance, WorkflowInstance.fdr_id == FDR.id)
        .join(CommandWorkflowReference,
              CommandWorkflowReference.workflow_instance_id == WorkflowInstance.id)
        .where(
            CommandWorkflowReference.command_id == cmd.id,
            FDR.institution_id == actor_user.institution_id,
        ).limit(1)
    )

    notification_id = None
    if fdr is not None:
        inst = await session.get(Institution, actor_user.institution_id)
        recipient = (
            (inst.contact_email if inst else None)
            or getattr(actor_user, 'email', '')
            or ''
        )
        stage = f'reminder-{uuid.uuid4().hex[:8]}'
        notification = Notification(
            fdr_id=fdr.id,
            stage=stage,
            channel='email',
            recipient=recipient,
            status='queued',
            sent_at=None,
        )
        session.add(notification)
        await session.flush()
        await enqueue_outbox(
            session,
            str(fdr.id),
            'DELIVER_NOTIFICATION',
            {
                'notification_id': notification.id,
                'channel': 'email',
                'recipient': recipient,
                'subject': f'Action reminder: {fdr.fdr_number}',
                'body': (
                    'Reminder for pending action on FDR '
                    f'{fdr.fdr_number}: {cmd.raw_command}'
                ),
                'template_version': 'action-reminder-v1',
            },
            f'action-reminder:{notification.id}',
        )
        notification_id = notification.id

    await audit_service.record(
        session, actor_user.id, 'command_execution', cmd.id,
        'ACTION_REMINDER_QUEUED', ip,
        {
            'reminder_type': [None, reminder_type],
            'notification_id': [None, notification_id],
        },
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='send_action_reminder',
        status='completed',
        data={
            'success': True,
            'action_id': action_id_int,
            'reminder_type': reminder_type,
            'notification_id': notification_id,
            'message': 'Reminder queued.',
        },
        source_references=[{'type': 'fdr', 'reference': fdr.fdr_number}] if fdr else [],
    )


# Register all Category D handlers
register_tool_handler('get_notifications', handle_get_notifications)
register_tool_handler('create_notification', handle_create_notification)
register_tool_handler('mark_notification_read', handle_mark_notification_read)
register_tool_handler('get_notification_preferences', handle_get_notification_preferences)
register_tool_handler('update_notification_preferences', handle_update_notification_preferences)
register_tool_handler('send_action_reminder', handle_send_action_reminder)
