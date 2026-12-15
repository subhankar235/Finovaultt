"""Command Center multi-agent execution graph.

This graph coordinates role-specific planning, research, execution, review, and
aggregation nodes. Celery/outbox still owns durable delivery; PostgreSQL command
and task state remains authoritative across retries and worker restarts.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from typing import Any, Awaitable, Callable

from langgraph.graph import END, StateGraph
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command, Send, interrupt

from app.agents.planner.graph import build_planner_graph
from app.agents.executor.nodes import execute_ready_tasks
from app.agents.reviewer.nodes import review_tasks
from app.agents.reviewer.graph import build_reviewer_graph
from app.agents.shared.checkpointer import postgres_connection_string
from app.agents.shared.state import AgentState
from app.core.config import get_settings

logger = logging.getLogger(__name__)
_setup_lock = asyncio.Lock()
_setup_done: set[str] = set()


CommandAgentState = AgentState


AgentCallback = Callable[[int], Awaitable[dict[str, Any] | None]]


def build_command_agent_graph(
    *,
    tool_registry: dict[str, Any],
    research: AgentCallback,
    execute_ready: AgentCallback,
    get_tasks: Callable[[int], Awaitable[list[dict[str, Any]]]],
    aggregate: AgentCallback,
    retry_failed: AgentCallback | None = None,
    execute_task: Callable[[int, str], Awaitable[dict[str, Any] | None]] | None = None,
):
    """Build a reusable agent graph around the existing protected tool adapters."""
    graph = StateGraph(CommandAgentState)

    async def orchestrator_node(state: CommandAgentState) -> dict[str, Any]:
        return {"stage": "planning", "execution_id": str(state["command_id"]),
                "thread_id": f"command-{state['command_id']}"}

    async def planner_node(state: CommandAgentState) -> dict[str, Any]:
        planner = build_planner_graph(tool_registry)
        planned = await planner.ainvoke({"plan": state["plan"]})
        tasks = planned["tasks"]
        return {"tasks": tasks, "stage": "planned"}

    async def approval_gate_node(state: CommandAgentState) -> dict[str, Any]:
        if not state.get("approval_required") or state.get("approval_granted"):
            return {"stage": "approval_satisfied"}
        expected_plan_hash = (
            (state.get("approval_context") or {}).get("plan_hash")
            or (state.get("plan") or {}).get("plan_hash")
        )
        decision = interrupt({
            "kind": "command_confirmation",
            "command_id": state["command_id"],
            "plan_hash": expected_plan_hash,
            "message": "Sensitive command execution is paused pending API confirmation.",
        })
        if (
            not isinstance(decision, dict)
            or decision.get("approved") is not True
            or decision.get("plan_hash") != expected_plan_hash
        ):
            raise ValueError("The command approval checkpoint was not approved.")
        return {"approval_granted": True, "stage": "approval_granted"}

    async def researcher_node(state: CommandAgentState) -> dict[str, Any]:
        findings = await research(state["command_id"])
        return {"research": findings or {}, "stage": "researched"}

    async def executor_node(state: CommandAgentState) -> dict[str, Any]:
        # The callback is also retained for callers that have no native Send
        # worker installed. Production dispatch uses executor_worker below.
        await execute_ready_tasks({
            "command_id": state["command_id"],
            "execute_batch": execute_ready,
        })
        return {
            "tasks": await get_tasks(state["command_id"]),
            "stage": "executed",
            "blocked_sweep_done": True,
        }

    async def executor_worker(state: dict[str, Any]) -> dict[str, Any]:
        task = state["task"]
        task_id = task["task_id"]
        if execute_task is not None:
            # Callbacks are runtime dependencies, not graph state. Keeping a
            # function in checkpoint state breaks PostgreSQL/MemorySaver serialization.
            await execute_task(state["command_id"], task_id)
        else:
            await execute_ready(state["command_id"])
        return {}

    async def _merge_planned_task_metadata(
        command_id: int, planned_tasks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        persisted = await get_tasks(command_id)
        planned_by_id = {task.get("task_id"): task for task in planned_tasks}
        return [
            {**planned_by_id.get(task.get("task_id"), {}), **task}
            for task in persisted
        ]

    async def dispatch_node(state: CommandAgentState) -> dict[str, Any]:
        tasks = await _merge_planned_task_metadata(
            state["command_id"], state.get("tasks") or [],
        )
        return {"tasks": tasks, "stage": "dispatching"}

    async def fan_in_node(state: CommandAgentState) -> dict[str, Any]:
        tasks = await _merge_planned_task_metadata(
            state["command_id"], state.get("tasks") or [],
        )
        return {"tasks": tasks, "stage": "fan_in"}

    def route_ready_tasks(state: CommandAgentState) -> list[Send] | str:
        tasks = state.get("tasks") or []
        task_states = {task.get("task_id"): task.get("status") for task in tasks}
        ready_reads: list[dict[str, Any]] = []
        ready_mutation: list[dict[str, Any]] = []
        for task in tasks:
            if task.get("status") != "pending":
                continue
            dependencies = task.get("dependencies") or []
            if not all(task_states.get(dep) == "succeeded" for dep in dependencies):
                continue
            if tool_registry.get(task.get("tool")) is not None:
                tool = tool_registry[task["tool"]]
                if getattr(tool, "tool_type", "mutating") == "read":
                    ready_reads.append(task)
                else:
                    ready_mutation.append(task)
        sends = [
            Send("executor_worker", {
                "command_id": state["command_id"],
                "task": task,
            })
            for task in ready_reads
        ]
        if ready_mutation:
            sends.append(Send("executor_worker", {
                "command_id": state["command_id"],
                "task": ready_mutation[0],
            }))
        # Give the protected executor one pass to mark pending tasks with failed
        # dependencies as blocked. route_after_review will then aggregate rather
        # than loop because no runnable task remains.
        if sends:
            return sends
        has_blocked_pending = any(
            task.get("status") == "pending"
            and not all(
                task_states.get(dep) == "succeeded"
                for dep in (task.get("dependencies") or [])
            )
            for task in tasks
        )
        if not state.get("blocked_sweep_done"):
            return "executor"
        return "reviewer"

    async def reviewer_node(state: CommandAgentState) -> dict[str, Any]:
        tasks = await get_tasks(state["command_id"])
        reviewer = build_reviewer_graph()
        reviewed = await reviewer.ainvoke({"tasks": tasks})
        decision = reviewed["decision"]
        retry_info: dict[str, Any] = {}
        current_retry_round = int(state.get("retry_round", 0))
        if retry_failed is not None and current_retry_round < 1:
            retry_info = await retry_failed(state["command_id"]) or {}
            if retry_info.get("retried_task_ids"):
                await execute_ready(state["command_id"])
                tasks = await get_tasks(state["command_id"])
                reviewer = build_reviewer_graph()
                reviewed = await reviewer.ainvoke({"tasks": tasks})
                decision = reviewed["decision"]
        return {"review": decision, "tasks": tasks,
                "stage": "reviewed",
                "retry_round": current_retry_round + bool(retry_info.get("retried_task_ids"))}

    async def aggregator_node(state: CommandAgentState) -> dict[str, Any]:
        result = await aggregate(state["command_id"])
        return {"final_result": result or {}, "stage": "aggregated"}

    def route_after_review(state: CommandAgentState) -> str:
        tasks = state.get("tasks") or []
        task_states = {task.get("task_id"): task.get("status") for task in tasks}
        has_pending = any(task.get("status") in {"pending", "planning", "running"} for task in tasks)
        has_ready = any(
            task.get("status") == "pending"
            and all(task_states.get(dep) == "succeeded" for dep in task.get("dependencies", []))
            for task in tasks
        )
        # Continue only for runnable work; unresolved dependencies are not
        # repeatedly dispatched and will be represented by the reviewer result.
        return "dispatch" if has_pending and has_ready else "aggregate"

    graph.add_node("orchestrator", orchestrator_node)
    graph.add_node("planner", planner_node)
    graph.add_node("approval_gate", approval_gate_node)
    graph.add_node("researcher", researcher_node)
    graph.add_node("executor", executor_node)
    graph.add_node("dispatch", dispatch_node)
    graph.add_node("fan_in", fan_in_node)
    graph.add_node("executor_worker", executor_worker)
    graph.add_node("reviewer", reviewer_node)
    graph.add_node("aggregate", aggregator_node)
    graph.set_entry_point("orchestrator")
    graph.add_edge("orchestrator", "planner")
    graph.add_edge("planner", "approval_gate")
    graph.add_edge("approval_gate", "researcher")
    graph.add_edge("researcher", "dispatch")
    graph.add_conditional_edges("dispatch", route_ready_tasks, {
        "reviewer": "reviewer",
        "executor": "executor",
    })
    graph.add_edge("executor_worker", "fan_in")
    graph.add_edge("fan_in", "reviewer")
    graph.add_edge("executor", "reviewer")
    graph.add_conditional_edges("reviewer", route_after_review, {
        "dispatch": "dispatch",
        "executor": "executor",
        "aggregate": "aggregate",
    })
    graph.add_edge("aggregate", END)
    return graph


async def invoke_or_resume(compiled_graph: Any, input_state: dict[str, Any],
                           config: dict[str, Any],
                           resume_value: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resume a persisted unfinished graph thread, otherwise start a new run."""
    snapshot = await compiled_graph.aget_state(config)
    if snapshot is not None and snapshot.next:
        logger.info(
            "Resuming LangGraph command thread=%s next=%s",
            config.get("configurable", {}).get("thread_id"),
            snapshot.next,
        )
        pending_interrupt = any(
            bool(getattr(task, "interrupts", ())) for task in (snapshot.tasks or ())
        )
        if pending_interrupt and resume_value is not None:
            result = await compiled_graph.ainvoke(
                Command(resume=resume_value), config=config,
            )
        elif pending_interrupt:
            result = snapshot.values
        else:
            result = await compiled_graph.ainvoke(None, config=config)
    else:
        result = await compiled_graph.ainvoke(input_state, config=config)
    snapshot = await compiled_graph.aget_state(config)
    checkpoint_id = (
        snapshot.config.get("configurable", {}).get("checkpoint_id")
        if snapshot is not None and snapshot.config else None
    )
    if isinstance(result, dict):
        result["_agent_checkpoint_id"] = checkpoint_id
    return result


