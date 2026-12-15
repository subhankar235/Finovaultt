"""Natural-language command plan, confirm, cancel, history and progress API."""
from __future__ import annotations
import asyncio
import json
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session, SessionLocal
from app.core.deps import Pagination, get_current_user, is_current_access_session, pagination, get_client_ip, require_roles
from app.core.security import decode_token
from app.core.exceptions import NotFound, PermissionDenied
from app.core.enums import Role
from app.models.workflow import CommandExecution
from app.models.user import User
from app.schemas.workflow import CommandCancelRequest, CommandConfirmRequest, CommandInterpretRequest
from app.schemas.agent_memory import AgentFeedbackIn, AgentPreferenceIn
from app.services import command_service
from app.services import agent_memory_service
from app.services.event_bus import get_event_bus

router = APIRouter()
logger = logging.getLogger(__name__)
COMMAND_ACTORS=require_roles(Role.INSTITUTION,Role.AICTE_OFFICIAL,Role.ADMIN)


@router.get('/agent/preference')
async def get_agent_preference(
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS),
):
    row = await agent_memory_service.get_preference(session, user.id)
    return {'preference_text': row.preference_text if row else None,
            'updated_at': row.updated_at if row else None}


@router.put('/agent/preference')
async def put_agent_preference(
    body: AgentPreferenceIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS),
):
    row = await agent_memory_service.save_preference(
        session, user.id, body.preference_text, get_client_ip(request),
    )
    return {'preference_text': row.preference_text, 'updated_at': row.updated_at}


@router.delete('/agent/preference', status_code=204)
async def remove_agent_preference(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS),
):
    await agent_memory_service.delete_preference(session, user.id, get_client_ip(request))


@router.post('/agent/feedback', status_code=201)
async def submit_agent_feedback(
    body: AgentFeedbackIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS),
):
    # Command ownership is checked in the service; cross-user feedback is rejected.
    row = await agent_memory_service.add_feedback(
        session, user.id, body.command_id, body.rating, body.comment, get_client_ip(request),
    )
    return {'id': row.id, 'command_id': row.command_id, 'rating': row.rating,
            'comment': row.comment, 'created_at': row.created_at}


@router.get('/agent/feedback')
async def get_agent_feedback(
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS),
):
    rows = await agent_memory_service.list_feedback(session, user.id)
    return [{'id': row.id, 'command_id': row.command_id, 'rating': row.rating,
             'comment': row.comment, 'created_at': row.created_at} for row in rows]


@router.delete('/agent/feedback/{feedback_id}', status_code=204)
async def remove_agent_feedback(
    feedback_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS),
):
    await agent_memory_service.delete_feedback(
        session, user.id, feedback_id, get_client_ip(request),
    )


async def _workflow_references(session: AsyncSession, command_id: int) -> list[dict]:
    from app.services.command_workflow_service import get_command_workflow_references
    return await get_command_workflow_references(session, command_id)


async def _nudge_outbox_dispatch(session: AsyncSession) -> None:
    """Commit the queued command/outbox row and trigger immediate Celery dispatch."""
    try:
        await session.commit()
        from app.workers.tasks_workflow import dispatch_outbox_task
        await asyncio.to_thread(dispatch_outbox_task.apply_async, retry=False)
    except Exception:
        logger.debug('Immediate outbox dispatch nudge skipped; Beat will recover.', exc_info=True)


def _user_safe_plan(plan: dict | None) -> dict:
    safe = dict(plan or {})
    safe.pop('interpreter', None)
    return safe


def _user_safe_summary(summary: str | None, command_id: int | None = None) -> str | None:
    """Hide technical failure details persisted by older worker versions."""
    if not summary:
        return summary
    markers = (
        'ValidationError:', 'Traceback (most recent call last)', 'Execution failed safely:',
        'Error executing tool', 'ModuleNotFoundError:', 'ImportError:',
    )
    if any(marker.casefold() in summary.casefold() for marker in markers):
        suffix = f' Please contact support with command #{command_id}.' if command_id else ''
        return "We couldn't complete this command. Please retry." + suffix
    return summary


def _user_safe_steps(steps: list | None) -> list:
    safe_steps = []
    markers = ('ValidationError:', 'Traceback', 'Error executing tool', 'ImportError:')
    for step in steps or []:
        safe_step = dict(step) if isinstance(step, dict) else step
        if isinstance(safe_step, dict) and isinstance(safe_step.get('error'), str):
            error = safe_step['error']
            if any(marker.casefold() in error.casefold() for marker in markers):
                safe_step['error'] = 'This step could not be completed. Please retry or contact support.'
        safe_steps.append(safe_step)
    return safe_steps


