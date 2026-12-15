"""Executor node invokes existing task-level execution with bounded fan-out."""
from __future__ import annotations

import asyncio


async def execute_ready_tasks(state: dict) -> dict:
    """Run one ready batch; callback owns DB sessions and durable task writes."""
    execute_batch = state["execute_batch"]
    return await execute_batch(state["command_id"])


async def run_bounded(calls, limit: int):
    """Bound concurrent independent adapter calls."""
    semaphore = asyncio.Semaphore(limit)

    async def bounded(call):
        async with semaphore:
            return await call

    return await asyncio.gather(*(bounded(call) for call in calls), return_exceptions=True)
