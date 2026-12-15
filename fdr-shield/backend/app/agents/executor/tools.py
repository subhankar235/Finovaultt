"""The executor exposes the existing allowlisted adapter registry, not raw APIs."""
from app.services.command_tools import TOOLS, validate_tool_output


def authorized_tool(tool_name: str, actor):
    tool = TOOLS.get(tool_name)
    if tool is None:
        raise ValueError("The requested capability is not registered.")
    if actor.role not in tool.required_roles:
        raise PermissionError("The actor is not authorized for this capability.")
    if actor.role == "admin" and tool.tool_type != "read":
        raise PermissionError("Super Admin Command Center access is read-only.")
    return tool


__all__ = ["TOOLS", "authorized_tool", "validate_tool_output"]
