"""Operation Agent tool handlers - recovery tools (state-changing).

These tools perform recovery actions on failed/stuck tasks and services.
All require admin authorization and may require confirmation.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ExecutionState
from app.models.workflow import (
    OutboxEvent, WorkflowInstance, WorkflowNodeExecution,
    NotificationDeliveryAttempt, ScheduledExecution,
)
from app.models.notification import Notification
from app.services.audit_service import record as audit_record
from app.services.operation_tools.dispatcher import DispatchResult


# ---------------------------------------------------------------------------
# Recovery tool handlers
# ---------------------------------------------------------------------------

async def handle_retry_failed_task(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    task_id = arguments.get('task_id', '')
    workflow_id = arguments.get('workflow_id')

    # Look up the failed node execution
    query = select(WorkflowNodeExecution).where(
        WorkflowNodeExecution.status == 'failed'
    )
    if workflow_id:
        query = query.where(WorkflowNodeExecution.workflow_instance_id == workflow_id)

    node = await session.scalar(query.order_by(WorkflowNodeExecution.id.desc()).limit(1))
    if not node:
        return DispatchResult(
            success=False,
            tool_name='retry_failed_task',
            status='not_found',
            error=f'No failed task found with ID {task_id}',
        )

    # Retry: reset status to pending, increment attempt
    previous_status = node.status
    node.status = 'pending'
    node.attempt = (node.attempt or 0) + 1
    node.started_at = None
    node.finished_at = None
    node.error_message = None
    node.error_code = None
    node.error_class = None
    await session.flush()

    await audit_record(
        session, actor.id, 'workflow_node_execution', node.id,
        'TASK_RETRIED', '',
        {'status': [previous_status, 'pending'], 'attempt': [node.attempt - 1, node.attempt]},
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='retry_failed_task',
        status='completed',
        data={
            'retried': True,
            'new_attempt_id': node.id,
            'status': 'pending',
            'task_id': task_id,
            'workflow_id': workflow_id or node.workflow_instance_id,
        },
        source_references=[{'type': 'workflow_node', 'reference': str(node.id)}],
    )


async def handle_recover_stuck_task(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    workflow_id = arguments.get('workflow_id')
    force = arguments.get('force', False)

    if not workflow_id:
        return DispatchResult(
            success=False,
            tool_name='recover_stuck_task',
            status='invalid_arguments',
            error='workflow_id is required',
        )

    workflow = await session.get(WorkflowInstance, workflow_id)
    if not workflow:
        return DispatchResult(
            success=False,
            tool_name='recover_stuck_task',
            status='not_found',
            error=f'Workflow {workflow_id} not found',
        )

    previous_state = workflow.execution_state

    # Recover: clear expired lease, reset to not_started or running
    if workflow.execution_state in ('running', 'retrying') and not force:
        return DispatchResult(
            success=False,
            tool_name='recover_stuck_task',
            status='blocked',
            error=f'Workflow is in {previous_state} state. Use force=true to override.',
        )

    workflow.execution_state = 'not_started'
    workflow.worker_lease_until = None
    workflow.next_wake_at = None
    await session.flush()

    await audit_record(
        session, actor.id, 'workflow_instance', workflow.id,
        'TASK_RECOVERED', '',
        {'execution_state': [previous_state, workflow.execution_state]},
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='recover_stuck_task',
        status='completed',
        data={
            'recovered': True,
            'workflow_id': workflow_id,
            'previous_state': previous_state,
            'new_state': workflow.execution_state,
        },
        source_references=[{'type': 'workflow_instance', 'reference': str(workflow_id)}],
    )


async def handle_recover_expired_task_lease(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    queue_name = arguments.get('queue_name', 'celery')
    limit = min(arguments.get('limit', 50), 200)

    # Find workflows with expired leases
    expired = list((await session.scalars(
        select(WorkflowInstance).where(
            WorkflowInstance.worker_lease_until.is_not(None),
            WorkflowInstance.worker_lease_until <= now,
            WorkflowInstance.execution_state.in_(['running', 'retrying']),
        ).limit(limit)
    )).all())

    recovered = []
    for wf in expired:
        wf.worker_lease_until = None
        wf.execution_state = 'not_started'
        recovered.append({
            'workflow_id': wf.id,
            'fdr_id': wf.fdr_id,
            'previous_state': 'running',
            'new_state': 'not_started',
        })
        await audit_record(
            session, actor.id, 'workflow_instance', wf.id,
            'LEASE_RECOVERED', '',
            {'worker_lease_until': [str(wf.worker_lease_until), None]},
        )

    if recovered:
        await session.commit()

    return DispatchResult(
        success=True,
        tool_name='recover_expired_task_lease',
        status='completed',
        data={
            'recovered_count': len(recovered),
            'tasks': recovered,
            'queue_name': queue_name,
        },
    )


async def handle_retry_failed_notification(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    attempt_id = arguments.get('attempt_id')
    if not attempt_id:
        return DispatchResult(
            success=False,
            tool_name='retry_failed_notification',
            status='invalid_arguments',
            error='attempt_id is required',
        )

    attempt = await session.get(NotificationDeliveryAttempt, attempt_id)
    if not attempt:
        return DispatchResult(
            success=False,
            tool_name='retry_failed_notification',
            status='not_found',
            error=f'Notification attempt {attempt_id} not found',
        )

    if attempt.status not in ('failed', 'uncertain'):
        return DispatchResult(
            success=False,
            tool_name='retry_failed_notification',
            status='blocked',
            error=f'Attempt status is {attempt.status}, not failed/uncertain',
        )

    attempt.status = 'pending'
    attempt.attempt_no = (attempt.attempt_no or 0) + 1
    attempt.error = None
    await session.flush()

    await audit_record(
        session, actor.id, 'notification_delivery_attempt', attempt.id,
        'NOTIFICATION_RETRIED', '',
        {'status': [attempt.status, 'pending']},
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='retry_failed_notification',
        status='completed',
        data={
            'retried': True,
            'attempt_id': attempt_id,
            'status': 'pending',
        },
    )


async def handle_recover_failed_scheduled_job(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    execution_id = arguments.get('scheduled_execution_id')
    if not execution_id:
        return DispatchResult(
            success=False,
            tool_name='recover_failed_scheduled_job',
            status='invalid_arguments',
            error='scheduled_execution_id is required',
        )

    execution = await session.get(ScheduledExecution, execution_id)
    if not execution:
        return DispatchResult(
            success=False,
            tool_name='recover_failed_scheduled_job',
            status='not_found',
            error=f'Scheduled execution {execution_id} not found',
        )

    if execution.status not in ('failed', 'blocked'):
        return DispatchResult(
            success=False,
            tool_name='recover_failed_scheduled_job',
            status='blocked',
            error=f'Execution status is {execution.status}, not failed/blocked',
        )

    execution.status = 'pending'
    execution.attempt_count = (execution.attempt_count or 0) + 1
    execution.error = None
    await session.flush()

    await audit_record(
        session, actor.id, 'scheduled_execution', execution.id,
        'SCHEDULED_JOB_RECOVERED', '',
        {'status': [execution.status, 'pending']},
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='recover_failed_scheduled_job',
        status='completed',
        data={
            'recovered': True,
            'execution_id': execution_id,
            'status': 'pending',
        },
    )


async def handle_requeue_eligible_task(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    outbox_id = arguments.get('outbox_id')
    if not outbox_id:
        return DispatchResult(
            success=False,
            tool_name='requeue_eligible_task',
            status='invalid_arguments',
            error='outbox_id is required',
        )

    event = await session.get(OutboxEvent, outbox_id)
    if not event:
        return DispatchResult(
            success=False,
            tool_name='requeue_eligible_task',
            status='not_found',
            error=f'Outbox event {outbox_id} not found',
        )

    if event.status != 'dead':
        return DispatchResult(
            success=False,
            tool_name='requeue_eligible_task',
            status='blocked',
            error=f'Event status is {event.status}, not dead',
        )

    event.status = 'pending'
    event.attempts = 0
    event.locked_until = None
    event.last_error = None
    event.next_attempt_at = datetime.now(timezone.utc)
    await session.flush()

    await audit_record(
        session, actor.id, 'outbox_event', event.id,
        'OUTBOX_REQUEUED', '',
        {'status': ['dead', 'pending'], 'attempts': [event.attempts, 0]},
    )
    await session.commit()

    return DispatchResult(
        success=True,
        tool_name='requeue_eligible_task',
        status='completed',
        data={
            'requeued': True,
            'outbox_id': outbox_id,
            'status': 'pending',
        },
    )


async def handle_recover_worker_execution(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    worker_identity = arguments.get('worker_identity', '')
    queue_name = arguments.get('queue_name', 'celery')

    # Clear stale leases for workflows assigned to this worker
    cleared = 0
    if worker_identity:
        result = await session.execute(
            select(WorkflowInstance).where(
                WorkflowInstance.worker_identity == worker_identity,
                WorkflowInstance.execution_state.in_(['running', 'retrying']),
            )
        )
        for wf in result.scalars().all():
            wf.worker_lease_until = None
            wf.execution_state = 'not_started'
            cleared += 1
        await session.commit()

    return DispatchResult(
        success=True,
        tool_name='recover_worker_execution',
        status='completed',
        data={
            'recovered': True,
            'worker': worker_identity,
            'tasks_reassigned': cleared,
            'queue_name': queue_name,
        },
    )


async def handle_recover_queue_processing(
    session: AsyncSession, actor: Any, arguments: dict[str, Any]
) -> DispatchResult:
    queue_name = arguments.get('queue_name', 'celery')
    limit = min(arguments.get('limit', 100), 500)

    # Dispatch pending outbox events
    pending = list((await session.scalars(
        select(OutboxEvent).where(
            OutboxEvent.status == 'pending',
        ).order_by(OutboxEvent.next_attempt_at.asc()).limit(limit)
    )).all())

    dispatched = []
    for event in pending:
        event.status = 'processing'
        event.locked_until = None
        dispatched.append({
            'outbox_id': event.id,
            'event_type': event.event_type,
            'aggregate_id': event.aggregate_id,
        })

    if dispatched:
        await session.commit()

    return DispatchResult(
        success=True,
        tool_name='recover_queue_processing',
        status='completed',
        data={
            'dispatched_count': len(dispatched),
            'queue': queue_name,
            'tasks': dispatched,
        },
    )


# Register recovery handlers
from app.services.operation_tools.dispatcher import register_tool_handler as _reg

_reg('retry_failed_task', handle_retry_failed_task)
_reg('recover_stuck_task', handle_recover_stuck_task)
_reg('recover_expired_task_lease', handle_recover_expired_task_lease)
_reg('retry_failed_notification', handle_retry_failed_notification)
_reg('recover_failed_scheduled_job', handle_recover_failed_scheduled_job)
_reg('requeue_eligible_task', handle_requeue_eligible_task)
_reg('recover_worker_execution', handle_recover_worker_execution)
_reg('recover_queue_processing', handle_recover_queue_processing)
