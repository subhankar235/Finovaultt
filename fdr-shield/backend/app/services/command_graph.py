"""LangGraph-backed DAG ready-queue scheduler for Command Center execution.

LangGraph orchestrates the execution loop (select ready tasks -> execute batch
-> continue/finalize) while PostgreSQL/CommandExecution remains the durable
source of truth and Celery/outbox remains the delivery/recovery mechanism.
"""
from __future__ import annotations

import asyncio
import logging
from typing import TypedDict
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from langgraph.graph import END, StateGraph
from app.core.config import get_settings

logger = logging.getLogger(__name__)
_pg_setup_lock = asyncio.Lock()
_pg_setup_done: set[str] = set()


def _psycopg_conn_string(database_url: str) -> str:
    """Normalize an SQLAlchemy asyncpg/Postgres URL for psycopg3."""
    url = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    url = url.replace("postgres+asyncpg://", "postgresql://", 1)
    parts = urlsplit(url)
    if not parts.query:
        return url
    raw_params = parse_qsl(parts.query, keep_blank_values=True)
    keys = {k.lower() for k, _ in raw_params}
    normalized_params: list[tuple[str, str]] = []
    for key, value in raw_params:
        lower = key.lower()
        if lower == "ssl":
            if "sslmode" not in keys:
                mapped = {"true": "require", "false": "disable"}.get(value.lower(), value)
                normalized_params.append(("sslmode", mapped))
            continue
        normalized_params.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(normalized_params), parts.fragment))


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
    from contextlib import AsyncExitStack
    from langgraph.checkpoint.memory import MemorySaver
    if test_memory_checkpointer:
        # Unit tests use isolated SQLite databases; production selects
        # PostgreSQL below unless checkpointer initialization fails.
        return await graph.compile(checkpointer=MemorySaver()).ainvoke(
            {"command_id": command_id, "done": False}, config=config,
        )

    database_url = _psycopg_conn_string(get_settings().database_url)
    async with AsyncExitStack() as stack:
        checkpointer = None
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
            checkpointer = await stack.enter_async_context(
                AsyncPostgresSaver.from_conn_string(database_url)
            )
            if database_url not in _pg_setup_done:
                async with _pg_setup_lock:
                    if database_url not in _pg_setup_done:
                        await checkpointer.setup()
                        _pg_setup_done.add(database_url)
        except Exception as exc:
            # CommandExecution in PostgreSQL is the authoritative durable state;
            # a LangGraph checkpointer connectivity/DDL glitch must not abort execution.
            logger.warning(
                "PostgreSQL LangGraph checkpointer unavailable for command=%s (%s); continuing with in-memory checkpointer.",
                command_id, type(exc).__name__,
            )
            checkpointer = MemorySaver()

        app = graph.compile(checkpointer=checkpointer)
        return await app.ainvoke({"command_id": command_id, "done": False}, config=config)
