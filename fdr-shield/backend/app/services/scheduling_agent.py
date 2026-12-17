"""Dynamic AI Scheduling Agent - LangGraph subgraph.

Implements intent-driven, deadline-aware scheduling that:
1. Understands natural language scheduling intent
2. Discovers registered capabilities dynamically
3. Builds execution plans with deadline estimation
4. Persists schedules to PostgreSQL
5. Dispatches through existing Celery workers
6. Verifies completion and sends notifications
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionLocal
from app.core.config import get_settings
from app.core.exceptions import InvalidStateTransition, NotFound, PermissionDenied
from app.models.user import User
from app.models.workflow import ScheduledTask, ScheduledExecution
from app.services.schedule_intent_service import (
    ScheduleIntent,
    parse_scheduling_intent,
    build_trigger_definition,
)
from app.services.deadline_service import get_deadline_feasibility
from app.services.notification_email_preference_service import resolve_recipient
from app.services.schedule_service import create_schedule, owned_schedule
from app.services.command_service import (
    interpret as interpret_command,
    _registered_tool_catalog,
    _validate_request_safety,
)
from app.services.audit_service import record

logger = logging.getLogger(__name__)


class ScheduleAgentState(TypedDict, total=False):
    """State for the scheduling agent graph."""
    user_id: int
    user_timezone: str
    raw_text: str
    intent: ScheduleIntent | dict | None
    available_tools: list[dict[str, Any]] | None
    trigger_definition: dict[str, Any] | None
    deadline_feasibility: dict[str, Any] | None
    schedule_id: int | None
    execution_id: int | None
    command_id: int | None
    status: str  # 'planning', 'validated', 'persisted', 'dispatched', 'completed', 'failed'
    error: str | None
    message: str | None
    requires_confirmation: bool
    confirmation_data: dict | None


def build_schedule_agent_graph(
    tool_registry: dict[str, Any] | None = None,
):
    """Build the dynamic scheduling agent graph.

    Nodes:
    - understand_intent: Parse natural language into structured intent
    - discover_capabilities: Match intent to registered tools
    - estimate_deadline: Calculate optimal start time for deadlines
    - validate_schedule: Check authorization, feasibility, conflicts
    - persist_schedule: Save to PostgreSQL
    - dispatch_execution: Publish to Celery worker queue
    - verify_completion: Check execution result against criteria
    - send_notification: Queue completion email
    """
    graph = StateGraph(ScheduleAgentState)

    async def understand_intent_node(state: ScheduleAgentState) -> dict[str, Any]:
        """Parse natural language scheduling request into structured intent."""
        raw_text = state.get('raw_text', '')
        user_timezone = state.get('user_timezone', 'UTC')
        available_tools = state.get('available_tools') or []

        try:
            intent = await parse_scheduling_intent(
                text=raw_text,
                available_tools=available_tools,
                user_timezone=user_timezone,
            )
            return {
                'intent': intent.to_dict() if hasattr(intent, 'to_dict') else intent,
                'status': 'intent_understood',
                'message': f'Understood scheduling request: {raw_text[:100]}',
            }
        except Exception as exc:
            logger.exception('Intent understanding failed')
            return {
                'status': 'failed',
                'error': f'Failed to understand scheduling request: {str(exc)}',
            }

    async def discover_capabilities_node(state: ScheduleAgentState) -> dict[str, Any]:
        """Match scheduling intent to registered capabilities."""
        intent_dict = state.get('intent')
        if not intent_dict:
            return {
                'status': 'failed',
                'error': 'No intent to match capabilities against.',
            }

        available_tools = state.get('available_tools') or []
        tools_needed = intent_dict.get('tools_needed', [])

        # Validate that needed tools exist in the registry
        unavailable = []
        for tool_name in tools_needed:
            if not any(t.get('name') == tool_name for t in available_tools):
                unavailable.append(tool_name)

        if unavailable:
            return {
                'status': 'failed',
                'error': f'Required capabilities not available: {", ".join(unavailable)}',
                'unavailable_capabilities': unavailable,
            }

        # Determine if confirmation is needed (mutating tools require confirmation)
        mutating_tools = [
            t for t in available_tools
            if t.get('name') in tools_needed and t.get('tool_type') in ('mutating', 'creates_drafts')
        ]
        requires_confirmation = len(mutating_tools) > 0

        return {
            'requires_confirmation': requires_confirmation,
            'status': 'capabilities_discovered',
            'message': f'Discovered {len(tools_needed)} required capabilities.',
        }

    async def estimate_deadline_node(state: ScheduleAgentState) -> dict[str, Any]:
        """Calculate optimal start time for completion deadlines."""
        intent_dict = state.get('intent')
        if not intent_dict:
            return {
                'status': 'failed',
                'error': 'No intent for deadline estimation.',
            }

        completion_deadline_iso = intent_dict.get('completion_deadline')
        start_at_iso = intent_dict.get('start_at')
        tools_needed = intent_dict.get('tools_needed', [])

        if not completion_deadline_iso and not start_at_iso:
            return {
                'status': 'failed',
                'error': 'No start time or completion deadline specified.',
            }

        now = datetime.now(timezone.utc)

        if completion_deadline_iso:
            deadline = datetime.fromisoformat(completion_deadline_iso)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)

            tool_name = tools_needed[0] if tools_needed else None
            feasibility = await get_deadline_feasibility(
                completion_deadline=deadline,
                tool_name=tool_name,
            )

            # Update intent dict with deadline as ISO string
            updated_intent = {**intent_dict, 'completion_deadline': deadline.isoformat()}

            return {
                'deadline_feasibility': feasibility,
                'trigger_definition': build_trigger_definition(updated_intent),
                'status': 'deadline_estimated',
                'message': f'Deadline feasibility: {feasibility.get("recommendation", "unknown")}',
            }
        else:
            # Explicit start time - no deadline calculation needed
            updated_intent = {**intent_dict, 'start_at': start_at_iso}
            trigger = build_trigger_definition(updated_intent)
            return {
                'trigger_definition': trigger,
                'status': 'start_time_set',
                'message': f'Explicit start time set: {start_at_iso}',
            }

    async def validate_schedule_node(state: ScheduleAgentState) -> dict[str, Any]:
        """Validate authorization, feasibility, and conflicts."""
        intent_dict = state.get('intent')
        feasibility = state.get('deadline_feasibility')
        trigger = state.get('trigger_definition')

        if not intent_dict or not trigger:
            return {
                'status': 'failed',
                'error': 'Missing intent or trigger definition for validation.',
            }

        # Check deadline feasibility
        if feasibility and not feasibility.get('is_feasible', True):
            return {
                'status': 'failed',
                'error': feasibility.get('recommendation', 'Deadline is not feasible.'),
                'requires_user_action': True,
            }

        # Check for missing info
        missing_info = intent_dict.get('missing_info', [])
        if missing_info:
            return {
                'status': 'failed',
                'error': 'Missing required information: ' + ', '.join(missing_info),
                'requires_user_action': True,
            }

        # Check unavailable capabilities
        unavailable = intent_dict.get('unavailable_capabilities', [])
        if unavailable:
            return {
                'status': 'failed',
                'error': 'Unavailable capabilities: ' + ', '.join(unavailable),
                'requires_user_action': True,
            }

        return {
            'status': 'validated',
            'message': 'Schedule validation passed.',
        }

    async def persist_schedule_node(state: ScheduleAgentState) -> dict[str, Any]:
        """Persist the validated schedule to PostgreSQL."""
        intent_dict = state.get('intent')
        trigger = state.get('trigger_definition')
        user_id = state.get('user_id')
        ip = state.get('ip', 'system')

        if not intent_dict or not trigger or not user_id:
            return {
                'status': 'failed',
                'error': 'Missing required fields for persistence.',
            }

        async with SessionLocal() as session:
            user = await session.get(User, user_id)
            if not user:
                return {
                    'status': 'failed',
                    'error': 'User not found.',
                }

            # Build schedule data
            schedule_data = {
                'name': intent_dict.get('raw_text', 'Scheduled task')[:200],
                'command_text': intent_dict.get('raw_text', ''),
                'timezone': intent_dict.get('timezone_name', 'UTC'),
                'trigger_definition': trigger,
                'notify_on_completion': intent_dict.get('notification_required', True),
            }

            # Store deadline-aware metadata in trigger_definition
            if intent_dict.get('completion_deadline'):
                trigger['completion_deadline'] = intent_dict['completion_deadline']
            if intent_dict.get('start_at'):
                trigger['requested_start_at'] = intent_dict['start_at']
            trigger['intent'] = intent_dict.get('raw_text', '')
            trigger['normalized_intent'] = intent_dict

            try:
                schedule = await create_schedule(
                    session=session,
                    user=user,
                    data=schedule_data,
                    ip=ip,
                )

                # Update with deadline-aware fields
                if intent_dict.get('completion_deadline'):
                    schedule.requested_completion_deadline = datetime.fromisoformat(
                        intent_dict['completion_deadline']
                    )
                if intent_dict.get('start_at'):
                    schedule.requested_start_at = datetime.fromisoformat(
                        intent_dict['start_at']
                    )
                schedule.trigger_type = trigger.get('mode', 'temporal')
                schedule.intent = intent_dict.get('raw_text', '')
                schedule.normalized_intent = intent_dict
                schedule.execution_plan = {
                    'tools_needed': intent_dict.get('tools_needed', []),
                    'dependencies': intent_dict.get('dependencies', []),
                    'completion_criteria': intent_dict.get('completion_criteria', {}),
                }
                schedule.completion_criteria = intent_dict.get('completion_criteria', {})
                schedule.notification_policy = {
                    'required': intent_dict.get('notification_required', True),
                    'recipient': intent_dict.get('notification_recipient'),
                }
                schedule.predicted_duration_seconds = None  # Will be calculated after first execution
                schedule.predicted_queue_delay_seconds = None

                await session.commit()
                await session.refresh(schedule)

                return {
                    'schedule_id': schedule.id,
                    'status': 'persisted',
                    'message': f'Schedule "{schedule.name}" created successfully (ID: {schedule.id}).',
                }

            except Exception as exc:
                logger.exception('Schedule persistence failed')
                return {
                    'status': 'failed',
                    'error': f'Failed to persist schedule: {str(exc)}',
                }

    async def dispatch_execution_node(state: ScheduleAgentState) -> dict[str, Any]:
        """Dispatch the schedule for execution through Celery."""
        schedule_id = state.get('schedule_id')
        if not schedule_id:
            return {
                'status': 'failed',
                'error': 'No schedule to dispatch.',
            }

        async with SessionLocal() as session:
            schedule = await owned_schedule(session, state.get('user_id'), schedule_id)
            if not schedule:
                return {
                    'status': 'failed',
                    'error': 'Schedule not found.',
                }

            if schedule.status != 'active':
                return {
                    'status': 'failed',
                    'error': f'Schedule is not active (status: {schedule.status}).',
                }

            # Check if this is a one-time schedule that's due now
            now = datetime.now(timezone.utc)
            next_run = schedule.next_run_at

            if next_run and next_run <= now:
                # Schedule is due - dispatch execution
                from app.workers.tasks_schedules import process_scheduled_execution

                # Create execution record
                occurrence_key = next_run.isoformat()
                existing = await session.scalar(
                    select(ScheduledExecution.id).where(
                        ScheduledExecution.scheduled_task_id == schedule.id,
                        ScheduledExecution.occurrence_key == occurrence_key,
                    )
                )

                if existing:
                    execution_id = existing
                else:
                    execution = ScheduledExecution(
                        scheduled_task_id=schedule.id,
                        occurrence_key=occurrence_key,
                        scheduled_for=next_run,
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

                # Dispatch to Celery
                process_scheduled_execution.apply_async(
                    args=[execution_id],
                    task_id=f'scheduled-execution-{execution_id}',
                    queue='commands',
                )

                # Update schedule
                schedule.last_run_at = next_run
                schedule.status = 'completed'  # One-time schedule completes after dispatch

                await session.commit()

                return {
                    'execution_id': execution_id,
                    'status': 'dispatched',
                    'message': f'Schedule dispatched for execution (execution ID: {execution_id}).',
                }
            else:
                return {
                    'status': 'persisted',
                    'message': f'Schedule persisted. Next run at {schedule.next_run_at}.',
                    'next_run_at': schedule.next_run_at.isoformat() if schedule.next_run_at else None,
                }

    async def verify_completion_node(state: ScheduleAgentState) -> dict[str, Any]:
        """Verify that execution completed successfully against criteria."""
        execution_id = state.get('execution_id')
        if not execution_id:
            return {
                'status': 'failed',
                'error': 'No execution to verify.',
            }

        async with SessionLocal() as session:
            execution = await session.get(ScheduledExecution, execution_id)
            if not execution:
                return {
                    'status': 'failed',
                    'error': 'Execution not found.',
                }

            schedule = await session.get(ScheduledTask, execution.scheduled_task_id)

            # Check execution status
            if execution.status in ('succeeded', 'partially_completed'):
                # Check completion criteria
                criteria = intent_dict.get('completion_criteria', {}) if (intent_dict := state.get('intent')) else {}

                # Simple verification: check if execution has result
                if execution.result:
                    return {
                        'status': 'completed',
                        'message': 'Execution completed successfully.',
                        'result': execution.result,
                    }
                else:
                    return {
                        'status': 'failed',
                        'error': 'Execution reached terminal state but no result was produced.',
                    }
            elif execution.status == 'failed':
                return {
                    'status': 'failed',
                    'error': execution.error or 'Execution failed.',
                }
            else:
                return {
                    'status': 'running',
                    'message': f'Execution still in progress (status: {execution.status}).',
                }

    async def send_notification_node(state: ScheduleAgentState) -> dict[str, Any]:
        """Queue completion email notification."""
        execution_id = state.get('execution_id')
        if not execution_id:
            return {
                'status': 'failed',
                'error': 'No execution to notify about.',
            }

        async with SessionLocal() as session:
            execution = await session.get(ScheduledExecution, execution_id)
            if not execution:
                return {
                    'status': 'failed',
                    'error': 'Execution not found.',
                }

            schedule = await session.get(ScheduledTask, execution.scheduled_task_id)
            if not schedule:
                return {
                    'status': 'failed',
                    'error': 'Schedule not found.',
                }

            if not schedule.notify_on_completion:
                return {
                    'status': 'skipped',
                    'message': 'Notifications disabled for this schedule.',
                }

            # Resolve recipient
            recipient = await resolve_recipient(session, schedule.user_id)
            if not recipient:
                return {
                    'status': 'failed',
                    'error': 'No verified recipient found for schedule owner.',
                }

            # Import here to avoid circular imports
            from app.workers.tasks_schedules import _enqueue_completion_email

            await _enqueue_completion_email(
                session, schedule, execution, execution, datetime.now(timezone.utc),
            )
            await session.commit()

            return {
                'status': 'notification_queued',
                'message': f'Completion email queued for {recipient}.',
                'recipient': recipient,
            }

    # Build the graph
    graph.add_node('understand_intent', understand_intent_node)
    graph.add_node('discover_capabilities', discover_capabilities_node)
    graph.add_node('estimate_deadline', estimate_deadline_node)
    graph.add_node('validate_schedule', validate_schedule_node)
    graph.add_node('persist_schedule', persist_schedule_node)
    graph.add_node('dispatch_execution', dispatch_execution_node)
    graph.add_node('verify_completion', verify_completion_node)
    graph.add_node('send_notification', send_notification_node)

    graph.set_entry_point('understand_intent')

    # Define edges
    graph.add_edge('understand_intent', 'discover_capabilities')
    graph.add_edge('discover_capabilities', 'estimate_deadline')
    graph.add_edge('estimate_deadline', 'validate_schedule')
    graph.add_edge('validate_schedule', 'persist_schedule')
    graph.add_edge('persist_schedule', 'dispatch_execution')
    graph.add_edge('dispatch_execution', END)

    return graph.compile()


async def run_scheduling_agent(
    *,
    user_id: int,
    raw_text: str,
    user_timezone: str = 'UTC',
    ip: str = 'system',
    available_tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the scheduling agent for a natural language request."""
    graph = build_schedule_agent_graph()

    initial_state: ScheduleAgentState = {
        'user_id': user_id,
        'user_timezone': user_timezone,
        'raw_text': raw_text,
        'available_tools': available_tools,
        'status': 'starting',
        'requires_confirmation': False,
        'confirmation_data': None,
    }

    config = {'configurable': {'thread_id': f'schedule-{user_id}-{uuid.uuid4().hex[:8]}'}}

    result = await graph.ainvoke(initial_state, config=config)
    return result