def _execution_telemetry(command: CommandExecution) -> dict:
    """Expose durable, user-safe execution stage and measured queue/tool durations."""
    now = datetime.now(timezone.utc)

    def aware(value):
        if value and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    queued = aware(command.queued_at)
    claimed = aware(command.claimed_at)
    updated = aware(command.updated_at)
    queue_end = claimed or now
    execution_end = updated if command.status in {
        'succeeded', 'partially_completed', 'failed', 'blocked', 'cancelled',
    } else now
    return {
        'stage': command.execution_stage,
        'queue_name': command.queue_name,
        'queued_at': command.queued_at,
        'claimed_at': command.claimed_at,
        'last_heartbeat_at': command.last_heartbeat_at,
        'queue_wait_ms': max(0, int((queue_end - queued).total_seconds() * 1000)) if queued else None,
        'execution_duration_ms': max(
            0, int((execution_end - claimed).total_seconds() * 1000),
        ) if claimed else None,
        'dispatch_recovery_attempts': command.dispatch_recovery_attempts,
        'failure_reason': command.result_summary if command.status in {'failed', 'blocked'} else None,
    }


@router.post('/interpret', status_code=201)
async def interpret_command(
    body: CommandInterpretRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS)
):
    from app.services.rate_limit_service import enforce_rate_limit
    from app.core.config import get_settings
    await enforce_rate_limit('commands',f'{user.id}:{get_client_ip(request)}',get_settings().rate_limit_commands_per_minute,60)
    command, plan = await command_service.interpret(session,user,body.text,body.idempotency_key,
        body.conversation_id)
    if command is None:
        return {'mode':'chat','reply':plan['reply'],
            'conversation_id':plan.get('conversation_id'),'message_id':plan.get('message_id')}
    from app.services.local_execution_service import run_inline_command_if_enabled
    ran_inline=await run_inline_command_if_enabled(session,command.id)
    if ran_inline:
        await session.refresh(command)
    elif command.status == 'confirmed':
        await _nudge_outbox_dispatch(session)
    
    # Step 9.4 contract: {command_id, plan: [{step, tool, resolved_targets[], effect_summary, requires_confirmation}], warnings[]}
    steps = plan.get('steps') or [{
        'step': 1,
        'tool': plan.get('tool', plan.get('intent')),
        'resolved_targets': plan.get('resolved_targets', []),
        'effect_summary': plan.get('effect_summary', ''),
        'requires_confirmation': plan.get('requires_confirmation', False),
    }]
    
    return {
        'mode': 'action',
        'command_id': command.id,
        'status': command.status,
        'plan': steps,
        'steps': _user_safe_steps(command.steps),
        'plan_hash': command.plan_hash,
        'requires_confirmation': command.requires_confirmation,
        'queued': command.status in {'confirmed','scheduled','running'},
        'execution': _execution_telemetry(command),
        'workflow_references': await _workflow_references(session, command.id),
        'result_summary':_user_safe_summary(command.result_summary, command.id),
        'scheduled_at':command.scheduled_at,
        'warnings': plan.get('warnings', []),
    }


@router.post('/{command_id}/confirm')
async def confirm_command(
    command_id: int,
    body: CommandConfirmRequest,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS)
):
    command = await command_service.confirm(session, user, command_id, body.plan_hash)
    from app.services.local_execution_service import run_inline_command_if_enabled
    ran_inline=await run_inline_command_if_enabled(session,command.id)
    if ran_inline:
        await session.refresh(command)
    elif command.status == 'confirmed':
        await _nudge_outbox_dispatch(session)
    return {'command_id': command.id, 'status': command.status,
        'queued':command.status in {'confirmed','scheduled','running'},
        'execution':_execution_telemetry(command),
        'steps': _user_safe_steps(command.steps),
        'scheduled_at':command.scheduled_at,
        'result_summary':_user_safe_summary(command.result_summary, command.id)}


@router.post('/{command_id}/cancel')
async def cancel_command(
    command_id: int,
    body: CommandCancelRequest,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS)
):
    command = await command_service.cancel(session, user, command_id, body.reason)
    return {'command_id': command.id, 'status': command.status}


@router.get('')
async def command_history(
    conversation_id: str | None = None,
    page: Pagination = Depends(pagination),
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS)
):
    query = select(CommandExecution).order_by(CommandExecution.created_at.desc())
    if conversation_id is not None:
        query=query.where(CommandExecution.user_id==user.id,
            CommandExecution.conversation_id==conversation_id)
    elif user.role != Role.ADMIN.value:
        query = query.where(CommandExecution.user_id == user.id)
    rows = list((await session.scalars(query.offset(page.skip).limit(page.limit))).all())
    return [
        {
            'id': row.id,
            'mode':(row.interpreted_plan or {}).get('mode','action'),
            'conversation_id':row.conversation_id,
            'raw_command': row.raw_command,
            'intent': (row.interpreted_plan or {}).get('intent'),
            'tool': (row.interpreted_plan or {}).get('tool'),
            'status': row.status,
            'requires_confirmation': row.requires_confirmation,
            'result_summary': _user_safe_summary(row.result_summary, row.id),
            'assistant_reply':_user_safe_summary(row.result_summary, row.id)
                if (row.interpreted_plan or {}).get('mode')=='chat' else None,
            'created_at': row.created_at,
            'updated_at': row.updated_at,
            'scheduled_at': row.scheduled_at,
            'execution': _execution_telemetry(row),
        }
        for row in rows
    ]


