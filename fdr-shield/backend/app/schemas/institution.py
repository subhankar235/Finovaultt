from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from email_validator import validate_email, EmailNotValidError

class InstitutionCreate(BaseModel):
    aicte_id: str
    name: str
    state: str
    head_name: str
    contact_email: str
    contact_phone: str

    @field_validator('contact_email')
    @classmethod
    def normalize_contact_email(cls, value):
        try:
            return validate_email(value, check_deliverability=False, test_environment=True).normalized.lower()
        except EmailNotValidError as exc:
            raise ValueError('Enter a valid email address.') from exc

class InstitutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    aicte_id: str
    name: str
    state: str
    head_name: str
    contact_email: str
    contact_phone: str
    telegram_chat_id: str | None = None
    fdr_count: int = 0
    total_value: float = 0

class AssistantMessageRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    message: str
    fdr_ref: str | None = None
    conversation_id: str | None = None
    confirmation_token: str | None = None
    idempotency_key: str | None = None
    approved: bool | None = None

    @model_validator(mode='before')
    @classmethod
    def _accept_legacy_aliases(cls, data):
        if isinstance(data, dict):
            if not data.get('confirmation_token') and data.get('_confirmation_id'):
                data = {**data, 'confirmation_token': data.get('_confirmation_id')}
            if not data.get('idempotency_key') and data.get('_idempotency_key'):
                data = {**data, 'idempotency_key': data.get('_idempotency_key')}
        return data

class AssistantMessageResponse(BaseModel):
    reply: str
    source_tag: str | None = None
    tool_used: str | None = None
    tool_results: list | None = None
    next_action: str | None = None
    fdr_ref: str | None = None
    execution_status: str | None = None
    execution_status_detail: str | None = None
    citations: list | None = None
    trace_id: str | None = None
    conversation_id: str | None = None
    requires_confirmation: bool = False
    run_id: str | None = None
    run_status: str | None = None
    plan_summary: list = []


class AgentRunResponse(BaseModel):
    run_id: str
    conversation_id: str | None = None
    trace_id: str | None = None
    status: str
    autonomy_mode: str | None = None
    user_message: str | None = None
    fdr_ref: str | None = None
    plan: list = []
    plan_summary: list = []
    shadow_plan: list = []
    step_count: int = 0
    tool_call_count: int = 0
    replan_count: int = 0
    rag_call_count: int = 0
    llm_call_count: int = 0
    pending_confirmation: dict | None = None
    execution_status_detail: str | None = None
    error: str | None = None
    final_answer: str | None = None
    verification: dict | None = None
    created_at: str | None = None
    updated_at: str | None = None
    completed_at: str | None = None
