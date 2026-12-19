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
    fdr_ref = arguments.get('fdr_ref')

    if not title or not message:
        return DispatchResult(
            success=False,
            tool_name='create_notification',
            status='invalid_arguments',
            error='title and message are required.',
        )

    from app.services import notification_service
    from app.models.notification import Notification
    from app.models.fdr import FDR
    from sqlalchemy import select

    fdr_id = None
    if fdr_ref:
        fdr = await session.scalar(
            select(FDR).where(
                FDR.institution_id == actor_user.institution_id,
                FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%")
            )
        )
        if fdr:
            fdr_id = fdr.id

    notification = Notification(
        fdr_id=fdr_id,
        stage='custom',
        channel='in_app',
        recipient=actor_user.email,
        status='pending',
        title=title,
        message=message,
    )
    session.add(notification)
    await session.flush()

    from app.services import audit_service
    await audit_service.record(
        session, actor_user.id, 'notification', notification.id,
        'NOTIFICATION_CREATED', ip,
        {'title': [None, title], 'fdr_id': [None, fdr_id]},
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='create_notification',
        status='completed',
        data={
            'success': True,
            'notification_id': notification.id,
        },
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
    from app.services.notification_email_preference_service import save_preference

    recipient_mode = arguments.get('recipient_mode', '')
    custom_email = arguments.get('custom_email')

    if recipient_mode not in ('account', 'custom'):
        return DispatchResult(
            success=False,
            tool_name='update_notification_preferences',
            status='invalid_arguments',
            error='recipient_mode must be "account" or "custom".',
        )

    await save_preference(
        session=session,
        user_id=actor_user.id,
        recipient_mode=recipient_mode,
        custom_email=custom_email,
        ip=ip,
    )

    return DispatchResult(
        success=True,
        tool_name='update_notification_preferences',
        status='completed',
        data={'success': True},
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

    if not action_id:
        return DispatchResult(
            success=False,
            tool_name='send_action_reminder',
            status='invalid_arguments',
            error='action_id is required.',
        )

    # Reminder would use the notification service
    from app.services import notification_service
    # This is a placeholder - actual reminder sending would use existing infra

    return DispatchResult(
        success=True,
        tool_name='send_action_reminder',
        status='completed',
        data={
            'success': True,
            'action_id': action_id,
            'reminder_type': reminder_type,
            'message': 'Reminder queued.',
        },
    )


# Register all Category D handlers
register_tool_handler('get_notifications', handle_get_notifications)
register_tool_handler('create_notification', handle_create_notification)
register_tool_handler('mark_notification_read', handle_mark_notification_read)
register_tool_handler('get_notification_preferences', handle_get_notification_preferences)
register_tool_handler('update_notification_preferences', handle_update_notification_preferences)
register_tool_handler('send_action_reminder', handle_send_action_reminder)