async def run_command_agents(
    command_id: int,
    *,
    plan: dict[str, Any],
    tool_registry: dict[str, Any],
    research: AgentCallback,
    execute_ready: AgentCallback,
    get_tasks: Callable[[int], Awaitable[list[dict[str, Any]]]],
    aggregate: AgentCallback,
    retry_failed: AgentCallback | None = None,
    execute_task: Callable[[int, str], Awaitable[dict[str, Any] | None]] | None = None,
    approval_required: bool = False,
    approval_granted: bool = True,
    approval_plan_hash: str | None = None,
    test_memory_checkpointer: bool = False,
) -> dict[str, Any]:
    """Run the multi-agent graph with a durable PostgreSQL checkpointer."""
    graph = build_command_agent_graph(
        tool_registry=tool_registry,
        research=research,
        execute_ready=execute_ready,
        get_tasks=get_tasks,
        aggregate=aggregate,
        retry_failed=retry_failed,
        execute_task=execute_task,
    )
    config = {"configurable": {"thread_id": f"command-{command_id}"}}
    if test_memory_checkpointer:
        compiled = graph.compile(checkpointer=MemorySaver())
        return await invoke_or_resume(
            compiled,
            {
                "command_id": command_id, "plan": plan,
                "approval_required": approval_required,
                "approval_granted": approval_granted,
                "approval_context": {"plan_hash": approval_plan_hash or plan.get("plan_hash")},
            },
            config,
            resume_value={
                "approved": True,
                "plan_hash": approval_plan_hash or plan.get("plan_hash"),
            } if approval_granted else None,
        )

    database_url = postgres_connection_string(get_settings().database_url)
    async with AsyncExitStack() as stack:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        checkpointer = await stack.enter_async_context(
            AsyncPostgresSaver.from_conn_string(database_url)
        )
        if database_url not in _setup_done:
            async with _setup_lock:
                if database_url not in _setup_done:
                    await checkpointer.setup()
                    _setup_done.add(database_url)
        compiled = graph.compile(checkpointer=checkpointer)
        return await invoke_or_resume(
            compiled,
            {
                "command_id": command_id, "plan": plan,
                "approval_required": approval_required,
                "approval_granted": approval_granted,
                "approval_context": {"plan_hash": approval_plan_hash or plan.get("plan_hash")},
            },
            config,
            resume_value={
                "approved": True,
                "plan_hash": approval_plan_hash or plan.get("plan_hash"),
            } if approval_granted else None,
        )


async def checkpoint_command_for_approval(
    command_id: int,
    *,
    plan: dict[str, Any],
    tool_registry: dict[str, Any],
) -> dict[str, Any]:
    """Checkpoint plan-required approval before execution is eligible to start."""
    async def must_not_execute(_command_id: int):
        raise RuntimeError("Approval checkpoint advanced into execution before confirmation.")

    return await run_command_agents(
        command_id,
        plan=plan,
        tool_registry=tool_registry,
        research=must_not_execute,
        execute_ready=must_not_execute,
        get_tasks=must_not_execute,
        aggregate=must_not_execute,
        approval_required=True,
        approval_granted=False,
    )
