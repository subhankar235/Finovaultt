"""Small planner subgraph for converting a server-validated plan to task records."""
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from app.agents.planner.nodes import build_tasks


class PlannerState(TypedDict, total=False):
    plan: dict
    tool_registry: dict
    tasks: list[dict]


def build_planner_graph(tool_registry: dict):
    graph = StateGraph(PlannerState)
    graph.add_node("structure_plan", lambda state: {
        "tasks": build_tasks(state["plan"], tool_registry)
    })
    graph.add_edge(START, "structure_plan")
    graph.add_edge("structure_plan", END)
    return graph.compile()
