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
    run_id: Optional[str]
    run_started_at: float

    # Input
    user_message: str
    confirmation_message: Optional[str]
    fdr_ref: Optional[str]
    conversation_history: List[Dict[str, Any]]
    conversation_summary: Optional[str]
    user_preferences: str
    institution_context: Dict[str, Any]
    capability_catalog: Dict[str, Any]
    context_loaded: bool

    # Intent and planning
    intent: Dict[str, Any]
    request_scope: Dict[str, Any]
    resolved_references: Dict[str, Any]
    missing_information: List[str]
    execution_plan: Dict[str, Any]
    execution_status_detail: Optional[str]
    autonomy_enabled: bool
    shadow_mode: bool
    autonomy_shadow_plan: List[Dict[str, Any]]
    agent_plan: List[Dict[str, Any]]
    current_step_index: int
    budgets: Dict[str, int]
    budget_usage: Dict[str, int]

    # Verification / bounded replanning
    verification: Dict[str, Any]
    replan_decision: Optional[str]
    replan_reason: str
    replan_applied: bool
    clarification_question: Optional[str]
    seen_step_signatures: List[str]
    loop_detected: bool
    loop_reason: Optional[str]
    retrieved_queries: List[Dict[str, Any]]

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
    pending_action_id: Optional[int]
    confirmation_step_id: Optional[str]
    resume_from_confirmation: bool

    # Execution
    tool_execution_results: List[Dict[str, Any]]
    execution_status: str
    step_outputs: Dict[str, Any]
    step_results: List[Dict[str, Any]]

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
