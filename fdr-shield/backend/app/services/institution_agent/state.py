"""Typed LangGraph state for the Institutional AI Assistant.

The state flows through the multi-agent graph and contains all information
needed for orchestration, tool execution, and response generation.
"""

from __future__ import annotations

from typing import TypedDict, Optional, List, Dict, Any


class InstitutionAssistantState(TypedDict, total=False):
    """State for the Institutional AI Assistant LangGraph."""

    # Identity and context
    user_id: str
    institution_id: str
    conversation_id: str
    trace_id: str

    # Input
    user_message: str
    fdr_ref: Optional[str]
    conversation_history: List[Dict[str, Any]]

    # Intent and planning
    intent: Dict[str, Any]
    resolved_references: Dict[str, Any]
    missing_information: List[str]
    execution_plan: Dict[str, Any]
    execution_status_detail: Optional[str]

    # Tool discovery
    discovered_tools: List[Dict[str, Any]]
    selected_tools: List[Dict[str, Any]]

    # Retrieval (RAG + SQL)
    retrieved_documents: List[Dict[str, Any]]
    retrieved_records: List[Dict[str, Any]]
    evidence: List[Dict[str, Any]]
    rag_context: Dict[str, Any]

    # Confirmation
    pending_confirmation: Optional[Dict[str, Any]]
    human_approval: Optional[Dict[str, Any]]

    # Execution
    tool_execution_results: List[Dict[str, Any]]
    execution_status: str
    step_outputs: Dict[str, Any]

    # Output
    final_answer: str
    citations: List[Dict[str, Any]]

    # Errors and tracing
    errors: List[str]
    agent_trace: List[Dict[str, Any]]

    # Control flow
    current_agent: str
    step_count: int
    max_steps: int
    done: bool
