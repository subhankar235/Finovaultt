"""Validated temporal schedule definitions, ownership, and lifecycle."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrulestr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidStateTransition, NotFound
from app.models.workflow import ScheduledExecution, ScheduledTask
from app.services.audit_service import record

ALLOWED_RRULE_PARTS = {
    'FREQ', 'INTERVAL', 'BYDAY', 'BYMONTHDAY', 'BYMONTH', 'BYSETPOS',
    'COUNT', 'UNTIL', 'WKST', 'BYWEEKNO', 'BYYEARDAY', 'BYHOUR', 'BYMINUTE',
}
MAX_ONCE_HORIZON = timedelta(days=366)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise InvalidStateTransition('Schedule times must include a timezone offset.')
    return value.astimezone(timezone.utc)


def validate_trigger(trigger: dict, timezone_name: str, now: datetime | None = None) -> datetime | None:
    if not isinstance(trigger, dict) or trigger.get('kind') != 'temporal':
        raise InvalidStateTransition(
            'Only temporal triggers are currently supported. Event, condition, and dependency '
            'triggers require registered evaluators and are not enabled.'
        )
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, TypeError) as exc:
        raise InvalidStateTransition('Enter a valid IANA timezone, for example Asia/Kolkata.') from exc
    now_utc = now or datetime.now(timezone.utc)
    now_local = now_utc.astimezone(zone)
    mode = trigger.get('mode')
    if mode == 'once':
        try:
            requested = datetime.fromisoformat(str(trigger.get('run_at', '')))
        except (TypeError, ValueError) as exc:
            raise InvalidStateTransition('A one-time schedule needs a valid ISO-8601 run_at time.') from exc
        if requested.tzinfo is None:
            requested = requested.replace(tzinfo=zone)
        requested_utc = requested.astimezone(timezone.utc)
        if requested_utc <= now_utc:
            raise InvalidStateTransition('Scheduled time must be in the future.')
        if requested_utc > now_utc + MAX_ONCE_HORIZON:
            raise InvalidStateTransition('One-time schedules can be at most 366 days ahead.')
        return requested_utc
    if mode == 'deadline':
        # Deadline-based schedule: the actual start time will be calculated
        # by the deadline service. The trigger stores the deadline for reference.
        deadline_str = trigger.get('completion_deadline', '')
        if not deadline_str:
            raise InvalidStateTransition('Deadline-based trigger needs a completion_deadline.')
        try:
            deadline = datetime.fromisoformat(deadline_str)
        except (TypeError, ValueError) as exc:
            raise InvalidStateTransition('Deadline needs a valid ISO-8601 time.') from exc
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=zone)
        deadline_utc = deadline.astimezone(timezone.utc)
        if deadline_utc <= now_utc:
            raise InvalidStateTransition('Completion deadline must be in the future.')
        # Return the deadline as the next_run_at; the dispatcher will adjust
        # based on predicted duration.
        return deadline_utc
    if mode != 'rrule':
        raise InvalidStateTransition('Use a temporal trigger with mode=once, mode=deadline, or mode=rrule.')

    rule_text = str(trigger.get('rrule', '')).strip().upper()
    if not rule_text or len(rule_text) > 500:
        raise InvalidStateTransition('Provide a valid RFC 5545 RRULE (maximum 500 characters).')
    parts = {}
    for part in rule_text.split(';'):
        if '=' not in part:
            raise InvalidStateTransition('Malformed recurrence rule.')
        key, value = part.split('=', 1)
        if key not in ALLOWED_RRULE_PARTS or not value:
            raise InvalidStateTransition(f'Unsupported recurrence rule component: {key}.')
        parts[key] = value
    if 'FREQ' not in parts or ('COUNT' in parts and 'UNTIL' in parts):
        raise InvalidStateTransition('Recurrence needs FREQ and cannot combine COUNT with UNTIL.')
    try:
        dtstart = datetime.fromisoformat(trigger['dtstart']).astimezone(zone) \
            if trigger.get('dtstart') else now_local
        rule = rrulestr(rule_text, dtstart=dtstart)
        next_local = rule.after(now_local, inc=False)
    except (ValueError, TypeError, OverflowError) as exc:
        raise InvalidStateTransition('The recurrence rule is invalid.') from exc
    if next_local is None:
        raise InvalidStateTransition('The recurrence rule has no future occurrence.')
    return next_local.astimezone(timezone.utc)


def calculate_next(schedule: ScheduledTask, after: datetime) -> datetime | None:
    trigger = schedule.trigger_definition
    if trigger.get('mode') == 'once':
        return None
    zone = ZoneInfo(schedule.timezone)
    try:
        dtstart = datetime.fromisoformat(trigger['dtstart']).astimezone(zone)
        rule = rrulestr(trigger['rrule'], dtstart=dtstart)
        occurrence = rule.after(after.astimezone(zone), inc=False)
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    return occurrence.astimezone(timezone.utc) if occurrence else None


async def create_schedule(
    session: AsyncSession, user, data: dict, ip: str,
) -> ScheduledTask:
    from app.services.command_service import _validate_request_safety
    _validate_request_safety(data['command_text'])
    trigger = dict(data['trigger_definition'])
    if trigger.get('mode') == 'rrule':
        zone = ZoneInfo(data['timezone'])
        trigger['dtstart'] = datetime.now(timezone.utc).astimezone(zone).isoformat()
    next_run = validate_trigger(trigger, data['timezone'])
    schedule = ScheduledTask(
        user_id=user.id,
        organization_id=user.institution_id,
        name=data['name'].strip(),
        command_text=data['command_text'].strip(),
        trigger_definition=trigger,
        timezone=data['timezone'],
        next_run_at=next_run,
        status='active',
        notify_on_completion=data.get('notify_on_completion', True),
        # Deadline-aware fields
        requested_start_at=data.get('requested_start_at'),
        requested_completion_deadline=data.get('requested_completion_deadline'),
        trigger_type=data.get('trigger_type'),
        intent=data.get('intent'),
        normalized_intent=data.get('normalized_intent'),
        execution_plan=data.get('execution_plan'),
        completion_criteria=data.get('completion_criteria'),
        notification_policy=data.get('notification_policy'),
        predicted_duration_seconds=data.get('predicted_duration_seconds'),
        predicted_queue_delay_seconds=data.get('predicted_queue_delay_seconds'),
        execution_history=data.get('execution_history'),
    )
    session.add(schedule)
    await session.flush()
    await record(
        session, user.id, 'scheduled_task', schedule.id, 'SCHEDULE_CREATED', ip,
        {'status': [None, 'active'], 'name': [None, schedule.name],
         'next_run_at': [None, next_run.isoformat() if next_run else None]},
        institution_id=user.institution_id,
    )
    await session.commit()
    await session.refresh(schedule)
    return schedule


async def owned_schedule(session: AsyncSession, user_id: int, schedule_id: int, *, lock=False):
    query = select(ScheduledTask).where(
        ScheduledTask.id == schedule_id, ScheduledTask.user_id == user_id,
    )
    if lock:
        query = query.with_for_update()
    schedule = await session.scalar(query)
    if schedule is None:
        raise NotFound('Schedule not found.')
    return schedule


async def list_schedules(session: AsyncSession, user_id: int) -> list[ScheduledTask]:
    rows = await session.scalars(
        select(ScheduledTask).where(ScheduledTask.user_id == user_id)
        .order_by(ScheduledTask.created_at.desc()).limit(100)
    )
    return list(rows.all())


async def update_schedule(session: AsyncSession, user, schedule_id: int, data: dict, ip: str):
    schedule = await owned_schedule(session, user.id, schedule_id, lock=True)
    if schedule.status in {'cancelled', 'completed', 'error'}:
        raise InvalidStateTransition('A terminal schedule cannot be edited.')
    if data.get('command_text') is not None:
        from app.services.command_service import _validate_request_safety
        _validate_request_safety(data['command_text'])
    before = {'name': schedule.name, 'command_text': schedule.command_text,
              'trigger_definition': schedule.trigger_definition,
              'timezone': schedule.timezone, 'notify_on_completion': schedule.notify_on_completion}
    for field in ('name', 'command_text', 'notify_on_completion'):
        if data.get(field) is not None:
            setattr(schedule, field, data[field].strip() if isinstance(data[field], str) else data[field])
    if data.get('timezone') is not None:
        schedule.timezone = data['timezone']
    if data.get('trigger_definition') is not None:
        schedule.trigger_definition = dict(data['trigger_definition'])
        if schedule.trigger_definition.get('mode') == 'rrule':
            zone = ZoneInfo(schedule.timezone)
            schedule.trigger_definition['dtstart'] = datetime.now(timezone.utc).astimezone(zone).isoformat()
    schedule.next_run_at = validate_trigger(schedule.trigger_definition, schedule.timezone)
    # Update deadline-aware fields if provided
    for field in ('requested_start_at', 'requested_completion_deadline', 'trigger_type',
                  'intent', 'normalized_intent', 'execution_plan', 'completion_criteria',
                  'notification_policy', 'predicted_duration_seconds',
                  'predicted_queue_delay_seconds', 'execution_history', 'deadline_met',
                  'deadline_miss_reason'):
        if data.get(field) is not None:
            setattr(schedule, field, data[field])
    await record(
        session, user.id, 'scheduled_task', schedule.id, 'SCHEDULE_UPDATED', ip,
        {'schedule': [before, {'name': schedule.name, 'command_text': schedule.command_text,
         'trigger_definition': schedule.trigger_definition, 'timezone': schedule.timezone,
         'notify_on_completion': schedule.notify_on_completion}]},
        institution_id=user.institution_id,
    )
    await session.commit()
    await session.refresh(schedule)
    return schedule


async def set_schedule_status(session: AsyncSession, user, schedule_id: int, status: str, ip: str):
    schedule = await owned_schedule(session, user.id, schedule_id, lock=True)
    if status == 'active':
        if schedule.status not in {'paused'}:
            raise InvalidStateTransition('Only a paused schedule can be resumed.')
        schedule.next_run_at = validate_trigger(schedule.trigger_definition, schedule.timezone)
    elif status == 'paused':
        if schedule.status != 'active':
            raise InvalidStateTransition('Only an active schedule can be paused.')
    elif status == 'cancelled':
        if schedule.status in {'cancelled', 'completed'}:
            raise InvalidStateTransition('Schedule is already terminal.')
    previous = schedule.status
    schedule.status = status
    await record(
        session, user.id, 'scheduled_task', schedule.id, f'SCHEDULE_{status.upper()}', ip,
        {'status': [previous, status]}, institution_id=user.institution_id,
    )
    await session.commit()
    await session.refresh(schedule)
    return schedule


async def get_executions(session: AsyncSession, user_id: int, schedule_id: int, limit=100):
    await owned_schedule(session, user_id, schedule_id)
    rows = await session.scalars(
        select(ScheduledExecution)
        .where(ScheduledExecution.scheduled_task_id == schedule_id)
        .order_by(ScheduledExecution.scheduled_for.desc()).limit(limit)
    )
    return list(rows.all())
