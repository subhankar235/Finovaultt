"""Typed state shared by the Command Center multi-agent graph."""
from __future__ import annotations

from typing import Any, TypedDict

from app.agents.shared.schemas import AgentTask, ReviewerDecision


class AgentState(TypedDict, total=False):
    command_id: int
    execution_id: str
    thread_id: str
    actor_id: int
    request: str
    plan: dict[str, Any]
    tool_registry: dict[str, Any]
    tasks: list[dict[str, Any]]
    stage: str
    approval_required: bool
    approval_granted: bool
    approval_context: dict[str, Any]
    research: dict[str, Any]
    completed_task_updates: list[dict[str, Any]]
    review: dict[str, Any]
    final_result: dict[str, Any]
    retry_round: int
    blocked_sweep_done: bool
    _agent_checkpoint_id: str | None
    error: str | None
