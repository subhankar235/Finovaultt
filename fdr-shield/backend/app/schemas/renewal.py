"""Renewal request schemas."""

from datetime import date
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field


class RenewalCreate(BaseModel):
    original_fdr_id: int = Field(gt=0)
    new_fdr_number: str = Field(min_length=3, max_length=50)
    bank_name: str = Field(min_length=1, max_length=100)
    branch: str = ''
    amount: Decimal = Field(gt=0)
    issue_date: date
    maturity_date: date
    holder: str = ''
    reason: str | None = Field(default=None, max_length=1000)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=255)


class RenewalDecision(BaseModel):
    decision: str  # 'approved' | 'rejected'
    remarks: str = Field(min_length=4, max_length=2000)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=255)


class RenewalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    original_fdr_id: int
    replacement_fdr_id: int | None
    requested_by: int
    status: str
    new_fdr_number: str
    bank_name: str
    branch: str | None
    amount: float
    issue_date: date
    maturity_date: date
    holder: str | None
    reason: str | None
    reviewed_by: int | None
    reviewed_at: str | None
    remarks: str | None
    created_at: str
    updated_at: str
