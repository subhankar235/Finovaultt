"""Background execution for confirmed allowlisted Command Center plans."""
import logging
import os
from datetime import datetime, timedelta, timezone
from sqlalchemy import or_, select
from .celery_app import celery_app, run_async_task
from app.core.database import SessionLocal
from app.core.enums import ExecutionState
from app.models.workflow import CommandExecution, CommandWorkflowReference, WorkflowInstance
from app.services.command_service import execute
from app.services.outbox_service import enqueue
from app.services.audit_service import record

logger = logging.getLogger(__name__)
UNCLAIMED_COMMAND_SECONDS = 30
MAX_DISPATCH_RECOVERIES = 10


@celery_app.task(name='app.workers.tasks_commands.process_command',acks_late=True)
def process_command(command_id: int):
    return run_async_task(_run(command_id))


async def _run(command_id: int):
    started = datetime.now(timezone.utc)
    try:
        async with SessionLocal() as session:
            await execute(session, command_id)
            await session.commit()
            command = await session.get(CommandExecution, command_id)
            if command and command.status == 'running' and command.execution_stage == 'waiting_workflows':
                from app.workers.tasks_workflow import _process_workflow
                references = list((await session.scalars(
                    select(CommandWorkflowReference).where(
                        CommandWorkflowReference.command_id == command_id
                    )
                )).all())
                terminal = {
                    'completed',
                    ExecutionState.FAILED.value,
                    ExecutionState.BLOCKED.value,
                    ExecutionState.CANCELLED.value,
                    ExecutionState.WAITING_HUMAN.value,
                    ExecutionState.WAITING_EVENT.value,
                }
                for reference in references:
                    workflow = await session.get(
                        WorkflowInstance, reference.workflow_instance_id
                    )
                    if workflow is None:
                        continue
                    for _ in range(20):
                        await session.refresh(workflow)
                        if workflow.execution_state in terminal:
                            break
                        await _process_workflow(workflow.id)
                        await session.refresh(workflow)
                        if workflow.execution_state in terminal:
                            break
                await session.commit()
                if command.status == 'running' and command.execution_stage == 'waiting_workflows':
                    await execute(session, command_id)
                    await session.commit()
            command = await session.get(CommandExecution, command_id)
            logger.info('command_worker_finished', extra={
                'command_id': command_id,
                'execution_stage': command.execution_stage if command else 'missing',
                'status': command.status if command else 'missing',
                'execution_duration_ms': int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
                'worker_identity': f'{os.getenv("HOSTNAME", "worker")}:{os.getpid()}',
            })
            return {'command_id': command_id, 'status': command.status if command else 'missing'}
    except Exception:
        logger.exception('command_worker_failed', extra={
            'command_id': command_id,
            'execution_stage': 'worker_exception',
            'worker_identity': f'{os.getenv("HOSTNAME", "worker")}:{os.getpid()}',
            'execution_duration_ms': int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
        })
        raise


@celery_app.task(name='app.workers.tasks_commands.recover_expired_commands')
def recover_expired_commands():
    return run_async_task(_recover_expired_commands())


