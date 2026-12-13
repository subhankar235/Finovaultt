"""Durable association and completion handling for async command capabilities."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ExecutionState
from app.models.workflow import (
    CommandExecution, CommandWorkflowReference,
    VerificationRun, WorkflowInstance,
)
from app.services.audit_service import record
from app.services.outbox_service import enqueue


async def attach_workflow_references(
    session: AsyncSession,
    command: CommandExecution,
    task_id: str,
    tool_name: str,
    result: dict,
) -> list[CommandWorkflowReference]:
    """Persist references returned by a registered asynchronous capability."""
    references = result.get('workflow_references')
    if not isinstance(references, list) or not references:
        raise ValueError(
            f'Asynchronous capability {tool_name} returned no workflow references.'
        )

    saved: list[CommandWorkflowReference] = []
    for reference in references:
        if not isinstance(reference, dict):
            raise ValueError('Asynchronous capability returned an invalid workflow reference.')
        workflow_id = reference.get('workflow_id')
        if not isinstance(workflow_id, int):
            raise ValueError('Asynchronous capability returned a missing workflow ID.')
        workflow = await session.get(WorkflowInstance, workflow_id)
        if workflow is None:
            raise ValueError('Asynchronous capability referenced a missing workflow.')
        row = await session.scalar(select(CommandWorkflowReference).where(
            CommandWorkflowReference.command_id == command.id,
            CommandWorkflowReference.task_id == task_id,
            CommandWorkflowReference.workflow_instance_id == workflow_id,
        ).with_for_update())
        if row is None:
            row = CommandWorkflowReference(
                command_id=command.id,
                task_id=task_id,
                workflow_instance_id=workflow_id,
                workflow_type=reference.get('workflow_type') or tool_name,
                external_reference=reference.get('external_reference'),
                current_status=workflow.execution_state,
            )
            session.add(row)
            await session.flush()
            await record(
                session, command.user_id, 'command_workflow_reference', row.id,
                'COMMAND_WORKFLOW_LINKED', '',
                {
                    'command_id': [None, command.id],
                    'task_id': [None, task_id],
                    'workflow_instance_id': [None, workflow_id],
                    'current_status': [None, row.current_status],
                },
                actor_type='system',
            )
        saved.append(row)
    return saved


async def mark_workflow_reference_finished(
    session: AsyncSession,
    workflow_id: int,
    *,
    terminal_status: str | None = None,
) -> int:
    """Update command links and enqueue a same-command resume when all are done."""
    workflow = await session.get(WorkflowInstance, workflow_id)
    if workflow is None:
        return 0

    state = terminal_status or workflow.execution_state
    if state in {ExecutionState.FAILED.value, ExecutionState.BLOCKED.value,
                 ExecutionState.CANCELLED.value}:
        reference_status = state
    elif state in {
        ExecutionState.COMPLETED.value,
        ExecutionState.WAITING_HUMAN.value,
        ExecutionState.WAITING_EVENT.value,
    }:
        # The FDR workflow routes the verified evidence to a human decision gate.
        # That is terminal for automated extraction/comparison, not an authenticity
        # or official-approval claim.
        reference_status = 'completed'
    else:
        return 0

    references = list((await session.scalars(select(CommandWorkflowReference).where(
        CommandWorkflowReference.workflow_instance_id == workflow_id,
    ).with_for_update())).all())
    updated_commands: set[int] = set()
    for reference in references:
        if reference.current_status == reference_status:
            continue
        previous = reference.current_status
        verification = await session.scalar(select(VerificationRun).where(
            VerificationRun.fdr_id == workflow.fdr_id,
            VerificationRun.idempotency_key.like(
                f'workflow:{workflow.id}:node:validate_fields:%'
            ),
        ).order_by(VerificationRun.created_at.desc()).limit(1))
        reference.current_status = reference_status
        reference.result_reference = {
            'workflow_id': workflow_id,
            'workflow_status': state,
            'verification_run_id': verification.id if verification else None,
        }
        reference.updated_at = datetime.now(timezone.utc)
        await record(
            session, None, 'command_workflow_reference', reference.id,
            'COMMAND_WORKFLOW_STATUS_CHANGED', '',
            {
                'current_status': [previous, reference_status],
                'result_reference': [None, reference.result_reference],
            },
            actor_type='system',
        )
        updated_commands.add(reference.command_id)

    for command_id in updated_commands:
        command = await session.scalar(select(CommandExecution).where(
            CommandExecution.id == command_id,
        ).with_for_update())
        if command is None or command.status != 'running':
            continue
        rows = list((await session.scalars(select(CommandWorkflowReference).where(
            CommandWorkflowReference.command_id == command_id,
        ))).all())
        if rows and all(row.current_status in {
            'completed', ExecutionState.FAILED.value, ExecutionState.BLOCKED.value,
            ExecutionState.CANCELLED.value,
        } for row in rows):
            await enqueue(
                session, str(command_id), 'COMMAND_RESUME',
                {'command_id': command_id, 'workflow_id': workflow_id},
                f'command:{command_id}:workflow-resume:{workflow_id}',
            )
    return len(references)


async def update_workflow_reference_progress(
    session: AsyncSession, workflow_id: int,
) -> int:
    """Mirror an active FDR workflow state to its linked command references."""
    workflow = await session.get(WorkflowInstance, workflow_id)
    if workflow is None:
        return 0
    references = list((await session.scalars(select(CommandWorkflowReference).where(
        CommandWorkflowReference.workflow_instance_id == workflow_id,
    ).with_for_update())).all())
    for reference in references:
        if reference.current_status == workflow.execution_state:
            continue
        previous = reference.current_status
        reference.current_status = workflow.execution_state
        reference.updated_at = datetime.now(timezone.utc)
        await record(
            session, None, 'command_workflow_reference', reference.id,
            'COMMAND_WORKFLOW_STATUS_CHANGED', '',
            {'current_status': [previous, workflow.execution_state]},
            actor_type='system',
        )
    return len(references)


async def enqueue_resume_if_ready(
    session: AsyncSession, command_id: int,
) -> bool:
    """Close the race where the workflow finishes just before command suspension."""
    references = list((await session.scalars(select(CommandWorkflowReference).where(
        CommandWorkflowReference.command_id == command_id,
    ).order_by(CommandWorkflowReference.id))).all())
    terminal = {'completed', ExecutionState.FAILED.value, ExecutionState.BLOCKED.value,
                ExecutionState.CANCELLED.value}
    if not references or any(row.current_status not in terminal for row in references):
        return False
    workflow_id = references[-1].workflow_instance_id
    return await enqueue(
        session, str(command_id), 'COMMAND_RESUME',
        {'command_id': command_id, 'workflow_id': workflow_id},
        f'command:{command_id}:workflow-resume-after-suspend:{workflow_id}',
    )


async def get_command_workflow_references(
    session: AsyncSession, command_id: int,
) -> list[dict]:
    rows = list((await session.scalars(select(CommandWorkflowReference).where(
        CommandWorkflowReference.command_id == command_id,
    ).order_by(CommandWorkflowReference.id))).all())
    return [{
        'task_id': row.task_id,
        'workflow_id': row.workflow_instance_id,
        'workflow_type': row.workflow_type,
        'external_reference': row.external_reference,
        'status': row.current_status,
        'result_reference': row.result_reference,
    } for row in rows]


async def finalize_waiting_command(
    session: AsyncSession, command: CommandExecution,
) -> bool:
    """Collect durable workflow evidence and prepare the original command to resume."""
    references = list((await session.scalars(select(CommandWorkflowReference).where(
        CommandWorkflowReference.command_id == command.id,
    ).order_by(CommandWorkflowReference.id))).all())
    terminal = {'completed', ExecutionState.FAILED.value, ExecutionState.BLOCKED.value,
                ExecutionState.CANCELLED.value}
    if not references or any(ref.current_status not in terminal for ref in references):
        return False

    from app.models.fdr import FDR

    results_by_task: dict[str, list[dict]] = {}
    for reference in references:
        workflow = await session.get(WorkflowInstance, reference.workflow_instance_id)
        if workflow is None:
            result = {'workflow_id': reference.workflow_instance_id, 'status': 'missing'}
        else:
            verification = await session.scalar(select(VerificationRun).where(
                VerificationRun.fdr_id == workflow.fdr_id,
                VerificationRun.idempotency_key.like(
                    f'workflow:{workflow.id}:node:validate_fields:%'
                ),
            ).order_by(VerificationRun.created_at.desc()).limit(1))
            fdr = await session.get(FDR, workflow.fdr_id)
            result = {
                'workflow_id': workflow.id,
                'fdr_id': workflow.fdr_id,
                'fdr_number': fdr.fdr_number if fdr else None,
                'workflow_status': workflow.execution_state,
                'status': reference.current_status,
                'verification': ({
                    'verification_run_id': verification.id,
                    'verification_level': verification.verification_level,
                    'extracted_fields': verification.extracted_fields,
                    'bank_result': verification.bank_result,
                    'discrepancies': verification.discrepancies,
                    'confidence': verification.confidence,
                } if verification else None),
            }
        results_by_task.setdefault(reference.task_id, []).append(result)

    steps = list(command.steps or [])
    all_results_available = True
    any_failed = False
    for step in steps:
        linked = results_by_task.get(step.get('task_id'))
        if not linked:
            continue
        step['workflow_results'] = linked
        existing_result = step.get('result')
        if isinstance(existing_result, dict):
            step['result'] = {**existing_result, 'workflow_results': linked}
        step['workflow_references'] = [
            {'workflow_id': item['workflow_id'], 'status': item['status']}
            for item in linked
        ]
        all_have_results = all(item.get('verification') for item in linked)
        all_completed = all(item.get('status') == 'completed' for item in linked)
        if not all_have_results:
            all_results_available = False
        if not all_completed or not all_have_results:
            any_failed = True
            step['status'] = 'partially_completed' if any(
                item.get('verification') for item in linked
            ) else 'failed'
            step['stage'] = 'workflow_finished_with_incomplete_result'
            step['error'] = 'One or more linked workflows failed or did not persist verification evidence.'
        else:
            step['status'] = 'succeeded'
            step['stage'] = 'verified_workflow_result_collected'
        step['completed_at'] = datetime.now(timezone.utc).isoformat()
        phases = step.get('execution_steps') or []
        for phase in phases:
            if phase.get('status') in {'waiting', 'pending', 'running'}:
                phase['status'] = 'succeeded' if not any_failed else 'failed'

    command.steps = steps
    command.execution_stage = 'resuming_after_workflow'
    command.worker_lease_until = None
    command.last_heartbeat_at = datetime.now(timezone.utc)
    command.updated_at = datetime.now(timezone.utc)
    from app.services.command_task_service import sync_command_tasks
    actions = (command.interpreted_plan or {}).get('actions') or []
    await sync_command_tasks(session, command.id, actions, steps, command.user_id)
    await record(
        session, None, 'command', command.id, 'COMMAND_WORKFLOW_RESULTS_COLLECTED', '',
        {
            'execution_stage': ['waiting_workflows', 'resuming_after_workflow'],
            'workflow_results_available': [None, all_results_available],
            'workflow_failure': [None, any_failed],
        },
        actor_type='system',
    )
    return True
