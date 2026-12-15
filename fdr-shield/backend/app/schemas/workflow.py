"""Workflow inspection and execution contracts."""
from datetime import date
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field
from typing import Any, Literal


class ExtractedField(BaseModel):
    value: str | Decimal | date | None = None
    confidence: float = Field(ge=0, le=1)
    source_span: str | dict[str, Any] | None = None
    trust: Literal['extracted'] = 'extracted'


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fdr_id: int
    document_id: int
    document_version: int
    raw_ref: str
    extractor_version: str
    fields: dict[str, ExtractedField]
    overall_confidence: float = Field(ge=0, le=1)


class ValidationDiscrepancy(BaseModel):
    field: str
    declared_value: str | None = None
    extracted_value: str | None = None
    source: str = 'validation_rule'
    severity: Literal['low','medium','high']
    rule_id: str
    rule_version: str = 'validation-v1'
    message: str


class ValidationResult(BaseModel):
    model_config = ConfigDict(extra='forbid')
    passed: bool
    rule_version: str
    discrepancies: list[ValidationDiscrepancy] = Field(default_factory=list)
    required_fields_missing: list[str] = Field(default_factory=list)


class ReplayRequest(BaseModel):
    checkpoint_id: int
    reason: str = Field(min_length=4, max_length=1000)
    acknowledge_side_effects: bool = False
    idempotency_key: str = Field(min_length=8, max_length=255)


class WorkflowActionRequest(BaseModel):
    reason: str = Field(min_length=4,max_length=1000)
    idempotency_key: str = Field(min_length=8,max_length=255)


class RetryNodeRequest(WorkflowActionRequest):
    acknowledge_side_effects: bool = False


class ApprovalRequest(BaseModel):
    fdr_id: int
    request_type: Literal['fdr_scrutiny','release_refund']
    decision: Literal['approve','reject','request_correction','escalate']
    rationale: str = Field(min_length=4,max_length=2000)
    idempotency_key: str = Field(min_length=8,max_length=255)
    refund_request_id: int | None = None


class ExceptionClaimRequest(BaseModel):
    reason: str = Field(min_length=4,max_length=1000)
    idempotency_key: str = Field(min_length=8,max_length=255)


class ExceptionDecisionRequest(BaseModel):
    decision: Literal['approve','reject','request_correction','escalate']
    rationale: str = Field(min_length=4,max_length=2000)
    idempotency_key: str = Field(min_length=8,max_length=255)


class CommandInterpretRequest(BaseModel):
    text: str = Field(min_length=1,max_length=2000)
    idempotency_key: str = Field(min_length=8,max_length=255)
    conversation_id: str | None = Field(default=None,min_length=8,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')


class CommandConfirmRequest(BaseModel):
    plan_hash: str = Field(min_length=32,max_length=64)


class CommandCancelRequest(BaseModel):
    reason: str = Field(min_length=4,max_length=1000)
