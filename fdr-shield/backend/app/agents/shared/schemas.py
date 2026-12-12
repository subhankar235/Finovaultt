"""Validated task contracts for Command Center agent hand-offs."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


AgentName = Literal["planner", "researcher", "executor", "reviewer"]
TaskStatus = Literal[
    "pending", "planning", "running", "waiting", "requires_approval",
    "succeeded", "completed", "partially_completed", "failed", "cancelled", "blocked",
    "skipped",
]


class AgentTask(BaseModel):
    """Durable task view derived from the server-validated registered-tool plan."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=500)
    assigned_agent: AgentName = "executor"
    tool: str = Field(min_length=1, max_length=100)
    args: dict[str, Any] = Field(default_factory=dict)
    dependencies: list[str] = Field(default_factory=list)
    condition: dict[str, Any] | None = None
    status: TaskStatus = "pending"
    priority: Literal["low", "normal", "high"] = "normal"
    complexity: Literal["low", "medium", "high"] = "medium"
    required_tools: list[str] = Field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
    retry_count: int = Field(default=0, ge=0)
    started_at: datetime | None = None
    completed_at: datetime | None = None


class ReviewerDecision(BaseModel):
    """Reviewer output; acceptance is based on persisted task evidence."""

    model_config = ConfigDict(extra="forbid")

    accepted: bool
    complete: bool
    feedback: list[str] = Field(default_factory=list)
    successful_task_ids: list[str] = Field(default_factory=list)
    unsuccessful_task_ids: list[str] = Field(default_factory=list)
