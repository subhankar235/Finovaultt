"""Pydantic schemas for the Operation Agent API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, ConfigDict, Field


class OperationCreateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    incident_id: Optional[str] = Field(default=None, description='Related incident identifier')
    incident_severity: Optional[str] = Field(default=None, description='Incident severity level')
    incident_description: str = Field(..., min_length=1, max_length=5000, description='Description of the incident or issue')
    requested_action: Optional[str] = Field(default=None, description='Requested recovery action')


class OperationCreateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    operation_id: str
    status: str
    trace_id: str
    message: str


class OperationStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    operation_id: str
    status: str
    risk_level: str
    root_cause: Optional[str] = None
    diagnosis_summary: Optional[str] = None
    incident_id: Optional[str] = None
    initiator_type: str
    approval_required: bool
    approval_decision: Optional[str] = None
    execution_count: int
    retry_count: int
    created_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    trace_id: str
    error_details: Optional[dict[str, Any]] = None


class OperationDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    operation_id: str
    status: str
    risk_level: str
    root_cause: Optional[str] = None
    diagnosis_summary: Optional[str] = None
    incident_id: Optional[str] = None
    incident_severity: Optional[str] = None
    initiator_id: int
    initiator_type: str
    approval_required: bool
    approval_decision: Optional[str] = None
    execution_count: int
    retry_count: int
    created_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    trace_id: str
    error_details: Optional[dict[str, Any]] = None
    steps: list[dict[str, Any]] = []
    approval: Optional[dict[str, Any]] = None
    audit_trail: list[dict[str, Any]] = []


class OperationListResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    operation_id: str
    status: str
    risk_level: str
    root_cause: Optional[str] = None
    incident_id: Optional[str] = None
    initiator_type: str
    approval_decision: Optional[str] = None
    created_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    operation_id: str
    plan_hash: str
    tool_name: str
    tool_args: dict[str, Any] = Field(default_factory=dict)
    rationale: str = Field(..., min_length=1, max_length=1000)


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    decision: str = Field(..., pattern='^(approve|reject)$')
    rationale: Optional[str] = Field(default=None, max_length=1000)


class ApprovalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    approved: bool
    decision: str
    operation_id: str
    status: str
    decided_at: Optional[datetime] = None


class OperationStepResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    step_order: int
    step_name: str
    agent_name: str
    status: str
    tool_name: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    duration_ms: Optional[int] = None


class OperationAuditEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    action: str
    from_status: Optional[str] = None
    to_status: str
    actor_type: Optional[str] = None
    created_at: Optional[datetime] = None
    details: Optional[dict[str, Any]] = None


class OperationToolCatalogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tools: list[dict[str, Any]]
    total_count: int
