"""Isolated LangGraph subgraph for dependency-safe task execution."""
from __future__ import annotations

from typing import Any, Callable

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict


class ExecutorState(TypedDict, total=False):
    command_id: int
    task: dict[str, Any]
    execute_task: Callable[[int, str], Any]
    result: dict[str, Any] | None


def build_executor_graph():
    graph = StateGraph(ExecutorState)

    async def execute(state: ExecutorState) -> dict[str, Any]:
        task = state["task"]
        result = await state["execute_task"](state["command_id"], task["task_id"])
        return {"result": result}

    graph.add_node("execute", execute)
    graph.add_edge(START, "execute")
    graph.add_edge("execute", END)
    return graph.compile()