@router.get('/{command_id}')
async def command_detail(
    command_id: int,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS)
):
    command = await session.get(CommandExecution, command_id)
    if not command or (user.role != Role.ADMIN.value and command.user_id != user.id):
        raise NotFound('Command not found.')
    return {
        'id': command.id,
        'raw_command': command.raw_command,
        'interpreted_plan': _user_safe_plan(command.interpreted_plan),
        'plan_hash': command.plan_hash,
        'authorization_result': command.authorization_result,
        'requires_confirmation': command.requires_confirmation,
        'status': command.status,
        'steps': _user_safe_steps(command.steps),
        'result_summary': _user_safe_summary(command.result_summary, command.id),
        'created_at': command.created_at,
        'updated_at': command.updated_at,
        'scheduled_at': command.scheduled_at,
        'execution': _execution_telemetry(command),
        'workflow_references': await _workflow_references(session, command.id),
    }


@router.get('/{command_id}/stream')
async def command_stream(
    command_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user = Depends(COMMAND_ACTORS)
):
    command = await session.get(CommandExecution, command_id)
    if not command or (user.role != Role.ADMIN.value and command.user_id != user.id):
        raise NotFound('Command not found.')

    bus = get_event_bus()

    async def stream():
        # Emit initial state snapshot immediately
        initial_workflow_references = await _workflow_references(session, command.id)
        snapshot = {
            'status': command.status,
            'steps': _user_safe_steps(command.steps),
            'result_summary': _user_safe_summary(command.result_summary, command.id),
            'updated_at': command.updated_at,
            'scheduled_at': command.scheduled_at,
            'execution': _execution_telemetry(command),
            'workflow_references': initial_workflow_references,
        }
        yield f'event: command.progress\ndata: {json.dumps(snapshot, default=str)}\n\n'
        terminal_statuses = {'succeeded', 'failed', 'partially_completed', 'blocked', 'cancelled'}
        if command.status in terminal_statuses:
            return

        last_snapshot_sig = (
            command.status,
            str(command.updated_at),
            json.dumps(command.steps or [], sort_keys=True, default=str),
            json.dumps(initial_workflow_references, sort_keys=True, default=str),
        )
        channel = f"command:{command_id}"
        async for event in bus.subscribe(channel):
            if await request.is_disconnected():
                return

            # Verification of user status
            try: live_claims=decode_token(request.cookies.get('access_token',''))
            except Exception: live_claims={}
            async with SessionLocal() as check_session:
                live_user = await check_session.get(User, user.id)
                live_command = await check_session.get(CommandExecution, command_id)
                session_valid=bool(live_user and await is_current_access_session(check_session,live_user,live_claims)
                    and live_user.role in {Role.INSTITUTION.value,Role.AICTE_OFFICIAL.value,Role.ADMIN.value})

            if not session_valid:
                yield 'event: stream.revoked\ndata: {}\n\n'
                return

            if event is None:
                # Heartbeat
                yield ': heartbeat\n\n'
                if live_command:
                    workflow_references = await _workflow_references(
                        check_session, live_command.id,
                    )
                    live_sig = (
                        live_command.status,
                        str(live_command.updated_at),
                        json.dumps(live_command.steps or [], sort_keys=True, default=str),
                        json.dumps(workflow_references, sort_keys=True, default=str),
                    )
                    if live_sig != last_snapshot_sig or live_command.status in terminal_statuses:
                        last_snapshot_sig = live_sig
                        snap = {
                            'status': live_command.status,
                            'steps': _user_safe_steps(live_command.steps),
                            'result_summary': _user_safe_summary(live_command.result_summary, live_command.id),
                            'updated_at': live_command.updated_at,
                            'scheduled_at': live_command.scheduled_at,
                            'execution': _execution_telemetry(live_command),
                            'workflow_references': workflow_references,
                        }
                        yield f'event: command.progress\ndata: {json.dumps(snap, default=str)}\n\n'
                        if live_command.status in terminal_statuses:
                            return
                continue

            # Stream event from pub/sub
            payload = dict(event.payload)
            if 'result_summary' in payload:
                payload['result_summary'] = _user_safe_summary(payload['result_summary'], command_id)
            if 'steps' in payload:
                payload['steps'] = _user_safe_steps(payload['steps'])
            yield f'event: {event.event_type}\ndata: {json.dumps(payload, default=str)}\n\n'
            if event.payload.get('status') in terminal_statuses:
                return

    return StreamingResponse(
        stream(),
        media_type='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'}
    )
