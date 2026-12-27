"""Category D — Notification Tools.

Use the existing notification infrastructure.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.institution_tools.dispatcher import register_tool_handler, DispatchResult
from app.services.institution_tools.lookup import scoped_fdr_lookup


# --- get_notifications ---

async def handle_get_notifications(
    session: AsyncSession,
    actor_user: Any,
    arguments: dict[str, Any],
    ip: str,
    user_agent: str,
) -> DispatchResult:
    from app.models.notification import Notification
    from app.models.renewal import NotificationReadState
    from app.models.fdr import FDR
    from sqlalchemy import select

    try:
        limit = max(1, min(int(arguments.get('limit', 50) or 50), 200))
    except (TypeError, ValueError):
        limit = 50
    institution_id = actor_user.institution_id

    rows = list((await session.scalars(
        select(Notification).join(FDR, FDR.id == Notification.fdr_id)
        .where(FDR.institution_id == institution_id)
        .order_by(Notification.id.desc()).limit(limit)
    )).all())

    notification_ids = [n.id for n in rows]
    read_ids: set[int] = set()
    if notification_ids:
        read_ids = set((await session.scalars(
            select(NotificationReadState.notification_id).where(
                NotificationReadState.user_id == actor_user.id,
                NotificationReadState.notification_id.in_(notification_ids),
            )
        )).all())

    notifications = []
    for n in rows:
        notifications.append({
            'id': n.id,
            'stage': n.stage,
            'channel': n.channel,
            'recipient': n.recipient,
            'status': n.status,
            'is_read': n.id in read_ids,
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

    from app.models.notification import Notification
    from app.services import audit_service
    from app.services.notification_email_preference_service import resolve_recipient
    from app.services.outbox_service import enqueue as enqueue_outbox

    fdr = await scoped_fdr_lookup(session, actor_user.institution_id, fdr_ref)
    if not fdr:
        return DispatchResult(
            success=False,
            tool_name='create_notification',
            status='not_found',
            error=f'FDR "{fdr_ref}" not found or not accessible.',
        )

    recipient = (
        await resolve_recipient(session, actor_user.id)
        or getattr(actor_user, 'email', '')
        or ''
    )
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
            'recipient_user_id': actor_user.id,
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
    try:
        notification_id_int = int(notification_id)
    except (TypeError, ValueError):
        return DispatchResult(
            success=False,
            tool_name='mark_notification_read',
            status='invalid_arguments',
            error='notification_id must be an integer.',
        )

    from datetime import datetime, timezone

    from app.models.notification import Notification
    from app.models.renewal import NotificationReadState
    from app.models.fdr import FDR
    from app.services import audit_service
    from sqlalchemy import select

    notification = await session.scalar(
        select(Notification).join(FDR, FDR.id == Notification.fdr_id)
        .where(Notification.id == notification_id_int)
        .where(FDR.institution_id == actor_user.institution_id)
    )
    if not notification:
        return DispatchResult(
            success=False,
            tool_name='mark_notification_read',
            status='not_found',
            error='Notification not found.',
        )

    read_state = await session.scalar(
        select(NotificationReadState).where(
            NotificationReadState.user_id == actor_user.id,
            NotificationReadState.notification_id == notification.id,
        )
    )
    already_read = read_state is not None
    if read_state is None:
        read_state = NotificationReadState(
            user_id=actor_user.id,
            notification_id=notification.id,
            read_at=datetime.now(timezone.utc),
        )
        session.add(read_state)
        await session.flush()

    await audit_service.record(
        session, actor_user.id, 'notification', notification.id,
        'NOTIFICATION_MARKED_READ', ip,
        {'already_read': [None, already_read], 'fdr_id': [None, notification.fdr_id]},
        institution_id=actor_user.institution_id,
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='mark_notification_read',
        status='completed',
        data={
            'success': True,
            'notification_id': notification.id,
            'already_read': already_read,
            'read_at': (
                read_state.read_at.isoformat()
                if getattr(read_state, 'read_at', None) else None
            ),
        },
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
                'recipient_user_id': actor_user.id,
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
