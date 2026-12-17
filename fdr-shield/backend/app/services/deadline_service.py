"""Deadline-aware execution time estimation.

Calculates optimal start times for completion deadlines using:
- Historical execution duration statistics
- Queue backlog estimates
- Worker capacity
- Safety margins
- Notification delivery allowance

Never hardcodes duration estimates. Uses statistical evidence from
execution history, with conservative defaults for unknown operations.
"""

from __future__ import annotations

import json
import logging
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.workflow import ScheduledExecution
from sqlalchemy import select, func

logger = logging.getLogger(__name__)

# Conservative defaults when no history exists
DEFAULT_ESTIMATED_DURATION_SECONDS = 300  # 5 minutes
DEFAULT_QUEUE_DELAY_SECONDS = 30  # 30 seconds
DEFAULT_SAFETY_MARGIN_SECONDS = 60  # 1 minute
DEFAULT_EMAIL_ALLOWANCE_SECONDS = 20  # 20 seconds
MAX_HISTORY_SAMPLES = 100


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


async def get_execution_duration_stats(
    tool_name: str | None = None,
    session=None,
) -> dict[str, Any]:
    """Get historical execution duration statistics for a tool.

    Returns percentiles (p50, p90, p95) and sample count.
    """
    own_session = session is None
    if own_session:
        session = SessionLocal()

    try:
        query = select(ScheduledExecution.actual_execution_duration_ms).where(
            ScheduledExecution.actual_execution_duration_ms.is_not(None),
            ScheduledExecution.status == 'succeeded',
        )
        if tool_name:
            # Filter by tool name would require joining command_executions
            # For now, use all successful executions as a baseline
            pass

        rows = list((await session.scalars(query.order_by(
            ScheduledExecution.completed_at.desc()
        ).limit(MAX_HISTORY_SAMPLES))).all())

        durations_ms = [r for r in rows if r is not None]

        if not durations_ms:
            return {
                'count': 0,
                'p50_ms': DEFAULT_ESTIMATED_DURATION_SECONDS * 1000,
                'p90_ms': DEFAULT_ESTIMATED_DURATION_SECONDS * 1000 * 1.5,
                'p95_ms': DEFAULT_ESTIMATED_DURATION_SECONDS * 1000 * 2,
                'mean_ms': DEFAULT_ESTIMATED_DURATION_SECONDS * 1000,
                'min_ms': None,
                'max_ms': None,
            }

        durations_ms.sort()
        count = len(durations_ms)

        def percentile(sorted_data: list[int], p: float) -> int:
            k = (len(sorted_data) - 1) * p / 100
            f = int(k)
            c = f + 1
            if c >= len(sorted_data):
                return sorted_data[-1]
            d0 = sorted_data[f] * (c - k)
            d1 = sorted_data[c] * (k - f)
            return int(d0 + d1)

        return {
            'count': count,
            'p50_ms': percentile(durations_ms, 50),
            'p90_ms': percentile(durations_ms, 90),
            'p95_ms': percentile(durations_ms, 95),
            'mean_ms': int(statistics.mean(durations_ms)),
            'min_ms': durations_ms[0],
            'max_ms': durations_ms[-1],
        }
    finally:
        if own_session:
            await session.close()


