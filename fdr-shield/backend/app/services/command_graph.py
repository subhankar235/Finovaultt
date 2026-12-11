"""LangGraph-backed DAG ready-queue scheduler for Command Center execution.

LangGraph orchestrates the execution loop (select ready tasks -> execute batch
-> continue/finalize) while PostgreSQL/CommandExecution remains the durable
source of truth and Celery/outbox remains the delivery/recovery mechanism.
"""
from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, StateGraph
from app.core.config import get_settings


class CommandGraphState(TypedDict, total=False):
    command_id: int
    # scheduler signals
    has_ready_reads: bool
    has_ready_mutation: bool
    has_pending: bool
    done: bool
    # outcome
    terminal_status: str


def build_command_execution_graph(*, select_ready, execute_read_batch, execute_mutation, finalize):
    """Build a LangGraph StateGraph for DAG-ready command execution.

    The graph encodes the requested scheduling policy:
    - dependency-ready read-only tasks run in parallel batches
    - state-changing tasks run sequentially (one per dispatch)
    - loop until no ready work remains, then finalize
    """
    graph = StateGraph(CommandGraphState)

    async def select_ready_node(state: CommandGraphState) -> CommandGraphState:
        result = await select_ready(state["command_id"])
        return {**state, **result}

    async def execute_reads_node(state: CommandGraphState) -> CommandGraphState:
        await execute_read_batch(state["command_id"])
        return state

    async def execute_mutation_node(state: CommandGraphState) -> CommandGraphState:
        await execute_mutation(state["command_id"])
        return state

    async def finalize_node(state: CommandGraphState) -> CommandGraphState:
        status = await finalize(state["command_id"])
        return {**state, "done": True, "terminal_status": status}

    def route_after_select(state: CommandGraphState) -> str:
        if state.get("has_ready_reads"):
            return "execute_reads"
        if state.get("has_ready_mutation"):
            return "execute_mutation"
        return "finalize"

    def route_after_execute(state: CommandGraphState) -> str:
        # After any batch, re-select ready tasks (deps may have been satisfied).
        return "select_ready"

    graph.add_node("select_ready", select_ready_node)
    graph.add_node("execute_reads", execute_reads_node)
    graph.add_node("execute_mutation", execute_mutation_node)
    graph.add_node("finalize", finalize_node)

    graph.set_entry_point("select_ready")
    graph.add_conditional_edges("select_ready", route_after_select, {
        "execute_reads": "execute_reads",
        "execute_mutation": "execute_mutation",
        "finalize": "finalize",
    })
    graph.add_conditional_edges("execute_reads", route_after_execute, {
        "select_ready": "select_ready",
    })
    graph.add_conditional_edges("execute_mutation", route_after_execute, {
        "select_ready": "select_ready",
    })
    graph.add_edge("finalize", END)

    return graph


async def run_command_graph(
    command_id: int, *, select_ready, execute_read_batch, execute_mutation,
    finalize, test_memory_checkpointer: bool = False,
):
    """Run with LangGraph's PostgreSQL checkpointer.

    The checkpoint stores graph orchestration state, while CommandExecution JSON
    remains authoritative for task results/status and the existing Celery/outbox
    remains responsible for delivery and worker recovery.
    """
    graph = build_command_execution_graph(
        select_ready=select_ready,
        execute_read_batch=execute_read_batch,
        execute_mutation=execute_mutation,
        finalize=finalize,
    )
    config = {"configurable": {"thread_id": f"command-{command_id}"}}
    if test_memory_checkpointer:
        # Unit tests use isolated SQLite databases; production always selects
        # PostgreSQL below. This is not a production persistence fallback.
        from langgraph.checkpoint.memory import MemorySaver
        return await graph.compile(checkpointer=MemorySaver()).ainvoke(
            {"command_id": command_id, "done": False}, config=config,
        )

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    database_url = get_settings().database_url
    database_url = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    database_url = database_url.replace("postgres+asyncpg://", "postgresql://", 1)
    async with AsyncPostgresSaver.from_conn_string(database_url) as checkpointer:
        await checkpointer.setup()
        app = graph.compile(checkpointer=checkpointer)
        return await app.ainvoke({"command_id": command_id, "done": False}, config=config)
