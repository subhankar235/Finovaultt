"""Operation Agent tool package.

Categories:
  - investigation: Read-only diagnostic tools
  - recovery: State-changing recovery tools
  - verification: Independent verification tools
  - governance: Planning, approval, audit tools
"""

from app.services.operation_tools.dispatcher import (
    register_tool_handler,
    get_tool_handler,
    dispatch,
    DispatchResult,
    is_confirmation_required,
    list_available_tools,
)
from app.services.operation_tools.registry import (
    OperationToolMetadata,
    TOOL_REGISTRY,
    get_tool_metadata,
    list_enabled_tools,
    list_tools_by_category,
    list_tools_by_risk_level,
    get_tool_catalog,
)

# Import all tool modules to register their handlers
from app.services.operation_tools import investigation_tools  # noqa: F401
from app.services.operation_tools import recovery_tools  # noqa: F401
from app.services.operation_tools import verification_tools  # noqa: F401
from app.services.operation_tools import governance_tools  # noqa: F401

__all__ = [
    'OperationToolMetadata',
    'TOOL_REGISTRY',
    'get_tool_metadata',
    'list_enabled_tools',
    'list_tools_by_category',
    'list_tools_by_risk_level',
    'get_tool_catalog',
    'register_tool_handler',
    'get_tool_handler',
    'dispatch',
    'DispatchResult',
    'is_confirmation_required',
    'list_available_tools',
]
