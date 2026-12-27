"""Persistence and lifecycle helpers for bounded autonomous agent runs."""

from __future__ import annotations

import copy
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFound
from app.models.agent_run import InstitutionAgentRun, InstitutionAgentStep
from app.models.institution_tool_idempotency import InstitutionToolPendingAction
from app.services import audit_service
from app.services.institution_agent.budget import get_usage

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {'completed', 'failed', 'cancelled'}
_SECRET_KEYS = {
    'confirmation_token', '_confirmation_id', 'confirmation_id', 'password',
    'password_hash', 'api_key', 'authorization', 'secret', 'access_token',
    'refresh_token', 'jwt_secret', 'token',
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _json_safe(value: Any, depth: int = 0) -> Any:
    """Convert a state value into a JSON-safe, secret-redacted structure."""
    if depth > 14:
        return '[truncated]'
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) > 20000:
            return value[:20000] + '...[truncated]'
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str in _SECRET_KEYS:
                result[key_str] = '[REDACTED]'
                continue
            result[key_str] = _json_safe(item, depth + 1)
        return result
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item, depth + 1) for item in list(value)[:200]]
    return str(value)[:2000]


def sanitize_state_for_storage(state: dict[str, Any]) -> dict[str, Any]:
    """Snapshot graph state without runtime objects or secrets."""
    snapshot: dict[str, Any] = {}
    for key, value in (state or {}).items():
        key_str = str(key)
        if key_str.startswith('_'):
            continue
        snapshot[key_str] = _json_safe(value)
    return snapshot


