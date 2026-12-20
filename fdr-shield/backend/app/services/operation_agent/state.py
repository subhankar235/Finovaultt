"""Typed LangGraph state for the Operation Agent.

The state flows through the multi-agent graph and contains all information
needed for orchestration, tool execution, and response generation.
"""

from __future__ import annotations

from typing import TypedDict, Optional, List, Dict, Any


class OperationAgentState(TypedDict, total=False):
    """State for the Operation Agent LangGraph."""

    # Identity and context
    operation_id: str
    incident_id: Optional[str]
    initiator_id: str
    initiator_type: str
    trace_id: str

    # Input
    incident_description: str
    requested_action: Optional[str]
    conversation_history: List[Dict[str, Any]]

    # Investigation
    incident_context: Dict[str, Any]
    monitoring_evidence: Dict[str, Any]
    investigation_results: List[Dict[str, Any]]
    root_cause: Optional[str]
    diagnosis_summary: Optional[str]

    # Planning
    recovery_plan: Dict[str, Any]
    discovered_tools: List[Dict[str, Any]]
    selected_tools: List[Dict[str, Any]]

    # Approval
    pending_approval: Optional[Dict[str, Any]]
    human_approval: Optional[Dict[str, Any]]
    approval_required: bool
    approval_granted: bool

    # Execution
    tool_execution_results: List[Dict[str, Any]]
    execution_status: str

    # Verification
    verification_results: List[Dict[str, Any]]
    verification_evidence: List[Dict[str, Any]]

    # Output
    final_report: Optional[Dict[str, Any]]
    citations: List[Dict[str, Any]]

    # Errors and tracing
    errors: List[str]
    agent_trace: List[Dict[str, Any]]

    # Control flow
    current_agent: str
    step_count: int
    max_steps: int
    done: bool

    # Internal context passed to agents (not serialized in checkpoints)
    _actor_user: Any
    _session: Any
    _ip: str
    _user_agent: str
