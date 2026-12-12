"""Researcher node; delegates all data access to authorized registered tools."""
from app.agents.researcher.tools import research_plan


async def research_node(state: dict) -> dict:
    findings = await research_plan(
        state.get("actions", []), state["actor"], state["tool_registry"], state["session"]
    )
    return {"research": findings, "stage": "research_complete"}
