"""Isolated LangGraph subgraph for persisted task evidence review."""
from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from app.agents.reviewer.nodes import review_tasks


class ReviewerState(TypedDict, total=False):
    tasks: list[dict[str, Any]]
    decision: dict[str, Any]


def build_reviewer_graph():
    graph = StateGraph(ReviewerState)

    async def review(state: ReviewerState) -> dict[str, Any]:
        return {"decision": review_tasks(state.get("tasks", []))}

    graph.add_node("review", review)
    graph.add_edge(START, "review")
    graph.add_edge("review", END)
    return graph.compile()
