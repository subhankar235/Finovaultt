"""Safe, structured agent messages for persisted Command Center traces."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def agent_message(agent: str, stage: str, *, task_id: str | None = None,
                  details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Create a small, non-sensitive execution event for progress reporting."""
    return {
        "agent": agent,
        "stage": stage,
        "task_id": task_id,
        "details": details or {},
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