async def _recover_expired_commands():
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        rows = list((await session.scalars(
            select(CommandExecution)
            .where(
                CommandExecution.status == 'running',
                or_(CommandExecution.worker_lease_until.is_(None),
                    CommandExecution.worker_lease_until <= now),
            )
            .order_by(CommandExecution.updated_at)
            .limit(50)
            .with_for_update(skip_locked=True)
        )).all())
        queued = 0
        for command in rows:
            lease_marker = command.worker_lease_until.isoformat() if command.worker_lease_until else 'unleased'
            inserted = await enqueue(
                session, str(command.id), 'COMMAND_EXECUTE',
                {'command_id': command.id, 'recovery': True},
                f'command:{command.id}:recover:{lease_marker}',
            )
            queued += int(inserted)
        due_scheduled = list((await session.scalars(
            select(CommandExecution)
            .where(
                CommandExecution.status == 'scheduled',
                CommandExecution.scheduled_at <= now,
            )
            .order_by(CommandExecution.scheduled_at, CommandExecution.id)
            .limit(50)
            .with_for_update(skip_locked=True)
        )).all())
        recovery_bucket = int(now.timestamp()) // 30
        for command in due_scheduled:
            inserted = await enqueue(
                session, str(command.id), 'COMMAND_EXECUTE',
                {'command_id': command.id, 'scheduled_followup': True},
                f'command:{command.id}:scheduled-recover:{recovery_bucket}',
            )
            queued += int(inserted)
        # An outbox row marked sent only proves the broker accepted publication;
        # it does not prove a worker claimed the command. Re-publish stale queued
        # commands with a bounded, idempotent recovery key.
        unclaimed_before = now - timedelta(seconds=UNCLAIMED_COMMAND_SECONDS)
        unclaimed = list((await session.scalars(
            select(CommandExecution)
            .where(
                CommandExecution.status == 'confirmed',
                or_(
                    CommandExecution.queued_at <= unclaimed_before,
                    (CommandExecution.queued_at.is_(None)
                     & (CommandExecution.confirmed_at <= unclaimed_before)),
                ),
                CommandExecution.worker_lease_until.is_(None),
            )
            .order_by(CommandExecution.queued_at, CommandExecution.id)
            .limit(100)
            .with_for_update(skip_locked=True)
        )).all())
        failed_unclaimed = 0
        recovery_bucket = int(now.timestamp()) // UNCLAIMED_COMMAND_SECONDS
        for command in unclaimed:
            if command.dispatch_recovery_attempts >= MAX_DISPATCH_RECOVERIES:
                previous = command.status
                command.status = 'failed'
                command.execution_stage = 'failed'
                command.result_summary = (
                    'The command could not be started because no worker claimed it after '
                    f'{MAX_DISPATCH_RECOVERIES} delivery attempts. Please retry or contact support '
                    f'with command #{command.id}.'
                )
                await record(
                    session, None, 'command', command.id, 'COMMAND_DISPATCH_EXHAUSTED',
                    'scheduler', {
                        'status': [previous, 'failed'],
                        'dispatch_recovery_attempts': [
                            command.dispatch_recovery_attempts,
                            command.dispatch_recovery_attempts,
                        ],
                    }, actor_type='system',
                )
                failed_unclaimed += 1
                continue
            inserted = await enqueue(
                session, str(command.id), 'COMMAND_EXECUTE',
                {'command_id': command.id, 'recovery': True},
                f'command:{command.id}:unclaimed-recover:{recovery_bucket}',
            )
            if inserted:
                previous_stage = command.execution_stage
                command.dispatch_recovery_attempts += 1
                command.execution_stage = 'dispatch_recovery'
                queued += 1
                await record(
                    session, None, 'command', command.id, 'COMMAND_DISPATCH_RECOVERED',
                    'scheduler', {
                        'execution_stage': [previous_stage, 'dispatch_recovery'],
                        'dispatch_recovery_attempts': [
                            command.dispatch_recovery_attempts - 1,
                            command.dispatch_recovery_attempts,
                        ],
                    }, actor_type='system',
                )
        await session.commit()
        if unclaimed or rows or due_scheduled:
            logger.warning('command_recovery_scan', extra={
                'execution_stage': 'recovery',
                'expired_running': len(rows),
                'due_scheduled': len(due_scheduled),
                'unclaimed_confirmed': len(unclaimed),
                'recovery_events_queued': queued,
                'failed_unclaimed': failed_unclaimed,
            })
        return {
            'expired_commands': len(rows),
            'due_scheduled_commands': len(due_scheduled),
            'unclaimed_confirmed_commands': len(unclaimed),
            'failed_unclaimed_commands': failed_unclaimed,
            'recovery_events_queued': queued,
        }
