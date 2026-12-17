"""Intent understanding for dynamic AI scheduling.

Parses natural language scheduling requests into structured schedule definitions
using the existing LLM infrastructure. Distinguishes start times from completion
deadlines, identifies recurrence, dependencies, conditions, and notification needs.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import get_settings
from app.core.exceptions import InvalidStateTransition

logger = logging.getLogger(__name__)

# Temporal expression patterns for deterministic extraction
TIME_PATTERNS = [
    # "at 10 AM tomorrow", "at 2:30 PM on Friday"
    re.compile(
        r'\bat\s+(\d{1,2}):?(\d{2})?\s*(am|pm)?\s+(tomorrow|next\s+\w+day|monday|tuesday|wednesday|thursday|friday|saturday|sunday)',
        re.I,
    ),
    # "in 30 minutes", "in 2 hours", "in 3 days"
    re.compile(
        r'\bin\s+(\d+)\s+(minutes?|hours?|days?|weeks?)\b',
        re.I,
    ),
    # "tomorrow at 10 AM", "next Monday at 2 PM"
    re.compile(
        r'(tomorrow|next\s+\w+day|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s+at\s+(\d{1,2}):?(\d{2})?\s*(am|pm)?',
        re.I,
    ),
    # "by 12 PM", "before 5 PM", "by Friday"
    re.compile(
        r'\b(by|before|until)\s+(\d{1,2}):?(\d{2})?\s*(am|pm)?',
        re.I,
    ),
    # "every 17 hours", "every 30 minutes", "daily", "weekly"
    re.compile(
        r'\bevery\s+(\d+)\s+(minutes?|hours?|days?|weeks?|months?)\b',
        re.I,
    ),
    # "every day", "every week", "every month"
    re.compile(
        r'\bevery\s+(day|week|month|year)\b',
        re.I,
    ),
]

# Keywords that indicate completion deadline vs start time
DEADLINE_KEYWORDS = {
    'by', 'before', 'until', 'no later than', 'not later than',
    'complete by', 'finish by', 'done by', 'send by',
}
START_KEYWORDS = {
    'at', 'start at', 'begin at', 'from', 'starting',
}


def _parse_iso_or_none(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _now_in_tz(tz_name: str) -> datetime:
    try:
        zone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, TypeError):
        zone = timezone.utc
    return datetime.now(zone)


class ScheduleIntent:
    """Parsed scheduling intent from natural language."""

    def __init__(
        self,
        *,
        raw_text: str,
        action: str,  # 'create', 'list', 'pause', 'resume', 'cancel', 'update', 'execute', 'history'
        start_at: datetime | None = None,
        completion_deadline: datetime | None = None,
        timezone_name: str = 'UTC',
        recurrence: str | None = None,  # RFC 5545 RRULE or None
        recurrence_count: int | None = None,
        tools_needed: list[str] | None = None,
        dependencies: list[str] | None = None,
        conditions: list[dict] | None = None,
        completion_criteria: dict | None = None,
        notification_required: bool = True,
        notification_recipient: str | None = None,
        confidence: float = 0.0,
        missing_info: list[str] | None = None,
        unavailable_capabilities: list[str] | None = None,
    ):
        self.raw_text = raw_text
        self.action = action
        self.start_at = start_at
        self.completion_deadline = completion_deadline
        self.timezone_name = timezone_name
        self.recurrence = recurrence
        self.recurrence_count = recurrence_count
        self.tools_needed = tools_needed or []
        self.dependencies = dependencies or []
        self.conditions = conditions or []
        self.completion_criteria = completion_criteria or {}
        self.notification_required = notification_required
        self.notification_recipient = notification_recipient
        self.confidence = confidence
        self.missing_info = missing_info or []
        self.unavailable_capabilities = unavailable_capabilities or []

    def to_dict(self) -> dict[str, Any]:
        return {
            'raw_text': self.raw_text,
            'action': self.action,
            'start_at': self.start_at.isoformat() if self.start_at else None,
            'completion_deadline': self.completion_deadline.isoformat() if self.completion_deadline else None,
            'timezone_name': self.timezone_name,
            'recurrence': self.recurrence,
            'recurrence_count': self.recurrence_count,
            'tools_needed': self.tools_needed,
            'dependencies': self.dependencies,
            'conditions': self.conditions,
            'completion_criteria': self.completion_criteria,
            'notification_required': self.notification_required,
            'notification_recipient': self.notification_recipient,
            'confidence': self.confidence,
            'missing_info': self.missing_info,
            'unavailable_capabilities': self.unavailable_capabilities,
        }


def _extract_temporal_info(text: str, now: datetime) -> dict[str, Any]:
    """Deterministically extract temporal expressions from text."""
    result: dict[str, Any] = {
        'start_at': None,
        'completion_deadline': None,
        'recurrence': None,
        'recurrence_count': None,
        'timezone_name': 'UTC',
    }

    lower = text.lower()

    # Check for deadline keywords
    is_deadline = any(kw in lower for kw in DEADLINE_KEYWORDS)

    # Extract "in X minutes/hours/days" relative time
    for pattern in TIME_PATTERNS:
        match = pattern.search(text)
        if match:
            groups = match.groups()
            if groups[0] and groups[0].isdigit():
                # "in X unit" pattern
                amount = int(groups[0])
                unit = groups[1].lower() if groups[1] else 'minute'
                if unit.startswith('minute'):
                    delta = timedelta(minutes=amount)
                elif unit.startswith('hour'):
                    delta = timedelta(hours=amount)
                elif unit.startswith('day'):
                    delta = timedelta(days=amount)
                elif unit.startswith('week'):
                    delta = timedelta(weeks=amount)
                elif unit.startswith('month'):
                    delta = timedelta(days=amount * 30)
                else:
                    delta = timedelta(minutes=amount)

                target_time = now + delta
                if is_deadline:
                    result['completion_deadline'] = target_time
                else:
                    result['start_at'] = target_time
                break
            elif groups[0] in ('tomorrow', 'next'):
                # "tomorrow at X" or "next weekday"
                if groups[0] == 'tomorrow':
                    target_date = (now + timedelta(days=1)).date()
                else:
                    # "next weekday" - find next occurrence of that weekday
                    weekday_name = groups[1] if len(groups) > 1 else None
                    if weekday_name:
                        weekday_map = {
                            'monday': 0, 'tuesday': 1, 'wednesday': 2,
                            'thursday': 3, 'friday': 4, 'saturday': 5, 'sunday': 6,
                        }
                        target_weekday = weekday_map.get(weekday_name.lower(), 0)
                        days_ahead = (target_weekday - now.weekday()) % 7
                        if days_ahead == 0:
                            days_ahead = 7  # next week
                        target_date = (now + timedelta(days=days_ahead)).date()
                    else:
                        target_date = (now + timedelta(days=1)).date()

                # Try to extract time from the same match context
                time_match = re.search(
                    r'(\d{1,2}):?(\d{2})?\s*(am|pm)?',
                    text[match.end():match.end() + 10],
                    re.I,
                )
                if time_match:
                    hour = int(time_match.group(1))
                    minute = int(time_match.group(2)) if time_match.group(2) else 0
                    ampm = time_match.group(3)
                    if ampm and ampm.lower() == 'pm' and hour != 12:
                        hour += 12
                    elif ampm and ampm.lower() == 'am' and hour == 12:
                        hour = 0
                    target_time = now.replace(
                        year=target_date.year, month=target_date.month,
                        day=target_date.day, hour=hour, minute=minute,
                        second=0, microsecond=0,
                    )
                else:
                    target_time = now.replace(
                        year=target_date.year, month=target_date.month,
                        day=target_date.day, hour=9, minute=0,
                        second=0, microsecond=0,
                    )

                if is_deadline:
                    result['completion_deadline'] = target_time
                else:
                    result['start_at'] = target_time
                break

    # Extract "by X" / "before X" deadline patterns
    deadline_match = re.search(
        r'\b(?:by|before|until)\s+(\d{1,2}):?(\d{2})?\s*(am|pm)?',
        text, re.I,
    )
    if deadline_match and is_deadline:
        hour = int(deadline_match.group(1))
        minute = int(deadline_match.group(2)) if deadline_match.group(2) else 0
        ampm = deadline_match.group(3)
        if ampm and ampm.lower() == 'pm' and hour != 12:
            hour += 12
        elif ampm and ampm.lower() == 'am' and hour == 12:
            hour = 0
        target_time = now.replace(
            hour=hour, minute=minute, second=0, microsecond=0,
        )
        # If the time has already passed today, assume tomorrow
        if target_time <= now:
            target_time += timedelta(days=1)
        result['completion_deadline'] = target_time

    # Extract recurrence patterns
    recurrence_match = re.search(
        r'\bevery\s+(\d+)\s+(minutes?|hours?|days?|weeks?|months?)\b',
        text, re.I,
    )
    if recurrence_match:
        amount = int(recurrence_match.group(1))
        unit = recurrence_match.group(2).lower()
        if unit.startswith('minute'):
            result['recurrence'] = f'FREQ=MINUTELY;INTERVAL={amount}'
        elif unit.startswith('hour'):
            result['recurrence'] = f'FREQ=HOURLY;INTERVAL={amount}'
        elif unit.startswith('day'):
            result['recurrence'] = f'FREQ=DAILY;INTERVAL={amount}'
        elif unit.startswith('week'):
            result['recurrence'] = f'FREQ=WEEKLY;INTERVAL={amount}'
        elif unit.startswith('month'):
            result['recurrence'] = f'FREQ=MONTHLY;INTERVAL={amount}'
    else:
        for unit_word, freq in [('day', 'DAILY'), ('week', 'WEEKLY'), ('month', 'MONTHLY'), ('year', 'YEARLY')]:
            if re.search(rf'\bevery\s+{unit_word}\b', text, re.I):
                result['recurrence'] = f'FREQ={freq}'
                break

    return result


def _detect_action(text: str) -> str:
    """Detect the scheduling action from natural language."""
    lower = text.lower()
    if any(kw in lower for kw in ['cancel', 'delete', 'remove']):
        return 'cancel'
    if any(kw in lower for kw in ['pause', 'suspend']):
        return 'pause'
    if any(kw in lower for kw in ['resume', 'restart', 'unpause']):
        return 'resume'
    if any(kw in lower for kw in ['show', 'list', 'view', 'my schedules', 'upcoming']):
        return 'list'
    if any(kw in lower for kw in ['history', 'execution', 'past runs']):
        return 'history'
    if any(kw in lower for kw in ['update', 'change', 'modify', 'edit', 'reschedule']):
        return 'update'
    if any(kw in lower for kw in ['run now', 'execute now', 'start now']):
        return 'execute'
    return 'create'


async def parse_scheduling_intent(
    text: str,
    *,
    available_tools: list[dict[str, Any]] | None = None,
    user_timezone: str = 'UTC',
    now: datetime | None = None,
) -> ScheduleIntent:
    """Parse a natural language scheduling request into a structured intent.

    Uses deterministic pattern extraction for temporal expressions and
    LLM-based semantic understanding for intent classification, tool mapping,
    and deadline vs start-time disambiguation.
    """
    settings = get_settings()
    now = now or datetime.now(timezone.utc)

    # Deterministic temporal extraction
    temporal = _extract_temporal_info(text, now.astimezone(ZoneInfo(user_timezone)) if user_timezone != 'UTC' else now)

    action = _detect_action(text)

    # If LLM is available, use it for semantic understanding
    if settings.command_llm_enabled:
        try:
            from app.services.llm_service import request_command_llm
            if request_command_llm:
                tool_catalog_json = json.dumps(
                    available_tools or [],
                    separators=(',', ':'),
                )
                prompt = (
                    "You are a scheduling intent parser. Analyze the user's request "
                    "and extract scheduling intent. Respond with valid JSON only.\n\n"
                    f"User request: {text}\n"
                    f"Current time (UTC): {now.isoformat()}\n"
                    f"User timezone: {user_timezone}\n"
                    f"Available tools: {tool_catalog_json}\n\n"
                    "Extract and return:\n"
                    "1. action: one of 'create', 'list', 'pause', 'resume', 'cancel', 'update', 'execute', 'history'\n"
                    "2. start_at: ISO-8601 datetime if the user wants work to START at a specific time\n"
                    "3. completion_deadline: ISO-8601 datetime if the user wants work COMPLETED by a deadline\n"
                    "4. timezone_name: IANA timezone string\n"
                    "5. recurrence: RFC 5545 RRULE string or null\n"
                    "6. recurrence_count: integer count or null\n"
                    "7. tools_needed: list of tool names from available tools that can fulfill the request\n"
                    "8. dependencies: list of task IDs that must complete first\n"
                    "9. completion_criteria: object describing what constitutes successful completion\n"
                    "10. notification_required: boolean\n"
                    "11. notification_recipient: email string or null\n"
                    "12. confidence: float 0-1\n"
                    "13. missing_info: list of strings for information needed from user\n"
                    "14. unavailable_capabilities: list of requested capabilities not in available tools\n\n"
                    "Key distinction: 'by 5 PM' or 'before noon' = completion_deadline. "
                    "'at 5 PM' or 'start at 5 PM' = start_at.\n"
                    "If ambiguous, prefer completion_deadline and set confidence lower.\n"
                )

                response = await request_command_llm(
                    get_settings(),
                    {
                        'temperature': 0,
                        'messages': [
                            {'role': 'system', 'content': prompt},
                            {'role': 'user', 'content': text},
                        ],
                    },
                )

                content = response[0] if response and response[0] else '{}'
                # Clean markdown code blocks if present
                if content.startswith('```'):
                    content = content.split('\n', 1)[1] if '\n' in content else content[3:]
                    if content.rstrip().endswith('```'):
                        content = content.rstrip()[:-3].strip()

                parsed = json.loads(content)

                intent = ScheduleIntent(
                    raw_text=text,
                    action=parsed.get('action', action),
                    start_at=_parse_iso_or_none(parsed.get('start_at')),
                    completion_deadline=_parse_iso_or_none(parsed.get('completion_deadline')),
                    timezone_name=parsed.get('timezone_name', user_timezone),
                    recurrence=parsed.get('recurrence') or temporal.get('recurrence'),
                    recurrence_count=parsed.get('recurrence_count'),
                    tools_needed=parsed.get('tools_needed', []),
                    dependencies=parsed.get('dependencies', []),
                    conditions=parsed.get('conditions', []),
                    completion_criteria=parsed.get('completion_criteria', {}),
                    notification_required=parsed.get('notification_required', True),
                    notification_recipient=parsed.get('notification_recipient'),
                    confidence=parsed.get('confidence', 0.5),
                    missing_info=parsed.get('missing_info', []),
                    unavailable_capabilities=parsed.get('unavailable_capabilities', []),
                )

                # Merge deterministic temporal results where LLM didn't provide
                if not intent.start_at and temporal.get('start_at'):
                    intent.start_at = temporal['start_at']
                if not intent.completion_deadline and temporal.get('completion_deadline'):
                    intent.completion_deadline = temporal['completion_deadline']
                if not intent.recurrence and temporal.get('recurrence'):
                    intent.recurrence = temporal['recurrence']

                return intent

        except Exception as exc:
            logger.warning('LLM intent parsing failed, falling back to deterministic', exc_info=exc)

    # Fallback: deterministic parsing only
    return ScheduleIntent(
        raw_text=text,
        action=action,
        start_at=temporal.get('start_at'),
        completion_deadline=temporal.get('completion_deadline'),
        timezone_name=user_timezone,
        recurrence=temporal.get('recurrence'),
        recurrence_count=temporal.get('recurrence_count'),
        confidence=0.4,
        missing_info=[] if temporal.get('start_at') or temporal.get('completion_deadline') else [
            'Please specify when you want this to run (start time or completion deadline).',
        ],
    )


def build_trigger_definition(intent: ScheduleIntent | dict) -> dict[str, Any]:
    """Build a trigger_definition dict from a parsed intent."""
    # Normalize to ScheduleIntent if dict is passed
    if isinstance(intent, dict):
        # Convert ISO strings back to datetime objects
        start_at = None
        if intent.get('start_at'):
            start_at = _parse_iso_or_none(intent['start_at'])
        completion_deadline = None
        if intent.get('completion_deadline'):
            completion_deadline = _parse_iso_or_none(intent['completion_deadline'])
        
        intent = ScheduleIntent(
            raw_text=intent.get('raw_text', ''),
            action=intent.get('action', 'create'),
            start_at=start_at,
            completion_deadline=completion_deadline,
            timezone_name=intent.get('timezone_name', 'UTC'),
            recurrence=intent.get('recurrence'),
            recurrence_count=intent.get('recurrence_count'),
            tools_needed=intent.get('tools_needed', []),
            dependencies=intent.get('dependencies', []),
            conditions=intent.get('conditions', []),
            completion_criteria=intent.get('completion_criteria', {}),
            notification_required=intent.get('notification_required', True),
            notification_recipient=intent.get('notification_recipient'),
            confidence=intent.get('confidence', 0.0),
            missing_info=intent.get('missing_info', []),
            unavailable_capabilities=intent.get('unavailable_capabilities', []),
        )

    trigger: dict[str, Any] = {'kind': 'temporal'}

    if intent.recurrence:
        trigger['mode'] = 'rrule'
        trigger['rrule'] = intent.recurrence
        if intent.recurrence_count:
            trigger['rrule'] += f';COUNT={intent.recurrence_count}'
        # dtstart will be set by the schedule service to current time
    elif intent.start_at:
        trigger['mode'] = 'once'
        trigger['run_at'] = intent.start_at.isoformat()
    elif intent.completion_deadline:
        # For deadline-based schedules, the trigger is the planned start time
        # which will be calculated by the deadline service
        trigger['mode'] = 'deadline'
        trigger['completion_deadline'] = intent.completion_deadline.isoformat()
        trigger['predicted_duration_seconds'] = None  # Will be calculated
    else:
        trigger['mode'] = 'once'
        trigger['run_at'] = datetime.now(timezone.utc).isoformat()

    return trigger