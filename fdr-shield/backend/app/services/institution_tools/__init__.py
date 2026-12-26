"""Institutional AI Assistant tool package.

Categories:
  A — FDR and Case Information (read-only)
  B — Institutional Action Tools (state-changing)
  C — Conversation and Memory Tools
  D — Notification Tools
  E — Validation and Security Tools
  F — Execution and System Management Tools
"""

from app.services.institution_tools.registry import (
    ToolMetadata,
    TOOL_REGISTRY,
    get_tool_metadata,
    list_enabled_tools,
    list_tools_by_category,
    get_tool_catalog,
)
from app.services.institution_tools.dispatcher import (
    register_tool_handler,
    get_tool_handler,
    dispatch,
    DispatchResult,
    is_confirmation_required,
    list_available_tools,
    create_pending_action,
)

# Import all tool modules to register their handlers
from app.services.institution_tools import fdr_tools  # noqa: F401
from app.services.institution_tools import action_tools  # noqa: F401
from app.services.institution_tools import conversation_tools  # noqa: F401
from app.services.institution_tools import notification_tools  # noqa: F401
from app.services.institution_tools import validation_tools  # noqa: F401
from app.services.institution_tools import system_tools  # noqa: F401

__all__ = [
    'ToolMetadata',
    'TOOL_REGISTRY',
    'get_tool_metadata',
    'list_enabled_tools',
    'list_tools_by_category',
    'get_tool_catalog',
    'register_tool_handler',
    'get_tool_handler',
    'dispatch',
    'DispatchResult',
    'is_confirmation_required',
    'list_available_tools',
    'create_pending_action',
]
