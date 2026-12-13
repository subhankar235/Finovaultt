"""Background execution for confirmed allowlisted Command Center plans."""
from datetime import datetime, timezone
from sqlalchemy import or_, select
from .celery_app import celery_app, run_async_task
from app.core.database import SessionLocal
from app.models.workflow import CommandExecution
from app.services.command_service import execute
from app.services.outbox_service import enqueue


@celery_app.task(name='app.workers.tasks_commands.process_command',acks_late=True)
def process_command(command_id: int):
    return run_async_task(_run(command_id))


async def _run(command_id: int):
    async with SessionLocal() as session:
        await execute(session,command_id)
        await session.commit()
        command=await session.get(CommandExecution,command_id)
        return {'command_id':command_id,'status':command.status if command else 'missing'}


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
        await session.commit()
        return {
            'expired_commands': len(rows),
            'due_scheduled_commands': len(due_scheduled),
            'recovery_events_queued': queued,
        }
