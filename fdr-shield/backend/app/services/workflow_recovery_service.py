"""In-process safety net for durable workflow execution.

Celery workers and Celery Beat remain the primary execution/dispatch path. If a
deployment is missing a worker/Beat consumer, a broker message is lost, or all
workers are temporarily unavailable, web processes use the same durable
workflow claim/lease transitions to continue active FDR verification. Database
row locks and per-node leases make concurrent workers and fallback attempts safe.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.enums import ExecutionState
from app.models.document import Document
from app.models.workflow import WorkflowInstance

logger = logging.getLogger(__name__)

ACTIVE_EXECUTION_STATES = (
    ExecutionState.NOT_STARTED.value,
    ExecutionState.RUNNING.value,
    ExecutionState.RETRYING.value,
)
_recovery_task: asyncio.Task | None = None
STALE_RECOVERY_SECONDS = 10.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def run_due_workflows_once(
    *,
    limit: int = 10,
    grace_seconds: float | None = None,
    concurrency: int | None = None,
) -> int:
    """Continue active workflows that are idle and not held by a live worker."""
    settings = get_settings()
    if grace_seconds is None:
        grace_seconds = max(0.0, float(settings.inprocess_workflow_recovery_grace_seconds))
    if concurrency is None:
        concurrency = max(1, int(settings.inprocess_workflow_recovery_concurrency))
    now = _utcnow()
    cutoff = now - timedelta(seconds=grace_seconds)

    async with SessionLocal() as session:
        rows = list(
            (
                await session.execute(
                    select(
                        WorkflowInstance.id,
                        WorkflowInstance.execution_state,
                        WorkflowInstance.current_node,
                    )
                    .where(
                        WorkflowInstance.execution_state.in_(ACTIVE_EXECUTION_STATES),
                        or_(
                            WorkflowInstance.worker_lease_until.is_(None),
                            WorkflowInstance.worker_lease_until <= now,
                        ),
                        or_(
                            WorkflowInstance.next_wake_at.is_(None),
                            WorkflowInstance.next_wake_at <= now,
                        ),
                        or_(
                            WorkflowInstance.updated_at.is_(None),
                            WorkflowInstance.updated_at <= cutoff,
                            WorkflowInstance.current_node.is_(None),
                        ),
                    )
                    .order_by(WorkflowInstance.updated_at, WorkflowInstance.id)
                    .limit(max(limit, limit * 10))
                )
            ).all()
        )
        due: list[int] = []
        for workflow_id, state, current_node in rows:
            if state == ExecutionState.NOT_STARTED.value:
                instance = await session.get(WorkflowInstance, workflow_id)
                if instance is None:
                    continue
                has_scan = await session.scalar(
                    select(Document.id)
                    .where(
                        Document.fdr_id == instance.fdr_id,
                        Document.doc_type == 'fdr_scan',
                    )
                    .limit(1)
                )
                if not has_scan:
                    continue
            if state in {ExecutionState.RUNNING.value, ExecutionState.RETRYING.value}:
                # A persisted current node with no lease is an orphan only
                # after its last update has passed the recovery grace.
                if current_node is not None:
                    updated = await session.scalar(
                        select(WorkflowInstance.updated_at).where(
                            WorkflowInstance.id == workflow_id,
                        )
                    )
                    if updated is not None:
                        if updated.tzinfo is None:
                            updated = updated.replace(tzinfo=timezone.utc)
                        if updated > cutoff:
                            continue
            due.append(int(workflow_id))
            if len(due) >= limit:
                break

    if not due:
        return 0

    from app.workers.tasks_workflow import _process_workflow

    semaphore = asyncio.Semaphore(concurrency)

    async def _run(workflow_id: int) -> int:
        async with semaphore:
            try:
                # The workflow's own row lock and worker lease arbitrate with
                # Celery workers and other web replicas at claim time.
                await _process_workflow(workflow_id)
                return 1
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    'In-process workflow recovery failed workflow=%s', workflow_id,
                )
                return 0

    results = await asyncio.gather(*(_run(workflow_id) for workflow_id in due))
    return sum(results)


async def workflow_recovery_loop() -> None:
    """Periodically recover stale leases/wakes and continue idle workflows."""
    settings = get_settings()
    interval = max(0.5, float(settings.inprocess_workflow_recovery_interval_seconds))
    recovery_ticks = max(1, int(round(STALE_RECOVERY_SECONDS / interval)))
    tick = 0
    while True:
        try:
            if tick <= 0:
                from app.workers.tasks_workflow import _recover_expired_leases
                await _recover_expired_leases()
                tick = recovery_ticks
            tick -= 1
            await run_due_workflows_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('In-process workflow recovery loop iteration failed.')
        await asyncio.sleep(interval)


def start_workflow_recovery_task() -> asyncio.Task | None:
    global _recovery_task
    settings = get_settings()
    if (
        not settings.inprocess_workflow_recovery_enabled
        or settings.celery_task_always_eager
    ):
        return None
    if _recovery_task is not None and not _recovery_task.done():
        return _recovery_task
    _recovery_task = asyncio.create_task(
        workflow_recovery_loop(),
        name='workflow-inprocess-recovery',
    )
    return _recovery_task


async def stop_workflow_recovery_task() -> None:
    global _recovery_task
    task = _recovery_task
    _recovery_task = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
