"""Isolated LangGraph subgraph for scoped pre-execution research."""
from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict


class ResearcherState(TypedDict, total=False):
    actions: list[dict[str, Any]]
    actor: Any
    tool_registry: dict[str, Any]
    session: Any
    findings: dict[str, Any]


def build_researcher_graph(research) :
    graph = StateGraph(ResearcherState)

    async def collect(state: ResearcherState) -> dict[str, Any]:
        findings = await research(
            state.get("actions", []),
            state["actor"],
            state["tool_registry"],
            state["session"],
        )
        return {"findings": findings}

    graph.add_node("collect", collect)
    graph.add_edge(START, "collect")
    graph.add_edge("collect", END)
    return graph.compile()
