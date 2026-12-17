"""Temporal schedule dispatcher, shared Command Center execution, and email delivery."""
from datetime import datetime, timedelta, timezone
from html import escape
import logging

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.user import User
from app.models.workflow import (
    CommandExecution, ScheduledEmailDelivery, ScheduledExecution, ScheduledTask,
)
from app.services.audit_service import record
from app.services.notification_email_preference_service import resolve_recipient
from app.services.schedule_service import calculate_next
from .celery_app import celery_app, run_async_task

logger = logging.getLogger(__name__)
OCCURRENCE_LEASE_SECONDS = 300
EMAIL_LEASE_SECONDS = 180
MAX_EMAIL_ATTEMPTS = 8
TERMINAL_COMMAND_STATES = {
    'succeeded', 'partially_completed', 'failed', 'blocked', 'cancelled',
}


def _aware(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


@celery_app.task(name='app.workers.tasks_schedules.dispatch_due_schedules', acks_late=True)
def dispatch_due_schedules():
    return run_async_task(_dispatch_due_schedules())


async def _dispatch_due_schedules():
    now = datetime.now(timezone.utc)
    claimed_ids = []
    async with SessionLocal() as session:
        schedules = list((await session.scalars(
            select(ScheduledTask).where(
                ScheduledTask.status == 'active',
                ScheduledTask.next_run_at <= now,
            ).order_by(ScheduledTask.next_run_at, ScheduledTask.id)
            .limit(100).with_for_update(skip_locked=True)
        )).all())
        for schedule in schedules:
            due_at = _aware(schedule.next_run_at)
            occurrence_key = due_at.isoformat()
            existing = await session.scalar(select(ScheduledExecution.id).where(
                ScheduledExecution.scheduled_task_id == schedule.id,
                ScheduledExecution.occurrence_key == occurrence_key,
            ))
            if existing:
                execution_id = existing
                execution = await session.get(ScheduledExecution, execution_id)
                if execution and execution.dispatcher_detected_at is None:
                    execution.dispatcher_detected_at = now
            else:
                execution = ScheduledExecution(
                    scheduled_task_id=schedule.id,
                    occurrence_key=occurrence_key,
                    scheduled_for=due_at,
                    dispatcher_detected_at=now,
                    status='pending',
                )
                session.add(execution)
                await session.flush()
                execution_id = execution.id
                await record(
                    session, None, 'scheduled_execution', execution_id,
                    'SCHEDULE_OCCURRENCE_CREATED', 'scheduler',
                    {'status': [None, 'pending'], 'scheduled_for': [None, occurrence_key]},
                    actor_type='system', institution_id=schedule.organization_id,
                )
            previous_next = due_at
            next_run = calculate_next(schedule, now)
            schedule.last_run_at = due_at
            schedule.next_run_at = next_run
            # Do NOT mark one-time schedules as completed here - the occurrence
            # has been dispatched but may still fail. Mark completed only when
            # the execution reaches a terminal state in process_scheduled_execution
            # or reconcile_scheduled_executions.
            if next_run is None:
                schedule.status = 'completed' if schedule.status == 'active' else schedule.status
            await record(
                session, None, 'scheduled_task', schedule.id, 'SCHEDULE_OCCURRENCE_DISPATCHED',
                'scheduler',
                {'next_run_at': [previous_next.isoformat(),
                                 next_run.isoformat() if next_run else None],
                 'status': ['active', schedule.status]},
                actor_type='system', institution_id=schedule.organization_id,
            )
            claimed_ids.append(execution_id)
        await session.commit()

    # DB is the source of truth; a later scan re-publishes any pending row if
    # the process dies between commit and broker publication.
    if claimed_ids:
        async with SessionLocal() as session:
            for execution_id in claimed_ids:
                execution = await session.get(ScheduledExecution, execution_id)
                if execution is None or execution.status not in {'pending', 'queued'}:
                    continue
                published_at = datetime.now(timezone.utc)
                process_scheduled_execution.apply_async(
                    args=[execution_id], task_id=f'scheduled-execution-{execution_id}',
                    queue='commands',
                )
                execution.status = 'queued'
                execution.queued_at = published_at
            await session.commit()
    return {'occurrences_published': len(claimed_ids)}


@celery_app.task(name='app.workers.tasks_schedules.process_scheduled_execution', acks_late=True)
def process_scheduled_execution(execution_id: int):
    return run_async_task(_process_scheduled_execution(execution_id))


async def _process_scheduled_execution(execution_id: int):
    async with SessionLocal() as session:
        execution = await session.scalar(select(ScheduledExecution).where(
            ScheduledExecution.id == execution_id,
        ).with_for_update())
        if execution is None or execution.status not in {'pending', 'queued'}:
            return {'execution_id': execution_id, 'status': execution.status if execution else 'missing'}
        schedule = await session.get(ScheduledTask, execution.scheduled_task_id)
        user = await session.get(User, schedule.user_id) if schedule else None
        if schedule and schedule.status == 'cancelled':
            execution.status = 'cancelled'
            execution.error = 'The schedule was cancelled before this occurrence started.'
            execution.completed_at = datetime.now(timezone.utc)
            execution.lease_until = None
            await record(
                session, None, 'scheduled_execution', execution.id,
                'SCHEDULE_EXECUTION_CANCELLED', 'scheduler',
                {'status': ['pending', 'cancelled']}, actor_type='system',
                institution_id=schedule.organization_id,
            )
            await session.commit()
            return {'execution_id': execution_id, 'status': 'cancelled'}
        if schedule is None or user is None or not user.is_active or user.status != 'active':
            execution.status = 'failed'
            execution.error = 'The schedule owner is unavailable or inactive.'
            execution.completed_at = datetime.now(timezone.utc)
            await record(
                session, None, 'scheduled_execution', execution.id,
                'SCHEDULE_EXECUTION_BLOCKED', 'scheduler',
                {'status': ['pending', 'failed']}, actor_type='system',
            )
            if schedule and schedule.notify_on_completion:
                await _enqueue_uncommanded_completion_email(
                    session, schedule, execution,
                    'The schedule owner is unavailable or inactive.',
                )
            await session.commit()
            return {'execution_id': execution_id, 'status': 'failed'}
        worker_received_at = datetime.now(timezone.utc)
        execution.status = 'running'
        execution.worker_received_at = worker_received_at
        execution.started_at = worker_received_at
        execution.attempt_count += 1
        execution.lease_until = execution.started_at + timedelta(seconds=OCCURRENCE_LEASE_SECONDS)
        await session.commit()
        try:
            from app.services.command_service import interpret
            idempotency = f'sched-{schedule.id}-{execution.id}-occurrence'
            command, plan = await interpret(
                session, user, schedule.command_text, idempotency,
                conversation_id=f'schedule-{schedule.id}',
            )
            if command is None:
                raise ValueError('Scheduled request did not produce an executable command.')
            execution = await session.get(ScheduledExecution, execution_id)
            execution.command_id = command.id
            if command.status == 'planned':
                # Scheduled commands auto-confirm: there is no human to approve
                # a scheduled mutating command. Confirm immediately and queue.
                execution.status = 'confirmed'
                command.status = 'confirmed'
                command.confirmed_by = user.id
                command.confirmed_at = datetime.now(timezone.utc)
                command.queued_at = command.confirmed_at
                command.execution_stage = 'queued'
                command.queue_name = 'commands'
                await session.commit()
                # Enqueue the command through the outbox for worker pickup
                from app.services.outbox_service import enqueue as enqueue_outbox
                await enqueue_outbox(
                    session, str(command.id), 'COMMAND_EXECUTE',
                    {'command_id': command.id},
                    f'command:{command.id}:execute:{command.plan_hash}',
                )
                execution.status = 'queued'
            elif command.status in {'confirmed', 'scheduled', 'running'}:
                execution.status = 'queued' if command.status != 'running' else 'running'
            elif command.status in TERMINAL_COMMAND_STATES:
                execution.status = command.status
                execution.completed_at = datetime.now(timezone.utc)
                if schedule.notify_on_completion:
                    await _enqueue_completion_email(
                        session, schedule, execution, command, execution.completed_at,
                    )
            execution.lease_until = None
            await record(
                session, None, 'scheduled_execution', execution.id,
                'SCHEDULE_COMMAND_CREATED', 'scheduler',
                {'command_id': [None, command.id], 'status': ['running', execution.status]},
                actor_type='system', institution_id=schedule.organization_id,
            )
            await session.commit()
            return {'execution_id': execution_id, 'command_id': command.id,
                    'status': execution.status}
        except Exception:
            logger.exception('scheduled_command_interpretation_failed', extra={
                'scheduled_execution_id': execution_id,
            })
            await session.rollback()
            failed = await session.get(ScheduledExecution, execution_id)
            if failed and failed.status not in TERMINAL_COMMAND_STATES:
                previous = failed.status
                failed.status = 'failed'
                failed.error = 'The scheduled request could not be prepared. Review it and try again.'
                failed.completed_at = datetime.now(timezone.utc)
                failed.lease_until = None
                await record(
                    session, None, 'scheduled_execution', failed.id,
                    'SCHEDULE_EXECUTION_FAILED', 'scheduler',
                    {'status': [previous, 'failed']}, actor_type='system',
                )
                schedule = await session.get(ScheduledTask, failed.scheduled_task_id)
                if schedule and schedule.notify_on_completion:
                    await _enqueue_uncommanded_completion_email(
                        session, schedule, failed,
                        'The scheduled request could not be prepared. Review it and try again.',
                    )
                await session.commit()
            return {'execution_id': execution_id, 'status': 'failed'}


@celery_app.task(name='app.workers.tasks_schedules.reconcile_scheduled_executions')
def reconcile_scheduled_executions():
    return run_async_task(_reconcile_scheduled_executions())


async def _reconcile_scheduled_executions():
    now = datetime.now(timezone.utc)
    updated_count = 0
    async with SessionLocal() as session:
        rows = list((await session.scalars(
            select(ScheduledExecution).where(
                ScheduledExecution.command_id.is_not(None),
                ScheduledExecution.status.in_(
                    ['queued', 'running', 'awaiting_approval', 'pending',
                     'succeeded', 'partially_completed', 'failed', 'blocked', 'cancelled'],
                ),
                ScheduledExecution.completed_at.is_(None),
            ).limit(200).with_for_update(skip_locked=True)
        )).all())
        for execution in rows:
            command = await session.get(CommandExecution, execution.command_id)
            if command is None:
                continue
            next_status = {
                'planned': 'awaiting_approval',
                'confirmed': 'queued',
                'scheduled': 'queued',
                'running': 'running',
                'succeeded': 'succeeded',
                'partially_completed': 'partially_completed',
                'failed': 'failed',
                'blocked': 'blocked',
                'cancelled': 'cancelled',
            }.get(command.status)
            if not next_status or next_status == execution.status:
                continue
            previous = execution.status
            execution.status = next_status
            if next_status in TERMINAL_COMMAND_STATES:
                execution.completed_at = now
                execution.lease_until = None
                execution.result = {
                    'command_id': command.id,
                    'command_status': command.status,
                    'result_summary': command.result_summary,
                }
                schedule = await session.get(ScheduledTask, execution.scheduled_task_id)
                if schedule and schedule.notify_on_completion:
                    await _enqueue_completion_email(session, schedule, execution, command, now)
            await record(
                session, None, 'scheduled_execution', execution.id,
                'SCHEDULE_EXECUTION_STATUS_UPDATED', 'scheduler',
                {'status': [previous, next_status]}, actor_type='system',
            )
            updated_count += 1
        # Recover occurrences whose worker died before attaching a command.
        expired = list((await session.scalars(
            select(ScheduledExecution).where(
                ScheduledExecution.status == 'running',
                ScheduledExecution.command_id.is_(None),
                ScheduledExecution.lease_until <= now,
            ).with_for_update(skip_locked=True).limit(100)
        )).all())
        for execution in expired:
            execution.status = 'pending'
            execution.lease_until = None
            await record(
                session, None, 'scheduled_execution', execution.id,
                'SCHEDULE_EXECUTION_RECOVERED', 'scheduler',
                {'status': ['running', 'pending']}, actor_type='system',
            )
        pending = list((await session.scalars(
            select(ScheduledExecution).where(
                ScheduledExecution.status == 'pending',
                ScheduledExecution.command_id.is_(None),
            ).limit(100)
        )).all())
        pending_ids = [row.id for row in pending]
        await session.commit()
    for execution_id in pending_ids:
        process_scheduled_execution.apply_async(
            args=[execution_id], task_id=f'scheduled-execution-recovery-{execution_id}',
            queue='commands',
        )
    return {'updated': updated_count, 'recovered': len(pending_ids)}


async def _enqueue_uncommanded_completion_email(session, schedule, execution, error):
    await _enqueue_email_delivery(
        session, schedule, execution,
        execution.status.replace('_', ' ').title(),
        escape(error),
    )


async def _enqueue_email_delivery(
    session, schedule, execution, status_label, detail_html, command_id=None,
):
    existing = await session.scalar(select(ScheduledEmailDelivery.id).where(
        ScheduledEmailDelivery.scheduled_execution_id == execution.id,
        ScheduledEmailDelivery.notification_type == 'execution_terminal',
    ))
    if existing:
        return
    recipient = await resolve_recipient(session, schedule.user_id)
    if not recipient:
        return
    settings = get_settings()
    owner = await session.get(User, schedule.user_id)
    role_path = {
        'institution': 'institution',
        'aicte_official': 'official',
        'admin': 'admin',
    }.get(owner.role if owner else None, 'login')
    result_url = (
        f"{settings.app_base_url.rstrip('/')}/{role_path}/command/results/{command_id}"
        if command_id is not None
        else f"{settings.app_base_url.rstrip('/')}/{role_path}/command"
    )
    subject = f'{schedule.name}: {status_label}'
    body = (
        f'<p>Your scheduled task <strong>{escape(schedule.name)}</strong> has finished.</p>'
        f'<p>Status: <strong>{escape(status_label)}</strong></p>'
        f'<p>{detail_html}</p>'
        f'<p>Scheduled for: {escape(execution.scheduled_for.isoformat())}</p>'
        f'<p>Started at: {escape(execution.started_at.isoformat()) if execution.started_at else "N/A"}</p>'
        f'<p>Completed at: {escape(execution.completed_at.isoformat()) if execution.completed_at else "N/A"}</p>'
        f'<p><a href="{escape(result_url, quote=True)}">Sign in to view Command Center history</a></p>'
    )
    provider = settings.email_provider if settings.email_provider in ('resend', 'smtp') else 'smtp'
    # Idempotency key: unique per execution + notification type
    idempotency_key = f'sched-email-{execution.id}-execution_terminal'
    delivery = ScheduledEmailDelivery(
        scheduled_execution_id=execution.id, user_id=schedule.user_id,
        notification_type='execution_terminal', recipient=recipient, provider=provider,
        payload={'subject': subject, 'body': body},
        status='pending', next_attempt_at=datetime.now(timezone.utc),
        idempotency_key=idempotency_key,
    )
    session.add(delivery)
    await session.flush()
    execution.notification_enqueued_at = datetime.now(timezone.utc)
    await record(
        session, None, 'scheduled_email_delivery', delivery.id,
        'SCHEDULE_EMAIL_QUEUED', 'scheduler',
        {'status': [None, 'pending'], 'recipient': [None, recipient],
         'provider': [None, provider]},
        actor_type='system', institution_id=schedule.organization_id,
    )


async def _enqueue_completion_email(session, schedule, execution, command, now):
    status_label = execution.status.replace('_', ' ').title()
    detail = (
        f'<strong>{escape(command.result_summary)}</strong>'
        if command.result_summary
        else 'The command reached a terminal status.'
    )
    await _enqueue_email_delivery(
        session, schedule, execution, status_label, detail, command_id=command.id,
    )


@celery_app.task(name='app.workers.tasks_schedules.dispatch_scheduled_emails', acks_late=True)
def dispatch_scheduled_emails():
    return run_async_task(_dispatch_scheduled_emails())


async def _dispatch_scheduled_emails():
    now = datetime.now(timezone.utc)
    sent = retried = failed = uncertain = 0
    async with SessionLocal() as session:
        # Recover expired sending leases -> uncertain (not resent automatically)
        expired = list((await session.scalars(
            select(ScheduledEmailDelivery).where(
                ScheduledEmailDelivery.status == 'sending',
                ScheduledEmailDelivery.lease_until <= now,
            ).with_for_update(skip_locked=True).limit(100)
        )).all())
        for delivery in expired:
            delivery.status = 'uncertain'
            delivery.error = 'Provider outcome uncertain after worker lease expired; not resent automatically.'
            delivery.email_failed_at = now
            delivery.lease_until = None
            uncertain += 1
            await record(
                session, None, 'scheduled_email_delivery', delivery.id,
                'SCHEDULE_EMAIL_UNCERTAIN', 'scheduler',
                {'status': ['sending', 'uncertain']}, actor_type='system',
            )

        # Process ALL pending/failed due emails (not just one)
        rows = list((await session.scalars(
            select(ScheduledEmailDelivery).where(
                ScheduledEmailDelivery.status.in_(['pending', 'failed']),
                ScheduledEmailDelivery.next_attempt_at <= now,
            ).order_by(ScheduledEmailDelivery.next_attempt_at, ScheduledEmailDelivery.id)
            .limit(50).with_for_update(skip_locked=True)
        )).all())
        if not rows:
            await session.commit()
            return {'sent': sent, 'retried': retried, 'failed': failed, 'uncertain': uncertain}

        from app.integrations.email_client import send_email_result

        for delivery in rows:
            old_status = delivery.status
            delivery.status = 'sending'
            delivery.attempt_count += 1
            delivery.notification_worker_started_at = now
            delivery.lease_until = now + timedelta(seconds=EMAIL_LEASE_SECONDS)
            recipient = delivery.recipient
            payload = delivery.payload
            await record(
                session, None, 'scheduled_email_delivery', delivery.id,
                'SCHEDULE_EMAIL_ATTEMPT', 'scheduler',
                {'status': [old_status, 'sending'],
                 'attempt_count': [delivery.attempt_count - 1, delivery.attempt_count]},
                actor_type='system',
            )
            await session.commit()

            delivery.resend_request_started_at = datetime.now(timezone.utc)
            await session.commit()

            result = await send_email_result(
                recipient, payload['subject'], payload['body'],
            )
            delivery.resend_response_received_at = datetime.now(timezone.utc)

            delivery = await session.get(ScheduledEmailDelivery, delivery.id)
            previous = delivery.status
            delivery.lease_until = None

            if result.get('accepted'):
                delivery.status = 'sent'
                delivery.email_accepted_at = datetime.now(timezone.utc)
                delivery.sent_at = datetime.now(timezone.utc)
                execution = await session.get(ScheduledExecution, delivery.scheduled_execution_id)
                if execution:
                    execution.notification_sent_at = delivery.sent_at
                delivery.provider_message_id = result.get('message_id')
                delivery.error = None
                sent += 1
            else:
                delivery.error = result.get('error', 'Email provider did not accept the notification.')
                is_retryable = result.get('retryable', True)
                # Permanent failures (bad key, bad sender, bad recipient) should not retry
                if not is_retryable:
                    delivery.status = 'dead'
                    delivery.email_failed_at = datetime.now(timezone.utc)
                    failed += 1
                elif delivery.attempt_count < MAX_EMAIL_ATTEMPTS:
                    delivery.status = 'failed'
                    delivery.next_attempt_at = datetime.now(timezone.utc) + timedelta(
                        seconds=min(2 ** delivery.attempt_count, 3600),
                    )
                    retried += 1
                else:
                    delivery.status = 'dead'
                    delivery.email_failed_at = datetime.now(timezone.utc)
                    failed += 1

            await record(
                session, None, 'scheduled_email_delivery', delivery.id,
                'SCHEDULE_EMAIL_DELIVERY_UPDATED', 'scheduler',
                {'status': [previous, delivery.status],
                 'provider_message_id': [None, delivery.provider_message_id]},
                actor_type='system',
            )
            await session.commit()
    return {'sent': sent, 'retried': retried, 'failed': failed, 'uncertain': uncertain}