def plan_step_summaries(steps: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return safe, user-facing step summaries (no arguments or secrets)."""
    summaries: list[dict[str, Any]] = []
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        summaries.append({
            'step_id': step.get('step_id'),
            'action': step.get('action', 'tool'),
            'tool_name': step.get('tool_name'),
            'status': step.get('status', 'pending'),
            'depends_on': list(step.get('depends_on') or []),
            'requires_confirmation': bool(step.get('requires_confirmation', False)),
            'success_criteria': step.get('success_criteria', ''),
            'attempts': int(step.get('attempts', 0) or 0),
            'error': step.get('error'),
        })
    return summaries


async def record_run_audit(
    session: AsyncSession,
    run: InstitutionAgentRun,
    action: str,
    ip: str,
    delta: dict[str, Any],
    *,
    actor_user: Any = None,
) -> None:
    """Append a run lifecycle event to the audit chain in the caller's session."""
    user_id = getattr(actor_user, 'id', None)
    if user_id is None:
        user_id = run.user_id
    try:
        user_id_int = int(user_id) if user_id is not None else None
    except (TypeError, ValueError):
        user_id_int = None
    safe_delta = {
        key: [None, _json_safe(value)] for key, value in (delta or {}).items()
    }
    try:
        await audit_service.record(
            session,
            user_id_int,
            'institution_agent_run',
            int(run.id or 0),
            action,
            ip,
            safe_delta,
            institution_id=run.institution_id,
        )
    except Exception:
        logger.warning('Failed to audit agent run event %s.', action, exc_info=True)


async def create_run(
    session: AsyncSession,
    *,
    actor_user: Any,
    conversation_id: str,
    trace_id: str | None,
    user_message: str,
    fdr_ref: str | None,
    autonomy_mode: str,
    ip: str = '',
) -> InstitutionAgentRun:
    run = InstitutionAgentRun(
        run_id=str(uuid.uuid4()),
        user_id=int(actor_user.id),
        institution_id=getattr(actor_user, 'institution_id', None),
        conversation_id=conversation_id,
        trace_id=trace_id,
        user_message=user_message,
        fdr_ref=fdr_ref,
        status='running',
        autonomy_mode=autonomy_mode,
        plan=[],
        state={},
        step_count=0,
        tool_call_count=0,
        replan_count=0,
        rag_call_count=0,
        llm_call_count=0,
    )
    session.add(run)
    await session.flush()
    await record_run_audit(
        session, run, 'AGENT_RUN_STARTED', ip,
        {
            'conversation_id': conversation_id,
            'autonomy_mode': autonomy_mode,
            'trace_id': trace_id,
        },
        actor_user=actor_user,
    )
    return run


async def sync_run_steps(
    session: AsyncSession,
    run: InstitutionAgentRun,
    steps: list[dict[str, Any]],
) -> None:
    """Upsert persisted step rows to mirror the current state's plan steps."""
    existing_rows = list((await session.scalars(
        select(InstitutionAgentStep).where(InstitutionAgentStep.run_pk == run.id)
    )).all())
    existing_by_id = {row.step_id: row for row in existing_rows}
    seen_ids: set[str] = set()
    now = _now()
    for order, step in enumerate(steps or []):
        if not isinstance(step, dict):
            continue
        step_id = str(step.get('step_id') or f's{order + 1}')
        seen_ids.add(step_id)
        row = existing_by_id.get(step_id)
        if row is None:
            row = InstitutionAgentStep(run_pk=run.id, step_id=step_id)
            session.add(row)
            existing_by_id[step_id] = row
        row.step_order = order
        row.action = str(step.get('action') or 'tool')
        row.tool_name = step.get('tool_name')
        row.arguments = _json_safe(step.get('arguments') or {})
        row.depends_on = _json_safe(step.get('depends_on') or [])
        row.success_criteria = step.get('success_criteria') or ''
        row.requires_confirmation = bool(step.get('requires_confirmation', False))
        row.status = str(step.get('status') or 'pending')
        row.attempts = int(step.get('attempts', 0) or 0)
        row.max_retries = int(step.get('max_retries') or 0)
        result = step.get('result')
        row.result = _json_safe(result) if isinstance(result, dict) else None
        row.error = step.get('error')
        if row.status in {'running', 'completed', 'failed'} and row.started_at is None:
            row.started_at = now
        if row.status in {'completed', 'failed', 'awaiting_confirmation', 'skipped', 'cancelled'}:
            if row.completed_at is None and row.status in {'completed', 'failed'}:
                row.completed_at = now
        elif row.status == 'pending':
            row.started_at = None
            row.completed_at = None
    for step_id, row in existing_by_id.items():
        if step_id not in seen_ids and row.status in {'pending', 'running'}:
            row.status = 'skipped'
    await session.flush()


def _legacy_plan_summary(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Synthesize a plan summary for legacy-pipeline runs."""
    plan = state.get('execution_plan') if isinstance(state.get('execution_plan'), dict) else {}
    tools = plan.get('tools') if isinstance(plan.get('tools'), list) else []
    results = [
        result for result in (state.get('tool_execution_results') or [])
        if isinstance(result, dict)
    ]
    steps: list[dict[str, Any]] = []
    for index, tool_name in enumerate(tools):
        matching = [r for r in results if r.get('tool_name') == tool_name]
        status = 'pending'
        error = None
        if any(r.get('success') for r in matching):
            status = 'completed'
        elif any(r.get('status') == 'confirmation_required' for r in matching):
            status = 'awaiting_confirmation'
        elif matching:
            status = 'failed'
            error = matching[-1].get('error')
        try:
            from app.services.institution_tools import get_tool_metadata
            meta = get_tool_metadata(str(tool_name))
            needs_confirm = bool(meta and meta.confirmation_required and not meta.read_only)
        except Exception:
            needs_confirm = False
        steps.append({
            'step_id': f's{index + 1}',
            'action': 'tool',
            'tool_name': tool_name,
            'status': status,
            'depends_on': [],
            'requires_confirmation': needs_confirm,
            'attempts': 1 if matching else 0,
            'error': error,
            'source': 'legacy',
        })
    if plan.get('requires_rag'):
        rag_context = state.get('rag_context') if isinstance(state.get('rag_context'), dict) else {}
        steps.append({
            'step_id': f's{len(steps) + 1}',
            'action': 'rag_retrieve',
            'tool_name': None,
            'status': 'completed' if rag_context.get('context') else 'failed',
            'depends_on': [],
            'requires_confirmation': False,
            'attempts': 1,
            'source': 'legacy',
        })
    return steps


def _plan_steps_from_state(state: dict[str, Any], run: InstitutionAgentRun) -> list[dict[str, Any]]:
    agent_plan = state.get('agent_plan')
    if isinstance(agent_plan, list) and agent_plan:
        return [step for step in agent_plan if isinstance(step, dict)]
    if run.autonomy_mode != 'autonomous':
        legacy = _legacy_plan_summary(state)
        if legacy:
            return legacy
    if isinstance(run.plan, list):
        return [step for step in run.plan if isinstance(step, dict)]
    return []


async def persist_run_state(
    session: AsyncSession,
    run: InstitutionAgentRun,
    state: dict[str, Any],
    *,
    status: str | None = None,
    audit_terminal: bool = True,
    ip: str = '',
    actor_user: Any = None,
) -> InstitutionAgentRun:
    """Persist a sanitized state snapshot, plan steps, counters and status."""
    steps = _plan_steps_from_state(state, run)
    usage = get_usage(state)
    run.plan = _json_safe(plan_step_summaries(steps))
    run.state = sanitize_state_for_storage(state)
    run.step_count = len(steps)
    tool_call_count = int(usage.get('tool_calls', 0))
    if run.autonomy_mode != 'autonomous' and tool_call_count == 0:
        # Legacy pipeline does not consume autonomous budgets; derive the
        # counter from the actual dispatcher results for run observability.
        tool_call_count = len([
            result for result in (state.get('tool_execution_results') or [])
            if isinstance(result, dict)
        ])
    run.tool_call_count = tool_call_count
    run.rag_call_count = int(usage.get('rag_calls', 0))
    run.replan_count = int(usage.get('replans', 0))
    run.llm_call_count = int(usage.get('llm_calls', 0))
    run.execution_status_detail = state.get('execution_status_detail')
    run.error = '; '.join(str(e) for e in (state.get('errors') or [])[:3]) or None

    execution_status = state.get('execution_status') or ''
    verification = state.get('verification') if isinstance(state.get('verification'), dict) else {}
    if status in TERMINAL_STATUSES:
        new_status = status
    elif status == 'running':
        # Intermediate progress snapshots must never finalize a run before
        # finalize_run_state emits the terminal audit event.
        new_status = 'running'
    elif execution_status == 'awaiting_confirmation' or state.get('pending_confirmation'):
        new_status = 'awaiting_confirmation'
    elif execution_status in {'failed', 'error'} or verification.get('decision') == 'fail':
        new_status = 'failed'
    elif execution_status == 'cancelled':
        new_status = 'cancelled'
    else:
        new_status = 'running'

    previous_status = run.status
    run.status = new_status
    if new_status == 'awaiting_confirmation':
        run.pending_action_id = state.get('pending_action_id')
        run.pending_step_id = state.get('confirmation_step_id')
    elif new_status != 'awaiting_confirmation' and previous_status == 'awaiting_confirmation':
        run.pending_action_id = None
        run.pending_step_id = None
    if new_status in TERMINAL_STATUSES:
        if run.completed_at is None:
            run.completed_at = _now()
        if audit_terminal and previous_status not in TERMINAL_STATUSES:
            action = {
                'completed': 'AGENT_RUN_COMPLETED',
                'failed': 'AGENT_RUN_FAILED',
                'cancelled': 'AGENT_RUN_CANCELLED',
            }[new_status]
            if new_status == 'completed':
                delta = {
                    'execution_status': execution_status or 'completed',
                    'step_count': run.step_count,
                    'tool_call_count': run.tool_call_count,
                    'replan_count': run.replan_count,
                }
            elif new_status == 'failed':
                delta = {
                    'execution_status': execution_status or 'failed',
                    'error': run.error or 'run_failed',
                    'step_count': run.step_count,
                }
            else:
                delta = {'execution_status': execution_status or 'cancelled'}
            await record_run_audit(
                session, run, action, ip, delta, actor_user=actor_user,
            )
    await sync_run_steps(session, run, steps)
    await session.flush()
    return run


async def update_run_progress(
    session: AsyncSession,
    run: InstitutionAgentRun,
    state: dict[str, Any],
    *,
    ip: str = '',
    actor_user: Any = None,
) -> InstitutionAgentRun:
    """Persist an intermediate snapshot without emitting terminal run audits."""
    awaiting = (
        state.get('execution_status') == 'awaiting_confirmation'
        or bool(state.get('pending_confirmation'))
    )
    status_override = None if awaiting else 'running'
    return await persist_run_state(
        session, run, state, status=status_override, audit_terminal=False,
        ip=ip, actor_user=actor_user,
    )


async def finalize_run_state(
    session: AsyncSession,
    run: InstitutionAgentRun,
    state: dict[str, Any],
    *,
    final_answer: str | None = None,
    result: dict[str, Any] | None = None,
    ip: str = '',
    actor_user: Any = None,
) -> InstitutionAgentRun:
    """Persist final response fields and terminal status/audit once."""
    if isinstance(state, dict):
        state['final_answer'] = final_answer or state.get('final_answer') or ''
    run.final_answer = final_answer if final_answer is not None else (run.final_answer or '')
    if result is not None:
        run.result = _json_safe(result)
    execution_status = state.get('execution_status') or ''
    verification = state.get('verification') if isinstance(state.get('verification'), dict) else {}
    awaiting = (
        execution_status == 'awaiting_confirmation'
        or bool(state.get('pending_confirmation'))
    )
    status_override = None
    if execution_status == 'cancelled':
        status_override = 'cancelled'
    elif awaiting:
        status_override = None
    elif execution_status in {'failed', 'error'} or verification.get('decision') == 'fail':
        status_override = 'failed'
    else:
        status_override = 'completed'
    await persist_run_state(
        session, run, state, status=status_override,
        audit_terminal=True, ip=ip, actor_user=actor_user,
    )
    return run


async def find_run_by_id(
    session: AsyncSession, run_id: str | int,
) -> InstitutionAgentRun | None:
    if isinstance(run_id, int) or (isinstance(run_id, str) and run_id.isdigit()):
        run = await session.scalar(
            select(InstitutionAgentRun).where(InstitutionAgentRun.run_id == str(run_id))
        )
        if run is not None:
            return run
        try:
            return await session.get(InstitutionAgentRun, int(run_id))
        except (TypeError, ValueError):
            return None
    return await session.scalar(
        select(InstitutionAgentRun).where(InstitutionAgentRun.run_id == str(run_id))
    )


async def get_run_for_actor(
    session: AsyncSession, actor_user: Any, run_id: str | int,
) -> InstitutionAgentRun:
    run = await find_run_by_id(session, run_id)
    if run is None:
        raise NotFound('Agent run not found.')
    actor_inst = getattr(actor_user, 'institution_id', None)
    if actor_inst is None or run.institution_id != actor_inst:
        raise NotFound('Agent run not found.')
    if getattr(actor_user, 'role', None) == 'institution' and run.user_id != int(actor_user.id):
        raise NotFound('Agent run not found.')
    return run


def run_to_dict(run: InstitutionAgentRun) -> dict[str, Any]:
    """Public run representation (no secrets or internal state snapshot)."""
    state = run.state if isinstance(run.state, dict) else {}
    pending = state.get('pending_confirmation') if isinstance(state.get('pending_confirmation'), dict) else {}
    return {
        'run_id': run.run_id,
        'conversation_id': run.conversation_id,
        'trace_id': run.trace_id,
        'status': run.status,
        'autonomy_mode': run.autonomy_mode,
        'user_message': run.user_message,
        'fdr_ref': run.fdr_ref,
        'plan': plan_step_summaries(run.plan or []),
        'plan_summary': [
            {
                'step_id': step.get('step_id'),
                'action': step.get('action', 'tool'),
                'tool_name': step.get('tool_name'),
                'status': step.get('status', 'pending'),
                'requires_confirmation': bool(step.get('requires_confirmation', False)),
            }
            for step in (run.plan or []) if isinstance(step, dict)
        ],
        'shadow_plan': (
            _json_safe(state.get('autonomy_shadow_plan'))
            if isinstance(state.get('autonomy_shadow_plan'), list) else []
        ),
        'step_count': run.step_count,
        'tool_call_count': run.tool_call_count,
        'replan_count': run.replan_count,
        'rag_call_count': run.rag_call_count,
        'llm_call_count': run.llm_call_count,
        'pending_confirmation': (
            {
                'step_id': run.pending_step_id,
                'tool_name': pending.get('tool_name'),
                'expires_at': pending.get('expires_at'),
                'requires_confirmation': True,
            }
            if run.status == 'awaiting_confirmation' else None
        ),
        'execution_status_detail': run.execution_status_detail,
        'error': run.error,
        'final_answer': run.final_answer,
        'verification': (
            _json_safe(state.get('verification'))
            if isinstance(state.get('verification'), dict) else None
        ),
        'created_at': run.created_at.isoformat() if run.created_at else None,
        'updated_at': run.updated_at.isoformat() if run.updated_at else None,
        'completed_at': run.completed_at.isoformat() if run.completed_at else None,
    }


def state_for_resume(run: InstitutionAgentRun) -> dict[str, Any]:
    """Return a deep-copied sanitized state snapshot ready for runtime rebinding."""
    snapshot = copy.deepcopy(run.state) if isinstance(run.state, dict) else {}
    snapshot['run_id'] = run.run_id
    snapshot['conversation_id'] = run.conversation_id
    snapshot['trace_id'] = run.trace_id or snapshot.get('trace_id') or ''
    snapshot['user_message'] = run.user_message
    snapshot['fdr_ref'] = run.fdr_ref
    snapshot.setdefault('user_id', str(run.user_id))
    if run.institution_id is not None:
        snapshot.setdefault('institution_id', str(run.institution_id))
    return snapshot


async def link_pending_action_to_run(
    session: AsyncSession,
    *,
    run: InstitutionAgentRun,
    step_id: str,
    pending_action: InstitutionToolPendingAction,
    ip: str = '',
) -> None:
    """Record the pending confirmation row on the run (token stays in pending table)."""
    await session.flush()
    if pending_action.id is None:
        await session.flush()
    run.pending_action_id = pending_action.id
    run.pending_step_id = step_id
    if run.status != 'awaiting_confirmation':
        run.status = 'awaiting_confirmation'
    await session.flush()


async def cancel_run(
    session: AsyncSession,
    actor_user: Any,
    run_id: str | int,
    ip: str = '',
) -> InstitutionAgentRun:
    """Cancel an in-flight/awaiting run and invalidate its pending confirmation."""
    run = await get_run_for_actor(session, actor_user, run_id)
    if run.status in TERMINAL_STATUSES:
        raise ValueError(f'Run is already {run.status} and cannot be cancelled.')
    state = state_for_resume(run)
    pending_action = None
    if run.pending_action_id:
        pending_action = await session.get(InstitutionToolPendingAction, run.pending_action_id)
    if pending_action is not None and pending_action.status == 'pending':
        pending_action.status = 'rejected'
        pending_action.consumed_at = _now()
        try:
            await audit_service.record(
                session,
                int(actor_user.id),
                'institution',
                int(actor_user.institution_id) if actor_user.institution_id else 0,
                'TOOL_CONFIRMATION_REJECTED',
                ip,
                {'tool_name': [None, pending_action.tool_name]},
                institution_id=run.institution_id,
            )
        except Exception:
            logger.warning('Failed to audit rejected pending action on cancel.', exc_info=True)
    state['execution_status'] = 'cancelled'
    state['execution_status_detail'] = 'cancelled'
    state['pending_confirmation'] = None
    plan = state.get('agent_plan')
    if isinstance(plan, list):
        for step in plan:
            if isinstance(step, dict) and step.get('status') in {
                'pending', 'running', 'awaiting_confirmation',
            }:
                step['status'] = 'cancelled'
    run.execution_status_detail = 'cancelled'
    await persist_run_state(
        session, run, state, status='cancelled', audit_terminal=True,
        ip=ip, actor_user=actor_user,
    )
    return run