async def get_queue_backlog_estimate(session=None) -> dict[str, Any]:
    """Estimate current queue backlog and expected wait time."""
    own_session = session is None
    if own_session:
        session = SessionLocal()

    try:
        # Count pending/queued executions waiting to be processed
        pending_count = await session.scalar(
            select(func.count(ScheduledExecution.id)).where(
                ScheduledExecution.status.in_(['pending', 'queued']),
            )
        ) or 0

        running_count = await session.scalar(
            select(func.count(ScheduledExecution.id)).where(
                ScheduledExecution.status == 'running',
            )
        ) or 0

        # Estimate average wait based on historical queue->start latency
        # Use queue delay from recent executions
        recent_result = await session.execute(
            select(ScheduledExecution.queued_at, ScheduledExecution.started_at).where(
                ScheduledExecution.queued_at.is_not(None),
                ScheduledExecution.started_at.is_not(None),
                ScheduledExecution.status == 'succeeded',
            ).order_by(ScheduledExecution.completed_at.desc()).limit(50)
        )
        recent = recent_result.all()

        queue_delays = []
        for queued_at, started_at in recent:
            if queued_at and started_at:
                delay_ms = (started_at - queued_at).total_seconds() * 1000
                queue_delays.append(int(delay_ms))

        if queue_delays:
            queue_delays.sort()
            p50_queue_ms = queue_delays[len(queue_delays) // 2]
            mean_queue_ms = int(statistics.mean(queue_delays))
        else:
            p50_queue_ms = DEFAULT_QUEUE_DELAY_SECONDS * 1000
            mean_queue_ms = DEFAULT_QUEUE_DELAY_SECONDS * 1000

        return {
            'pending_count': pending_count,
            'running_count': running_count,
            'p50_queue_delay_ms': p50_queue_ms,
            'mean_queue_delay_ms': mean_queue_ms,
            'sample_count': len(queue_delays),
        }
    finally:
        if own_session:
            await session.close()


async def calculate_optimal_start_time(
    *,
    completion_deadline: datetime,
    tool_name: str | None = None,
    predicted_duration_seconds: int | None = None,
    session=None,
) -> dict[str, Any]:
    """Calculate the optimal start time for a completion deadline.

    Works backwards from the deadline:
    deadline - email_allowance - safety_margin - execution_duration - queue_delay = start_time

    Returns the calculated start time along with all components used.
    """
    settings = get_settings()
    now = _now_utc()

    # Ensure deadline is a timezone-aware datetime
    if isinstance(completion_deadline, str):
        completion_deadline = datetime.fromisoformat(completion_deadline)
    if completion_deadline.tzinfo is None:
        completion_deadline = completion_deadline.replace(tzinfo=timezone.utc)

    # Get execution duration statistics
    duration_stats = await get_execution_duration_stats(tool_name, session=session)

    # Determine predicted duration
    if predicted_duration_seconds is not None:
        predicted_duration_ms = predicted_duration_seconds * 1000
        duration_source = 'user_provided'
    elif duration_stats['count'] > 0:
        # Use p90 as a conservative estimate (90% of historical executions finished within this)
        predicted_duration_ms = duration_stats['p90_ms']
        duration_source = 'historical_p90'
    else:
        predicted_duration_ms = DEFAULT_ESTIMATED_DURATION_SECONDS * 1000
        duration_source = 'default_conservative'

    # Get queue backlog estimate
    queue_info = await get_queue_backlog_estimate(session=session)
    queue_delay_ms = queue_info['p50_queue_delay_ms']

    # Constants
    safety_margin_ms = DEFAULT_SAFETY_MARGIN_SECONDS * 1000
    email_allowance_ms = DEFAULT_EMAIL_ALLOWANCE_SECONDS * 1000

    # Calculate start time working backwards
    total_buffer_ms = email_allowance_ms + safety_margin_ms + predicted_duration_ms + queue_delay_ms
    planned_start_at = completion_deadline - timedelta(milliseconds=total_buffer_ms)

    # Check feasibility
    is_feasible = planned_start_at >= now
    earliest_feasible_completion = None
    if not is_feasible:
        # Calculate earliest feasible completion if we start now
        earliest_start = now
        earliest_completion = earliest_start + timedelta(
            milliseconds=queue_delay_ms + predicted_duration_ms + email_allowance_ms
        )
        earliest_feasible_completion = earliest_completion

    result = {
        'completion_deadline': completion_deadline.isoformat(),
        'planned_start_at': planned_start_at.isoformat(),
        'is_feasible': is_feasible,
        'components': {
            'email_allowance_ms': email_allowance_ms,
            'safety_margin_ms': safety_margin_ms,
            'predicted_duration_ms': predicted_duration_ms,
            'queue_delay_ms': queue_delay_ms,
            'total_buffer_ms': total_buffer_ms,
        },
        'duration_source': duration_source,
        'duration_stats': duration_stats,
        'queue_info': queue_info,
        'earliest_feasible_completion': earliest_feasible_completion.isoformat() if earliest_feasible_completion else None,
        'minutes_before_deadline': int(
            (completion_deadline - planned_start_at).total_seconds() / 60
        ),
    }

    return result


async def record_execution_duration(
    *,
    execution_id: int,
    duration_ms: int,
    session,
) -> None:
    """Record actual execution duration for future estimates."""
    execution = await session.get(ScheduledExecution, execution_id)
    if execution:
        execution.actual_execution_duration_ms = duration_ms
        await session.commit()


async def get_deadline_feasibility(
    *,
    completion_deadline: datetime,
    tool_name: str | None = None,
    session=None,
) -> dict[str, Any]:
    """Check if a deadline is feasible and provide alternatives."""
    result = await calculate_optimal_start_time(
        completion_deadline=completion_deadline,
        tool_name=tool_name,
        session=session,
    )

    now = _now_utc()
    deadline_str = result['completion_deadline']
    if isinstance(deadline_str, str):
        deadline = datetime.fromisoformat(deadline_str)
    else:
        deadline = deadline_str
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)

    time_until_deadline = (deadline - now).total_seconds()
    buffer_minutes = result['components']['total_buffer_ms'] / 1000 / 60

    feasibility = {
        'is_feasible': result['is_feasible'],
        'completion_deadline': deadline.isoformat(),
        'planned_start_at': result['planned_start_at'],
        'minutes_until_deadline': int(time_until_deadline / 60),
        'required_buffer_minutes': round(buffer_minutes, 1),
        'slack_minutes': round((time_until_deadline - result['components']['total_buffer_ms'] / 1000) / 60, 1),
        'duration_source': result['duration_source'],
        'recommendation': None,
    }

    if result['is_feasible']:
        if result['components']['total_buffer_ms'] / 1000 / 60 > 60:
            feasibility['recommendation'] = (
                f'Deadline is feasible with {round(buffer_minutes)} minutes of buffer. '
                f'Work should start at {result["planned_start_at"]}.'
            )
        else:
            feasibility['recommendation'] = (
                f'Deadline is feasible but tight ({round(buffer_minutes)} minutes buffer). '
                f'Work should start immediately at {result["planned_start_at"]}.'
            )
    else:
        feasibility['recommendation'] = (
            f'Deadline is NOT feasible. Even starting now, earliest completion is '
            f'{result["earliest_feasible_completion"]}. '
            f'Consider extending the deadline or reducing scope.'
        )

    return feasibility