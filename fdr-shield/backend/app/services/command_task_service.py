"""Persistence helpers for Command Center agent task execution records."""
from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.workflow import CommandTaskExecution


async def sync_command_tasks(session: AsyncSession, command_id: int,
                             actions: list[dict], steps: list[dict],
                             actor_id: int | None = None) -> None:
    """Upsert authoritative task status and result alongside command progress."""
    by_id = {step.get("task_id"): step for step in steps if step.get("task_id")}
    now = datetime.now(timezone.utc)
    for index, action in enumerate(actions, start=1):
        task_id = action.get("task_id") or f"task-{index}"
        dependencies = list(action.get("depends_on_tasks") or [])
        legacy_dependency = action.get("depends_on")
        if isinstance(legacy_dependency, int) and 1 <= legacy_dependency <= len(actions):
            prior = actions[legacy_dependency - 1]
            dependencies.append(prior.get("task_id") or f"task-{legacy_dependency}")
        from app.agents.planner.nodes import estimate_task_complexity
        complexity = action.get("complexity") or estimate_task_complexity(
            action, len(set(dependencies)), len(actions),
        )
        tool_name = action.get("tool") or "unknown"
        assigned_agent = action.get("assigned_agent")
        if assigned_agent is None:
            from app.services.command_tools import TOOLS
            definition = TOOLS.get(tool_name)
            assigned_agent = "researcher" if definition and definition.tool_type == "read" else "executor"
        step = by_id.get(task_id) or {}
        task = await session.scalar(select(CommandTaskExecution).where(
            CommandTaskExecution.command_id == command_id,
            CommandTaskExecution.task_id == task_id,
        ).with_for_update())
        status = step.get("status", "pending")
        if status not in {
            "pending", "planning", "running", "waiting", "requires_approval",
            "succeeded", "completed", "partially_completed", "failed", "cancelled", "blocked", "skipped",
        }:
            status = "failed"
        started_at = step.get("started_at")
        completed_at = step.get("completed_at")
        if isinstance(started_at, str):
            started_at = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        if isinstance(completed_at, str):
            completed_at = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
        if task is None:
            task = CommandTaskExecution(
                command_id=command_id,
                task_id=task_id,
                description=action.get("objective") or action.get("tool") or "Registered capability",
                assigned_agent=assigned_agent,
                tool=tool_name,
                args=action.get("args") or {},
                dependencies=dependencies,
                required_tools=[action["tool"]] if action.get("tool") else [],
                priority=action.get("priority", "normal"),
                complexity=complexity,
                status=status,
                stage=step.get("stage", status),
                tool_calls=[],
                result=step.get("result"),
                error=step.get("error"),
                retry_count=int(step.get("retry_count") or 0),
                idempotency_key=f"command:{command_id}:task:{task_id}",
                started_at=started_at or (now if status == "running" else None),
                completed_at=completed_at or (now if status in {"succeeded", "failed", "blocked", "cancelled"} else None),
            )
            session.add(task)
            await session.flush()
            from app.services.audit_service import record
            await record(session, actor_id, "command_task", task.id, "COMMAND_TASK_CREATED",
                         "system", {
                             "status": [None, status], "task_id": [None, task_id],
                             "complexity": [None, complexity],
                         },
                         actor_type="system")
        else:
            prior_status = task.status
            task.status = status
            task.stage = step.get("stage", status)
            task.result = step.get("result", task.result)
            task.error = step.get("error")
            task.retry_count = max(task.retry_count, int(step.get("retry_count") or 0))
            if status == "running" and task.started_at is None:
                task.started_at = started_at or now
            if status in {"succeeded", "failed", "blocked", "cancelled", "skipped"}:
                task.completed_at = completed_at or now
            elif status in {"pending", "waiting", "requires_approval"}:
                task.completed_at = None
            if status == "running" and prior_status != "running":
                task.tool_calls = [*task.tool_calls, {
                    "tool": task.tool, "stage": "started", "occurred_at": now.isoformat(),
                }]
            elif status in {"succeeded", "failed"} and prior_status != status:
                task.tool_calls = [*task.tool_calls, {
                    "tool": task.tool, "stage": status,
                    "occurred_at": now.isoformat(),
                }]
            if prior_status != status:
                from app.services.audit_service import record
                await record(session, actor_id, "command_task", task.id, "COMMAND_TASK_STATUS_CHANGED",
                    "system", {"status": [prior_status, status], "task_id": [task_id, task_id]},
                    actor_type="system")
    await session.flush()


async def get_command_tasks(session: AsyncSession, command_id: int) -> list[dict]:
    """Load task records in stable plan order."""
    rows = list((await session.scalars(select(CommandTaskExecution).where(
        CommandTaskExecution.command_id == command_id
    ).order_by(CommandTaskExecution.id))).all())
    return [{
        "task_id": row.task_id, "description": row.description,
        "assigned_agent": row.assigned_agent, "tool": row.tool,
        "dependencies": row.dependencies, "status": row.status,
        "complexity": row.complexity,
        "result": row.result, "error": row.error,
        "retry_count": row.retry_count, "started_at": row.started_at,
        "completed_at": row.completed_at, "stage": row.stage,
        "tool_calls": row.tool_calls,
    } for row in rows]
