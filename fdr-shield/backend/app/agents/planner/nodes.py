"""Planner nodes adapt the existing validated command plan into agent tasks."""
from __future__ import annotations

from app.agents.shared.schemas import AgentTask


def estimate_task_complexity(action: dict, dependency_count: int, task_count: int) -> str:
    """Estimate structural complexity without claiming model certainty."""
    args = action.get("args") or {}
    if dependency_count >= 2 or len(args) >= 8:
        return "high"
    if dependency_count or task_count > 1 or bool(args):
        return "medium"
    return "low"


def build_tasks(plan: dict, tool_registry: dict) -> list[dict]:
    """Build task records from validated registered-tool actions (never user labels)."""
    actions = plan.get("actions") or [{
        "step": 1,
        "task_id": "task-1",
        "tool": plan.get("tool"),
        "objective": plan.get("objective"),
        "args": plan.get("args") or {},
        "depends_on_tasks": [],
    }]
    if not actions:
        raise ValueError("The validated command plan contains no actions.")

    tasks: list[dict] = []
    for index, action in enumerate(actions, start=1):
        tool_name = action.get("tool")
        tool = tool_registry.get(tool_name)
        if tool is None:
            raise ValueError("The plan references a capability outside the server registry.")
        task_id = action.get("task_id") or f"task-{index}"
        dependencies = list(action.get("depends_on_tasks") or [])
        legacy_dependency = action.get("depends_on")
        if legacy_dependency is not None:
            if not isinstance(legacy_dependency, int) or not 1 <= legacy_dependency < index:
                raise ValueError("The plan contains an invalid task dependency.")
            dependencies.append(actions[legacy_dependency - 1].get("task_id") or f"task-{legacy_dependency}")
        tasks.append(AgentTask(
            task_id=task_id,
            description=action.get("objective") or tool.description,
            assigned_agent="researcher" if tool.tool_type == "read" else "executor",
            tool=tool_name,
            args=action.get("args") or {},
            dependencies=list(dict.fromkeys(dependencies)),
            condition=action.get("condition"),
            status="pending",
            complexity=estimate_task_complexity(action, len(set(dependencies)), len(actions)),
            required_tools=[tool_name],
            priority="high" if tool.risk_class in {"high", "critical"} else "normal",
        ).model_dump(mode="json"))
    task_ids = {task["task_id"] for task in tasks}
    if len(task_ids) != len(tasks):
        raise ValueError("The plan contains duplicate task identifiers.")
    for task in tasks:
        if any(dep not in task_ids for dep in task["dependencies"]):
            raise ValueError("The plan contains an unknown task dependency.")

    # Reject cyclic plans before any task is persisted or dispatched. A stable
    # Kahn traversal also ensures the plan is a valid executable DAG.
    remaining = {task["task_id"]: set(task["dependencies"]) for task in tasks}
    resolved: set[str] = set()
    while remaining:
        ready = {
            task_id for task_id, dependencies in remaining.items()
            if dependencies.issubset(resolved)
        }
        if not ready:
            raise ValueError("The plan contains a cyclic task dependency.")
        resolved.update(ready)
        for task_id in ready:
            del remaining[task_id]
    return tasks
