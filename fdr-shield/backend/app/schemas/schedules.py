from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=200)
    command_text: str = Field(min_length=1, max_length=2000)
    timezone: str = Field(min_length=1, max_length=80)
    trigger_definition: dict[str, Any]
    notify_on_completion: bool = True
    # Deadline-aware scheduling fields
    requested_start_at: datetime | None = None
    requested_completion_deadline: datetime | None = None
    trigger_type: str | None = None
    intent: str | None = None
    normalized_intent: dict[str, Any] | None = None
    execution_plan: dict[str, Any] | None = None
    completion_criteria: dict[str, Any] | None = None
    notification_policy: dict[str, Any] | None = None


class SchedulePatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str | None = Field(default=None, min_length=1, max_length=200)
    command_text: str | None = Field(default=None, min_length=1, max_length=2000)
    timezone: str | None = Field(default=None, min_length=1, max_length=80)
    trigger_definition: dict[str, Any] | None = None
    notify_on_completion: bool | None = None
    # Deadline-aware scheduling fields
    requested_start_at: datetime | None = None
    requested_completion_deadline: datetime | None = None
    trigger_type: str | None = None
    intent: str | None = None
    normalized_intent: dict[str, Any] | None = None
    execution_plan: dict[str, Any] | None = None
    completion_criteria: dict[str, Any] | None = None
    notification_policy: dict[str, Any] | None = None
    deadline_met: bool | None = None
    deadline_miss_reason: str | None = None
    predicted_duration_seconds: int | None = None
    predicted_queue_delay_seconds: int | None = None
    execution_history: list | None = None


class ScheduleAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reason: str = Field(default='User requested schedule change', max_length=500)


def _datetime(value: datetime | None):
    return value.isoformat() if value else None


def schedule_out(schedule) -> dict:
    return {
        'id': schedule.id,
        'name': schedule.name,
        'command_text': schedule.command_text,
        'trigger_definition': schedule.trigger_definition,
        'timezone': schedule.timezone,
        'next_run_at': _datetime(schedule.next_run_at),
        'last_run_at': _datetime(schedule.last_run_at),
        'status': schedule.status,
        'notify_on_completion': schedule.notify_on_completion,
        'created_at': _datetime(schedule.created_at),
        'updated_at': _datetime(schedule.updated_at),
        # Deadline-aware fields
        'requested_start_at': _datetime(schedule.requested_start_at),
        'requested_completion_deadline': _datetime(schedule.requested_completion_deadline),
        'trigger_type': schedule.trigger_type,
        'intent': schedule.intent,
        'normalized_intent': schedule.normalized_intent,
        'execution_plan': schedule.execution_plan,
        'completion_criteria': schedule.completion_criteria,
        'notification_policy': schedule.notification_policy,
        'deadline_met': schedule.deadline_met,
        'deadline_miss_reason': schedule.deadline_miss_reason,
        'predicted_duration_seconds': schedule.predicted_duration_seconds,
        'predicted_queue_delay_seconds': schedule.predicted_queue_delay_seconds,
        'execution_history': schedule.execution_history,
    }


def execution_out(execution) -> dict:
    return {
        'id': execution.id,
        'scheduled_task_id': execution.scheduled_task_id,
        'command_id': execution.command_id,
        'occurrence_key': execution.occurrence_key,
        'scheduled_for': _datetime(execution.scheduled_for),
        'planned_start_at': _datetime(execution.planned_start_at),
        'dispatcher_detected_at': _datetime(execution.dispatcher_detected_at),
        'queued_at': _datetime(execution.queued_at),
        'worker_received_at': _datetime(execution.worker_received_at),
        'started_at': _datetime(execution.started_at),
        'completed_at': _datetime(execution.completed_at),
        'notification_enqueued_at': _datetime(execution.notification_enqueued_at),
        'notification_sent_at': _datetime(execution.notification_sent_at),
        'status': execution.status,
        'result': execution.result,
        'error': execution.error,
        'attempt_count': execution.attempt_count,
        # Deadline-aware execution fields
        'actual_execution_duration_ms': execution.actual_execution_duration_ms,
        'deadline_met': execution.deadline_met,
        'deadline_miss_reason': execution.deadline_miss_reason,
        'execution_history': execution.execution_history,
    }
