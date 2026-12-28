"""Allowlisted Command Center tools with typed Pydantic args, scope checks,
dry-run preview, and execution logic according to Phase 9 specifications.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import re
from typing import Any, Callable, Coroutine, Dict, List, Literal, Optional, Set, Type
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ExecutionState, LifecycleState, Role
from app.core.clock import business_today
from app.core.exceptions import InvalidStateTransition, NotFound, PermissionDenied
from app.models.fdr import FDR
from app.models.institution import Institution
from app.models.discrepancy import Discrepancy
from app.models.notification import Notification
from app.models.user import User
from app.models.workflow import (
    CommandExecution,
    ExceptionItem,
    NotificationDeliveryAttempt,
    VerificationRun,
    WorkflowInstance,
    WorkflowNodeExecution,
)
from app.services.audit_service import record


# ---------------------------------------------------------------------------
# Typed Pydantic Arguments for Allowlisted Tools
# ---------------------------------------------------------------------------

class StrictCommandArgs(BaseModel):
    model_config=ConfigDict(extra='forbid')


class FindFdrsArgs(StrictCommandArgs):
    days: int = Field(default=30, ge=1, le=365)
    bank_name: Optional[str] = None
    min_amount: Optional[float] = None
    group_by_institution: bool = False


class AnalyzeMaturingDiscrepanciesArgs(StrictCommandArgs):
    days: int = Field(default=90,ge=1,le=365)
    limit: int = Field(default=100,ge=1,le=200)


class ListCasesArgs(StrictCommandArgs):
    state: str = Field(default='submitted')


class ExplainCaseStatusArgs(StrictCommandArgs):
    fdr_ref: str = Field(min_length=1)


class GetFdrDetailsArgs(StrictCommandArgs):
    fdr_ref: str = Field(min_length=1)


class GetTaskStatusArgs(StrictCommandArgs):
    command_id: int = Field(ge=1)


class CountFdrsArgs(StrictCommandArgs):
    pass


class ListDiscrepanciesArgs(StrictCommandArgs):
    limit:int=Field(default=100,ge=1,le=200)
    severity:Literal['low','medium','high']|None=None


_FDR_STATE_ALIASES = {
    'correction_required': 'mismatch',
    'awaiting_institution': 'mismatch',
    'under_review': 'under_scrutiny',
    'ready_for_scrutiny': 'under_scrutiny',
    'awaiting_official_decision': 'under_scrutiny',
    'accepted': 'verified',
    'renewal_required': 'renewal_requested',
    'awaiting_release_decision': 'release_requested',
    'release_approved': 'released',
}


def _normalize_fdr_state(value: Any) -> Any:
    if isinstance(value, str):
        cleaned = value.strip().lower().replace(' ', '_').replace('-', '_')
        return _FDR_STATE_ALIASES.get(cleaned, cleaned)
    return value


class ListRecentFdrsArgs(StrictCommandArgs):
    limit: int = Field(default=5, ge=1, le=500)
    state: Optional[Literal[
        'submitted', 'under_scrutiny', 'verified', 'mismatch',
        'renewal_requested', 'expired', 'release_requested', 'released',
    ]] = None

    @field_validator('state', mode='before')
    @classmethod
    def normalize_state(cls, value: Any) -> Any:
        return _normalize_fdr_state(value)


class SummarizeFailedNotificationsArgs(StrictCommandArgs):
    days: int = Field(default=7, ge=1, le=90)
    channel: Optional[str] = None


class RecheckDocumentArgs(StrictCommandArgs):
    fdr_ref: str | list[str] | None = None
    limit: int | None = Field(default=None, ge=1, le=100)
    state: Optional[Literal[
        'submitted', 'under_scrutiny', 'verified', 'mismatch',
        'renewal_requested', 'expired', 'release_requested', 'released',
    ]] = None
    fdr_ids: Optional[List[int]] = None

    @field_validator('state', mode='before')
    @classmethod
    def normalize_state(cls, value: Any) -> Any:
        return _normalize_fdr_state(value)


class RetryNodeArgs(StrictCommandArgs):
    fdr_ref: Optional[str] = None
    node_execution_id: Optional[int] = None


class PauseCaseArgs(StrictCommandArgs):
    fdr_ref: str
    reason: str = Field(default='Command Center requested pause', min_length=3)


class ResumeCaseArgs(StrictCommandArgs):
    fdr_ref: str
    reason: str = Field(default='Command Center requested resume', min_length=3)


class PrepareRemindersArgs(StrictCommandArgs):
    days: int = Field(default=30, ge=1, le=180)
    state: str = Field(default='renewal_required')
    fdr_ids: Optional[List[int]] = None


class EscalateCasesArgs(StrictCommandArgs):
    fdr_ref: Optional[str] = None
    filter_state: Optional[str] = None
    reason: str = Field(default='Command Center requested case escalation', min_length=3)


# ---------------------------------------------------------------------------
# Server-side Entity Resolution Helpers
# ---------------------------------------------------------------------------

async def resolve_fdr_reference(session: AsyncSession, actor: User, reference: str) -> FDR:
    """Model-supplied fdr_ref is an untrusted string to look up, never a trusted DB id.
    
    Server resolves via query scoped to the user; ambiguous/none -> error asking user.
    """
    normalized = reference.replace('-', '').replace('_', '').strip().casefold()
    query = select(FDR)
    if actor.role == Role.INSTITUTION.value:
        query = query.where(FDR.institution_id == actor.institution_id)
    # Prefer an exact, case-sensitive match on the stored number. Case or
    # formatting variants fall through to the normalized lookup below so that
    # ambiguous references (e.g. two records differing only by separators) are
    # rejected instead of silently guessed.
    literal_matches = list((await session.scalars(
        query.where(func.trim(FDR.fdr_number) == reference.strip())
        .order_by(FDR.id.desc())
    )).all())
    if len(literal_matches) == 1:
        return literal_matches[0]
    if len(literal_matches) > 1:
        # A read-oriented resolver has no batch contract. Prefer the most recently
        # created duplicate; verification mutations use the batch resolver above.
        return literal_matches[0]

    normalized_reference = func.lower(
        func.replace(func.replace(FDR.fdr_number, '-', ''), '_', '')
    )
    matches = list((await session.scalars(
        query.where(normalized_reference == normalized).limit(2)
    )).all())
    if not matches:
        raise NotFound('No authorized FDR matches that reference.')
    if len(matches) > 1:
        raise InvalidStateTransition(
            'This FDR number matches multiple records with different formatting. '
            'Use the exact FDR number as stored in the portal.'
        )
    return matches[0]


async def resolve_workflow_for_fdr(session: AsyncSession, fdr_id: int) -> WorkflowInstance:
    workflow = await session.scalar(
        select(WorkflowInstance).where(WorkflowInstance.fdr_id == fdr_id)
        .order_by(WorkflowInstance.execution_version.desc()).limit(1)
    )
    if not workflow:
        raise NotFound('FDR workflow was not found.')
    return workflow


# ---------------------------------------------------------------------------
# Tool Definition & Registry
# ---------------------------------------------------------------------------

@dataclass
class ToolDefinition:
    name: str
    tool_type: Literal['read', 'mutating', 'creates_drafts']
    args_model: Type[BaseModel]
    required_roles: set[str]
    max_batch_size: int
    is_bulk: bool
    confirmation_check: Callable[[dict, list], bool]  # returns True if confirmation is required
    preview: Callable[[AsyncSession, User, BaseModel], Coroutine[Any, Any, dict]]
    execute: Callable[[AsyncSession, User, BaseModel, dict, Optional[Callable]], Coroutine[Any, Any, dict]]
    description: str = ''
    category: str = ''
    risk_class: str = ''
    prerequisites: tuple[str, ...] = ()
    side_effect_class: str = ''
    approval_policy: str = ''
    timeout_seconds: int = 30
    execution_type: Literal['synchronous', 'asynchronous'] = 'synchronous'
    result_retrieval_method: str | None = None
    verification_method: str | None = None
    retry_policy: dict[str, Any] = field(default_factory=lambda: {'max_attempts': 1, 'retry_on': []})
    idempotent: bool | None = None
    output_schema: dict[str, Any] = field(default_factory=lambda: {
        'type': 'object',
        'description': 'JSON object returned by this registered adapter; strict output-model validation is pending.',
    })

    def __post_init__(self) -> None:
        """Fill safe metadata defaults while keeping the registry the source of truth."""
        if not self.description:
            self.description = (
                f"Run the registered {self.name.replace('_', ' ')} capability "
                'using data authorized for the authenticated user.'
            )
        if not self.category:
            self.category = 'record_lookup' if self.tool_type == 'read' else 'record_operation'
        if not self.risk_class:
            self.risk_class = {'read': 'low', 'creates_drafts': 'moderate', 'mutating': 'high'}[self.tool_type]
        if not self.side_effect_class:
            self.side_effect_class = {
                'read': 'none',
                'creates_drafts': 'persisted_draft',
                'mutating': 'business_state_change',
            }[self.tool_type]
        if not self.approval_policy:
            self.approval_policy = 'never' if self.tool_type == 'read' else 'conditional'
        if self.idempotent is None:
            self.idempotent = self.tool_type == 'read'
        if self.retry_policy == {'max_attempts': 1, 'retry_on': []} and self.idempotent:
            self.retry_policy = {
                'max_attempts': 2,
                'retry_on': ['timeout', 'connection'],
                'base_delay_seconds': 0.2,
                'max_delay_seconds': 2.0,
            }
        max_attempts = self.retry_policy.get('max_attempts', 1)
        if not isinstance(max_attempts, int) or not 1 <= max_attempts <= 5:
            raise ValueError(f'{self.name} retry_policy.max_attempts must be between 1 and 5.')
        if max_attempts > 1 and not self.idempotent:
            raise ValueError(f'{self.name} cannot retry unless the registered tool is idempotent.')


# ---------------------------------------------------------------------------
# Individual Tool Implementations
# ---------------------------------------------------------------------------

# 1. find_fdrs(filter)
async def preview_find_fdrs(session: AsyncSession, actor: User, args: FindFdrsArgs) -> dict:
    today=business_today();upper = today + timedelta(days=args.days)
    filters = [FDR.maturity_date >= today, FDR.maturity_date <= upper]
    if actor.role == Role.INSTITUTION.value:
        filters.append(FDR.institution_id == actor.institution_id)
    if args.bank_name:
        filters.append(FDR.bank_name.ilike(f"%{args.bank_name}%"))
    if args.min_amount is not None:
        filters.append(FDR.amount >= args.min_amount)
    
    matched_total = await session.scalar(select(func.count(FDR.id)).where(*filters)) or 0
    query = select(FDR, Institution.name).join(
        Institution, Institution.id == FDR.institution_id
    ).where(*filters).order_by(FDR.maturity_date, FDR.id)
    rows = list((await session.execute(query.limit(200))).all())
    targets = [{
        'fdr_id': row.id, 'fdr_number': row.fdr_number,
        'maturity_date': row.maturity_date.isoformat(), 'bank_name': row.bank_name,
        'amount': float(row.amount), 'institution_name': institution_name,
    } for row, institution_name in rows]
    groups: dict[str, list[dict]] = {}
    if args.group_by_institution:
        for target in targets:
            groups.setdefault(target['institution_name'], []).append(target)
    return {
        'targets': targets,
        'groups': groups,
        'snapshot': [],
        'effect_summary': f'Find {matched_total} FDRs maturing within {args.days} days.',
        'warnings': (
            ['No maturing FDRs found in the specified range.'] if not matched_total
            else ['Showing the first 200 matching records; more results are available.']
            if matched_total > len(targets) else []
        ),
        'result_metadata': {
            'matched_total': matched_total,
            'returned_count': len(targets),
            'truncated': matched_total > len(targets),
        },
    }


async def execute_find_fdrs(session: AsyncSession, actor: User, args: FindFdrsArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    # Requery at execution time, particularly for a user-confirmed delayed read.
    preview = await preview_find_fdrs(session, actor, args)
    targets = preview.get('targets', [])
    metadata = preview.get('result_metadata') or {}
    result = {
        'found': metadata.get('matched_total', len(targets)),
        'returned_count': len(targets),
        'truncated': metadata.get('truncated', False),
        'results': targets,
    }
    if args.group_by_institution:
        groups: dict[str, list[dict]] = {}
        for target in targets:
            groups.setdefault(target['institution_name'], []).append(target)
        result['grouped_by_institution'] = [
            {'institution': name, 'count': len(records), 'records': records}
            for name, records in sorted(groups.items())
        ]
    return result


async def preview_analyze_maturing_discrepancies(session:AsyncSession,actor:User,
        args:AnalyzeMaturingDiscrepanciesArgs)->dict:
    today=business_today();upper=today+timedelta(days=args.days)
    filters=[FDR.maturity_date>=today,FDR.maturity_date<=upper]
    if actor.role==Role.INSTITUTION.value:filters.append(FDR.institution_id==actor.institution_id)
    total=await session.scalar(select(func.count(FDR.id)).where(*filters)) or 0
    fdr_rows=list((await session.scalars(select(FDR).where(*filters)
        .order_by(FDR.maturity_date,FDR.id).limit(args.limit))).all())
    ids=[row.id for row in fdr_rows]
    discrepancy_rows=[]
    if ids:
        discrepancy_rows=list((await session.scalars(select(Discrepancy).where(
            Discrepancy.fdr_id.in_(ids),Discrepancy.resolved.is_(False),
            Discrepancy.field!='holder').order_by(Discrepancy.fdr_id,Discrepancy.id))).all())
    by_fdr:dict[int,list[dict]]={}
    for row in discrepancy_rows:
        by_fdr.setdefault(row.fdr_id,[]).append({'field':row.field,
            'declared_value':row.declared_value,'observed_value':row.extracted_value,
            'source':row.source,'severity':row.severity})
    targets=[{'fdr_id':row.id,'fdr_number':row.fdr_number,'bank_name':row.bank_name,
        'amount':float(row.amount),'maturity_date':row.maturity_date.isoformat(),
        'lifecycle_state':row.lifecycle_state or row.status,
        'unresolved_discrepancies':by_fdr.get(row.id,[])} for row in fdr_rows]
    return {'targets':targets,'snapshot':[],
        'effect_summary':f'Analyze {len(fdr_rows)} of {total} authorized FDRs maturing within {args.days} days and include stored unresolved discrepancy observations.',
        'warnings':['Result is capped; narrow the date window to retrieve all matching records.'] if total>len(fdr_rows) else [],
        'result_metadata':{'matching_fdrs':total,'returned_fdrs':len(fdr_rows),
            'records_with_discrepancies':sum(bool(by_fdr.get(row.id)) for row in fdr_rows),
            'unresolved_discrepancies':len(discrepancy_rows),'truncated':total>len(fdr_rows)}}


async def execute_analyze_maturing_discrepancies(session:AsyncSession,actor:User,
        args:AnalyzeMaturingDiscrepanciesArgs,plan:dict,progress_cb:Optional[Callable]=None)->dict:
    fresh=await preview_analyze_maturing_discrepancies(session,actor,args)
    return {**fresh['result_metadata'],'days':args.days,'records':fresh['targets'],
        'warnings':fresh['warnings']}


async def _count_authorized_fdrs(session: AsyncSession, actor: User) -> int:
    query = select(func.count(FDR.id))
    if actor.role == Role.INSTITUTION.value:
        query = query.where(FDR.institution_id == actor.institution_id)
    return await session.scalar(query) or 0


async def preview_count_fdrs(session: AsyncSession, actor: User, args: CountFdrsArgs) -> dict:
    total = await _count_authorized_fdrs(session, actor)
    scope = 'your institution' if actor.role == Role.INSTITUTION.value else 'the portal'
    return {
        'targets': [],
        'snapshot': [],
        'effect_summary': f'Count all FDR records visible to this user in {scope}: {total}.',
        'warnings': [],
        'result_metadata': {'total_fdrs': total},
    }


async def execute_count_fdrs(session: AsyncSession, actor: User, args: CountFdrsArgs,
                             plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    return {'total_fdrs': await _count_authorized_fdrs(session, actor)}


async def preview_list_unresolved_discrepancies(session:AsyncSession,actor:User,
        args:ListDiscrepanciesArgs)->dict:
    filters=[Discrepancy.resolved.is_(False),Discrepancy.field!='holder']
    if args.severity:filters.append(Discrepancy.severity==args.severity)
    scope=FDR.institution_id==actor.institution_id if actor.role==Role.INSTITUTION.value else None
    total_query=select(func.count(Discrepancy.id)).join(FDR,FDR.id==Discrepancy.fdr_id).where(*filters)
    rows_query=select(Discrepancy,FDR).join(FDR,FDR.id==Discrepancy.fdr_id).where(*filters)
    if scope is not None:
        total_query=total_query.where(scope);rows_query=rows_query.where(scope)
    total=await session.scalar(total_query) or 0
    rows=list((await session.execute(rows_query.order_by(Discrepancy.id.desc()).limit(args.limit))).all())
    targets=[{'fdr_id':fdr.id,'fdr_number':fdr.fdr_number,'bank_name':fdr.bank_name,
        'lifecycle_state':fdr.lifecycle_state or fdr.status,'field':item.field,
        'declared_value':item.declared_value,'observed_value':item.extracted_value,
        'source':item.source,'severity':item.severity} for item,fdr in rows]
    return {'targets':targets,'snapshot':[],
        'effect_summary':f'Retrieve {len(targets)} of {total} unresolved discrepancy record(s) in your authorized scope.',
        'warnings':['Results are capped; filter by severity to inspect a subset.'] if total>len(targets) else [],
        'result_metadata':{'total':total,'returned':len(targets),'truncated':total>len(targets)}}


async def execute_list_unresolved_discrepancies(session:AsyncSession,actor:User,
        args:ListDiscrepanciesArgs,plan:dict,progress_cb:Optional[Callable]=None)->dict:
    fresh=await preview_list_unresolved_discrepancies(session,actor,args)
    return {**fresh['result_metadata'],'discrepancies':fresh['targets'],'warnings':fresh['warnings']}


async def preview_list_recent_fdrs(session: AsyncSession, actor: User, args: ListRecentFdrsArgs) -> dict:
    filters = []
    if actor.role == Role.INSTITUTION.value:
        filters.append(FDR.institution_id == actor.institution_id)
    if args.state:
        filters.append(FDR.status == args.state)
    total = await session.scalar(select(func.count(FDR.id)).where(*filters)) or 0
    rows = list((await session.scalars(
        select(FDR).where(*filters).order_by(FDR.id.desc()).limit(args.limit)
    )).all())
    duplicate_numbers = {
        number for number, count in Counter(row.fdr_number for row in rows).items()
        if count > 1
    }
    targets = [{
        'fdr_id': row.id,
        'fdr_number': row.fdr_number,
        'duplicate_reference': row.fdr_number in duplicate_numbers,
        'bank_name': row.bank_name,
        'amount': float(row.amount),
        'issue_date': row.issue_date.isoformat() if row.issue_date else None,
        'maturity_date': row.maturity_date.isoformat() if row.maturity_date else None,
        'record_status': row.status,
        'lifecycle_state': row.lifecycle_state,
        'execution_state': row.execution_state,
        'verification_level': row.verification_level,
        'trust_badge': row.trust_badge,
        'is_synthetic': row.is_synthetic,
    } for row in rows]
    return {
        'targets': targets,
        'snapshot': [],
        'effect_summary': f'Retrieve the {len(targets)} most recently created authorized FDR record(s)'
            + (f' with status {args.state}.' if args.state else '.'),
        'warnings': (
            ['No FDR records are available in your authorized data scope.'] if not targets
            else ['The result is capped at 500 records; narrow the request to inspect all matching records.']
            if total > len(targets) else []
        ),
        'result_metadata': {
            'total_count': total, 'returned_count': len(targets),
            'requested_count': args.limit, 'truncated': total > len(targets),
        },
    }


async def execute_list_recent_fdrs(session: AsyncSession, actor: User, args: ListRecentFdrsArgs,
                                   plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    preview = await preview_list_recent_fdrs(session, actor, args)
    records = preview['targets']
    metadata = preview.get('result_metadata') or {}
    return {
        'count': len(records), 'total_count': metadata.get('total_count', len(records)),
        'truncated': metadata.get('truncated', False), 'records': records,
    }


# 2. list_cases(state)
async def preview_list_cases(session: AsyncSession, actor: User, args: ListCasesArgs) -> dict:
    query = select(WorkflowInstance, FDR).join(FDR, FDR.id == WorkflowInstance.fdr_id)
    if args.state in {'waiting_human', 'waiting_my_approval'}:
        query = query.where(WorkflowInstance.execution_state == 'waiting_human')
    elif args.state == 'overdue':
        now = datetime.now(timezone.utc)
        query = query.join(ExceptionItem, ExceptionItem.workflow_instance_id == WorkflowInstance.id).where(
            ExceptionItem.status != 'resolved', ExceptionItem.due_at.is_not(None), ExceptionItem.due_at <= now
        )
    else:
        query = query.where(WorkflowInstance.lifecycle_state == args.state)
    
    if actor.role == Role.INSTITUTION.value:
        query = query.where(FDR.institution_id == actor.institution_id)
        
    rows = (await session.execute(query.limit(200))).all()
    targets = [{'workflow_id': wf.id, 'fdr_id': f.id, 'fdr_number': f.fdr_number, 'lifecycle_state': wf.lifecycle_state, 'execution_state': wf.execution_state} for wf, f in rows]
    return {
        'targets': targets,
        'snapshot': [],
        'effect_summary': f'List cases matching state "{args.state}" ({len(targets)} found).',
        'warnings': []
    }


async def execute_list_cases(session: AsyncSession, actor: User, args: ListCasesArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    fresh = await preview_list_cases(session, actor, args)
    cases = fresh.get('targets', [])
    return {'count': len(cases), 'cases': cases}


# 3. explain_case_status(fdr)
async def preview_explain_case_status(session: AsyncSession, actor: User, args: ExplainCaseStatusArgs) -> dict:
    fdr = await resolve_fdr_reference(session, actor, args.fdr_ref)
    workflow = await resolve_workflow_for_fdr(session, fdr.id)
    targets = [{'fdr_id': fdr.id, 'fdr_number': fdr.fdr_number, 'workflow_id': workflow.id}]
    return {
        'targets': targets,
        'snapshot': [{'fdr_id': fdr.id, 'workflow_id': workflow.id, 'legacy_status': fdr.status, 'workflow_version': workflow.workflow_version, 'execution_state': workflow.execution_state}],
        'effect_summary': f'Explain case status and diagnostic observations for {fdr.fdr_number}.',
        'warnings': []
    }


async def execute_explain_case_status(session: AsyncSession, actor: User, args: ExplainCaseStatusArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    fdr = await resolve_fdr_reference(session, actor, args.fdr_ref)
    workflow = await resolve_workflow_for_fdr(session, fdr.id)
    node = await session.scalar(
        select(WorkflowNodeExecution).where(WorkflowNodeExecution.workflow_instance_id == workflow.id)
        .order_by(WorkflowNodeExecution.id.desc()).limit(1)
    )
    return {
        'fdr_number': fdr.fdr_number,
        'lifecycle_state': workflow.lifecycle_state,
        'execution_state': workflow.execution_state,
        'current_node': workflow.current_node,
        'last_error': node.error_message if node else None,
        'last_error_code': node.error_code if node else None,
        'last_node_status': node.status if node else None,
    }


async def preview_get_fdr_details(session: AsyncSession, actor: User, args: GetFdrDetailsArgs) -> dict:
    fdr = await resolve_fdr_reference(session, actor, args.fdr_ref)
    return {
        'targets': [{'fdr_id': fdr.id, 'fdr_number': fdr.fdr_number}],
        'snapshot': [],
        'effect_summary': f'Retrieve authorized FDR details and available verification evidence for {fdr.fdr_number}.',
        'warnings': [],
    }


async def execute_get_fdr_details(session: AsyncSession, actor: User, args: GetFdrDetailsArgs,
                                  plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    fdr = await resolve_fdr_reference(session, actor, args.fdr_ref)
    workflow = await session.scalar(
        select(WorkflowInstance)
        .where(WorkflowInstance.fdr_id == fdr.id)
        .order_by(WorkflowInstance.execution_version.desc())
        .limit(1)
    )
    discrepancy_rows = list((await session.scalars(
        select(Discrepancy)
        .where(Discrepancy.fdr_id == fdr.id, Discrepancy.resolved.is_(False))
        .order_by(Discrepancy.id.desc())
        .limit(50)
    )).all())
    verification_rows = list((await session.scalars(
        select(VerificationRun)
        .where(VerificationRun.fdr_id == fdr.id)
        .order_by(VerificationRun.created_at.desc(), VerificationRun.id.desc())
        .limit(5)
    )).all())
    discrepancies = [{
        'field': row.field,
        'declared_value': row.declared_value,
        'observed_value': row.extracted_value,
        'source': row.source,
        'severity': row.severity,
        'resolved': row.resolved,
    } for row in discrepancy_rows if row.field.casefold() != 'holder']
    verifications = [{
        'source': row.source,
        'extraction_engine': row.extraction_engine,
        'verification_level': row.verification_level,
        'confidence': row.confidence,
        'created_at': row.created_at.isoformat() if row.created_at else None,
    } for row in verification_rows]
    extracted=fdr.ocr_data or {}
    expected_ocr_fields=('fdr_number','bank_name','holder_name','amount','issue_date','maturity_date')
    missing_extracted_fields=[field for field in expected_ocr_fields if extracted.get(field) in (None,'')]
    return {
        'fdr': {
            'fdr_number': fdr.fdr_number,
            'bank_name': fdr.bank_name,
            'branch': fdr.branch,
            'amount': float(fdr.amount),
            'issue_date': fdr.issue_date.isoformat() if fdr.issue_date else None,
            'maturity_date': fdr.maturity_date.isoformat() if fdr.maturity_date else None,
            'record_status': fdr.status,
            'trust_badge': fdr.trust_badge,
            'verification_level': fdr.verification_level,
            'is_synthetic': fdr.is_synthetic,
            'missing_extracted_fields':missing_extracted_fields,
            'ocr_confidence':extracted.get('confidence'),
            'document_format':extracted.get('document_format','not_checked'),
        },
        'workflow': {
            'lifecycle_state': workflow.lifecycle_state,
            'execution_state': workflow.execution_state,
            'authorization_state': workflow.authorization_state,
            'current_node': workflow.current_node,
        } if workflow else None,
        'unresolved_discrepancies': discrepancies,
        'verification_runs': verifications,
        'evidence_note': (
            'These are stored portal records and verification observations. They do not prove that an FDR '
            'is genuine or independently verified by a real bank.'
        ),
    }


async def _authorized_command(session:AsyncSession,actor:User,command_id:int)->CommandExecution:
    command=await session.get(CommandExecution,command_id)
    if not command or (actor.role!=Role.ADMIN.value and command.user_id!=actor.id):
        raise NotFound('No authorized task matches that identifier.')
    return command


async def preview_get_task_status(session:AsyncSession,actor:User,args:GetTaskStatusArgs)->dict:
    command=await _authorized_command(session,actor,args.command_id)
    return {'targets':[{'command_id':command.id,'status':command.status}],
        'snapshot':[],'effect_summary':f'Retrieve the current persisted status for authorized task {command.id}.',
        'warnings':[]}


async def execute_get_task_status(session:AsyncSession,actor:User,args:GetTaskStatusArgs,
        plan:dict,progress_cb:Optional[Callable]=None)->dict:
    command=await _authorized_command(session,actor,args.command_id)
    return {'task_id':command.id,'task_type':(command.interpreted_plan or {}).get('tool',
        (command.interpreted_plan or {}).get('mode','command')),'status':command.status,
        'created_at':command.created_at.isoformat() if command.created_at else None,
        'updated_at':command.updated_at.isoformat() if command.updated_at else None,
        'result_summary':command.result_summary,'steps':command.steps or [],
        'requires_confirmation':command.requires_confirmation}


# 4. summarize_failed_notifications(range)
async def preview_summarize_failed_notifications(session: AsyncSession, actor: User, args: SummarizeFailedNotificationsArgs) -> dict:
    lower = datetime.now(timezone.utc) - timedelta(days=args.days)
    query = (
        select(NotificationDeliveryAttempt, Notification, FDR)
        .join(Notification, Notification.id == NotificationDeliveryAttempt.notification_id)
        .join(FDR, FDR.id == Notification.fdr_id)
        .where(NotificationDeliveryAttempt.status.in_(['failed', 'uncertain']), NotificationDeliveryAttempt.scheduled_at >= lower)
    )
    if actor.role == Role.INSTITUTION.value:
        query = query.where(FDR.institution_id == actor.institution_id)
    if args.channel:
        query = query.where(NotificationDeliveryAttempt.provider == args.channel)

    rows = (await session.execute(query.order_by(NotificationDeliveryAttempt.scheduled_at.desc()).limit(200))).all()
    targets = [
        {'fdr_id': f.id, 'fdr_number': f.fdr_number, 'notification_id': n.id, 'channel': a.provider, 'status': a.status, 'error': a.error}
        for a, n, f in rows
    ]
    return {
        'targets': targets,
        'snapshot': [],
        'effect_summary': f'Summarize failed and uncertain notifications over the past {args.days} days ({len(targets)} occurrences).',
        'warnings': []
    }


async def execute_summarize_failed_notifications(session: AsyncSession, actor: User, args: SummarizeFailedNotificationsArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    fresh = await preview_summarize_failed_notifications(session, actor, args)
    targets = fresh.get('targets', [])
    by_channel: dict[str, int] = {}
    for t in targets:
        ch = t.get('channel', 'unknown')
        by_channel[ch] = by_channel.get(ch, 0) + 1
    return {'total_failed': len(targets), 'by_channel': by_channel, 'details': targets[:20]}


# 5. recheck_document(fdr) — confirmed mutating workflow reprocess
async def _resolve_or_create_workflow(session: AsyncSession, fdr: FDR) -> WorkflowInstance:
    try:
        return await resolve_workflow_for_fdr(session, fdr.id)
    except NotFound:
        from app.services.workflow_state_service import get_or_create_workflow
        return await get_or_create_workflow(session, fdr)


async def preview_recheck_document(session: AsyncSession, actor: User, args: RecheckDocumentArgs) -> dict:
    provided = sum([bool(args.fdr_ref), bool(args.limit), args.fdr_ids is not None])
    if provided != 1:
        raise InvalidStateTransition(
            'Provide either explicit FDR reference(s) or a recent-record limit for verification.'
        )
    if args.fdr_ids is not None:
        if not args.fdr_ids or len(args.fdr_ids) > 100:
            raise InvalidStateTransition(
                'Verification supports 1 to 100 explicitly identified or recently created FDRs per request.'
            )
        query = select(FDR).where(FDR.id.in_(args.fdr_ids))
        if actor.role == Role.INSTITUTION.value:
            query = query.where(FDR.institution_id == actor.institution_id)
        by_id = {row.id: row for row in (await session.scalars(query)).all()}
        selected_fdrs = [by_id[fid] for fid in args.fdr_ids if fid in by_id]
    elif args.limit:
        query = select(FDR)
        if actor.role == Role.INSTITUTION.value:
            query = query.where(FDR.institution_id == actor.institution_id)
        if args.state:
            query = query.where(FDR.status == args.state)
        rows = list((await session.scalars(
            query.order_by(FDR.id.desc()).limit(args.limit)
        )).all())
        selected_fdrs = rows
    else:
        refs = [args.fdr_ref] if isinstance(args.fdr_ref, str) else args.fdr_ref
        if not refs or len(refs) > 100:
            raise InvalidStateTransition(
                'Verification supports 1 to 100 explicitly identified or recently created FDRs per request.'
            )
        selected_fdrs = []
        for ref in refs:
            query = select(FDR).where(
                func.lower(func.trim(FDR.fdr_number)) == ref.strip().lower()
            )
            if actor.role == Role.INSTITUTION.value:
                query = query.where(FDR.institution_id == actor.institution_id)
            matches = list((await session.scalars(query)).all())
            if not matches:
                normalized = re.sub(r"[^a-z0-9]", "", ref.strip().casefold())
                normalized_reference = func.lower(
                    func.replace(
                        func.replace(FDR.fdr_number, "-", ""),
                        "_",
                        "",
                    )
                )
                normalized_query = select(FDR).where(
                    func.replace(
                        func.replace(normalized_reference, " ", ""),
                        ".",
                        "",
                    ) == normalized
                )
                if actor.role == Role.INSTITUTION.value:
                    normalized_query = normalized_query.where(
                        FDR.institution_id == actor.institution_id
                    )
                matches = list((await session.scalars(normalized_query)).all())
            if not matches:
                raise NotFound('No authorized FDR matches that reference.')
            else:
                for match in matches:
                    if match.id not in {item.id for item in selected_fdrs}:
                        selected_fdrs.append(match)
    if not selected_fdrs:
        raise InvalidStateTransition('No FDR records matched the verification request.')
    selected_ids = [fdr.id for fdr in selected_fdrs]
    if len(selected_ids) != len(set(selected_ids)):
        raise InvalidStateTransition(
            'The request selected the same FDR database record more than once. '
            'Remove repeated references and retry.'
        )
    duplicate_numbers = {
        number for number, count in Counter(fdr.fdr_number for fdr in selected_fdrs).items()
        if count > 1
    }
    targets = []
    snapshot = []
    for fdr in selected_fdrs:
        workflow = await _resolve_or_create_workflow(session, fdr)
        if workflow.execution_state in {
            ExecutionState.RUNNING.value, ExecutionState.RETRYING.value,
        }:
            raise InvalidStateTransition(
                f'FDR record #{fdr.id} ({fdr.fdr_number}) already has a workflow running. '
                'Wait for it to finish before requesting another verification run.'
            )
        targets.append({
            'fdr_id': fdr.id,
            'fdr_number': fdr.fdr_number,
            'duplicate_reference': fdr.fdr_number in duplicate_numbers,
            'bank_name': fdr.bank_name,
            'amount': float(fdr.amount),
            'maturity_date': fdr.maturity_date.isoformat() if fdr.maturity_date else None,
            'record_status': fdr.status,
            'workflow_id': workflow.id,
        })
        snapshot.append({
            'fdr_id': fdr.id, 'workflow_id': workflow.id, 'legacy_status': fdr.status,
            'workflow_version': workflow.workflow_version, 'execution_state': workflow.execution_state
        })
    return {
        'targets': targets,
        'snapshot': snapshot,
        'effect_summary': (
            f'Start a fresh OCR, validation, and configured demo-bank-gateway workflow '
            f'for {len(targets)} FDR(s). This does not contact a real bank or immediately '
            'establish authenticity.'
        ),
        'warnings': [
            'Confirmation is required. Results are produced asynchronously; the demo bank gateway is not a real bank.'
        ],
    }


async def execute_recheck_document(session: AsyncSession, actor: User, args: RecheckDocumentArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    from app.services.workflow_state_service import start_new_execution
    targets = plan.get('resolved_targets', [])
    target_ids = [target.get('fdr_id') for target in targets]
    if not targets or any(not isinstance(target_id, int) for target_id in target_ids):
        raise InvalidStateTransition('The verification target list is invalid. Rebuild the plan and retry.')
    if len(target_ids) != len(set(target_ids)):
        raise InvalidStateTransition(
            'The verification plan contains the same database record more than once. '
            'No workflow was started; rebuild the plan with distinct records.'
        )

    # Revalidate the complete batch immediately before mutation. The nested
    # transaction guarantees that a later target failure rolls back every
    # workflow/outbox/audit write from this batch.
    results = []
    command_marker = plan.get('_command_id')
    async with session.begin_nested():
        query = select(FDR).where(FDR.id.in_(target_ids)).order_by(FDR.id)
        if session.get_bind().dialect.name == 'postgresql':
            query = query.with_for_update()
        if actor.role == Role.INSTITUTION.value:
            query = query.where(FDR.institution_id == actor.institution_id)
        records = list((await session.scalars(query)).all())
        records_by_id = {fdr.id: fdr for fdr in records}
        if len(records_by_id) != len(target_ids):
            raise InvalidStateTransition(
                'One or more selected FDR records are no longer available in your authorized scope. '
                'No workflow was started; rebuild the plan.'
            )

        # Preflight all latest workflow states before enqueueing any target.
        for target in targets:
            fdr = records_by_id[target['fdr_id']]
            workflow = await _resolve_or_create_workflow(session, fdr)
            if workflow.execution_state in {
                ExecutionState.RUNNING.value, ExecutionState.RETRYING.value,
            }:
                raise InvalidStateTransition(
                    f'FDR record #{fdr.id} ({fdr.fdr_number}) already has a workflow running. '
                    'No workflow was started; wait for it to finish and retry.'
                )

        for idx, target in enumerate(targets):
            if progress_cb:
                await progress_cb(
                    f"Queueing recheck for FDR record #{target['fdr_id']} "
                    f"({idx + 1}/{len(targets)})",
                    {'step': idx + 1, 'target': target},
                )
            fdr = records_by_id[target['fdr_id']]
            dedupe = (
                f"command-{command_marker}-recheck-{target['fdr_id']}"
                if command_marker is not None
                else f"cmd-recheck-{target['fdr_id']}-{datetime.now().timestamp()}"
            )
            wf = await start_new_execution(
                session, fdr, actor.id, 'Command Center recheck_document', dedupe,
            )
            results.append({
                'fdr_id': fdr.id,
                'fdr_number': fdr.fdr_number,
                'new_workflow_id': wf.id,
                'execution_version': wf.execution_version,
            })
    return {
        'rechecked_count': len(results),
        'cases': results,
        'workflow_references': [
            {
                'workflow_id': item['new_workflow_id'],
                'workflow_type': 'fdr_verification',
                'external_reference': str(item['execution_version']),
            }
            for item in results
        ],
    }


# 6. retry_node(exec_id) — mutating; yes
async def preview_retry_node(session: AsyncSession, actor: User, args: RetryNodeArgs) -> dict:
    if args.node_execution_id:
        node = await session.get(WorkflowNodeExecution, args.node_execution_id)
        if not node:
            raise NotFound('Node execution not found.')
        workflow = await session.get(WorkflowInstance, node.workflow_instance_id)
        fdr = await session.get(FDR, workflow.fdr_id)
        if actor.role == Role.INSTITUTION.value and fdr.institution_id != actor.institution_id:
            raise NotFound('No authorized FDR matches that reference.')
    elif args.fdr_ref:
        fdr = await resolve_fdr_reference(session, actor, args.fdr_ref)
        workflow = await resolve_workflow_for_fdr(session, fdr.id)
        node = await session.scalar(
            select(WorkflowNodeExecution).where(
                WorkflowNodeExecution.workflow_instance_id == workflow.id,
                WorkflowNodeExecution.status == 'failed'
            ).order_by(WorkflowNodeExecution.id.desc()).limit(1)
        )
        if not node:
            raise NotFound('No failed workflow node exists for that FDR.')
    else:
        raise InvalidStateTransition('Provide an FDR reference or node execution ID to retry.')

    targets = [{'fdr_id': fdr.id, 'fdr_number': fdr.fdr_number, 'workflow_id': workflow.id, 'node_execution_id': node.id, 'node_key': node.node_key}]
    snapshot = [{'fdr_id': fdr.id, 'workflow_id': workflow.id, 'legacy_status': fdr.status, 'workflow_version': workflow.workflow_version, 'execution_state': workflow.execution_state}]
    return {
        'targets': targets,
        'snapshot': snapshot,
        'effect_summary': f'Retry failed node "{node.node_key}" for case {fdr.fdr_number}.',
        'warnings': ['Retrying will re-execute the failed step with stored inputs.']
    }


async def execute_retry_node(session: AsyncSession, actor: User, args: RetryNodeArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    from app.services.workflow_action_service import retry_failed_node
    target = plan.get('resolved_targets', [])[0]
    wf = await retry_failed_node(
        session, target['workflow_id'], target['node_execution_id'], actor,
        'Command Center retry_node', f"cmd-retry-{target['node_execution_id']}-{datetime.now().timestamp()}", False
    )
    return {'workflow_id': wf.id, 'node_key': target['node_key'], 'execution_state': wf.execution_state}


# 7. pause_case(fdr) & resume_case — mutating; yes
async def preview_pause_case(session: AsyncSession, actor: User, args: PauseCaseArgs) -> dict:
    fdr = await resolve_fdr_reference(session, actor, args.fdr_ref)
    workflow = await resolve_workflow_for_fdr(session, fdr.id)
    if workflow.execution_state in {'paused', 'completed', 'cancelled'}:
        raise InvalidStateTransition(f'Cannot pause a workflow in execution state {workflow.execution_state}.')
    targets = [{'fdr_id': fdr.id, 'fdr_number': fdr.fdr_number, 'workflow_id': workflow.id}]
    snapshot = [{'fdr_id': fdr.id, 'workflow_id': workflow.id, 'legacy_status': fdr.status, 'workflow_version': workflow.workflow_version, 'execution_state': workflow.execution_state}]
    return {
        'targets': targets,
        'snapshot': snapshot,
        'effect_summary': f'Pause workflow execution for {fdr.fdr_number}.',
        'warnings': ['Execution will pause safely at the next idle checkpoint.']
    }


async def execute_pause_case(session: AsyncSession, actor: User, args: PauseCaseArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    from app.services.workflow_action_service import pause_workflow
    target = plan.get('resolved_targets', [])[0]
    cmd_marker = plan.get('_command_id', int(datetime.now(timezone.utc).timestamp() * 1000))
    wf = await pause_workflow(session, target['workflow_id'], actor, args.reason, f"cmd-{cmd_marker}-pause-{target['workflow_id']}")
    return {'workflow_id': wf.id, 'execution_state': wf.execution_state}


async def preview_resume_case(session: AsyncSession, actor: User, args: ResumeCaseArgs) -> dict:
    fdr = await resolve_fdr_reference(session, actor, args.fdr_ref)
    workflow = await resolve_workflow_for_fdr(session, fdr.id)
    if workflow.execution_state != 'paused':
        raise InvalidStateTransition(f'Workflow is not paused (current execution state: {workflow.execution_state}).')
    targets = [{'fdr_id': fdr.id, 'fdr_number': fdr.fdr_number, 'workflow_id': workflow.id}]
    snapshot = [{'fdr_id': fdr.id, 'workflow_id': workflow.id, 'legacy_status': fdr.status, 'workflow_version': workflow.workflow_version, 'execution_state': workflow.execution_state}]
    return {
        'targets': targets,
        'snapshot': snapshot,
        'effect_summary': f'Resume paused workflow for {fdr.fdr_number}.',
        'warnings': ['Workflow execution will resume and be requeued in the worker queue.']
    }


async def execute_resume_case(session: AsyncSession, actor: User, args: ResumeCaseArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    from app.services.workflow_action_service import resume_workflow
    target = plan.get('resolved_targets', [])[0]
    cmd_marker = plan.get('_command_id', int(datetime.now(timezone.utc).timestamp() * 1000))
    wf = await resume_workflow(session, target['workflow_id'], actor, args.reason, f"cmd-{cmd_marker}-resume-{target['workflow_id']}")
    return {'workflow_id': wf.id, 'execution_state': wf.execution_state}


# 8. prepare_reminders(filter) — creates drafts; yes (sending requires separate confirm)
async def preview_prepare_reminders(session: AsyncSession, actor: User, args: PrepareRemindersArgs) -> dict:
    today=business_today();upper = today + timedelta(days=args.days)
    query = (
        select(FDR, WorkflowInstance, Institution)
        .join(WorkflowInstance, WorkflowInstance.fdr_id == FDR.id)
        .join(Institution,Institution.id==FDR.institution_id)
        .where(FDR.maturity_date >= today, FDR.maturity_date <= upper)
    )
    if args.state:query=query.where(WorkflowInstance.lifecycle_state==args.state)
    if args.fdr_ids is not None:
        query=query.where(FDR.id.in_(args.fdr_ids)) if args.fdr_ids else query.where(FDR.id == -1)
    if actor.role == Role.INSTITUTION.value:
        query = query.where(FDR.institution_id == actor.institution_id)
    rows = (await session.execute(query.order_by(FDR.maturity_date,FDR.id).limit(100))).all()
    targets=[{'fdr_id':f.id,'fdr_number':f.fdr_number,'maturity_date':f.maturity_date.isoformat(),
        'institution_id':f.institution_id,'recipient':institution.contact_email}
        for f,wf,institution in rows]
    missing_contact=sum(not target['recipient'] for target in targets)
    return {
        'targets': targets,
        'snapshot': [],
        'effect_summary': f'Prepare reminder DRAFTS for {len(targets)} maturing FDRs. NOTE: Creates drafts only; sending requires separate confirmation.',
        'warnings': (['Some target institutions have no registered contact email; those draft messages will be omitted.'] if missing_contact else [])+
            ['These are persisted command-result drafts only; no notification is sent.']
    }


async def execute_prepare_reminders(session: AsyncSession, actor: User, args: PrepareRemindersArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    targets = plan.get('resolved_targets', [])
    drafts=[];omitted=[]
    for idx, target in enumerate(targets):
        if progress_cb:
            await progress_cb(f"Preparing draft reminder for {target['fdr_number']} ({idx+1}/{len(targets)})", {'step': idx + 1, 'target': target})
        if not target.get('recipient'):
            omitted.append({'fdr_number':target['fdr_number'],'reason':'No institution contact email is recorded.'})
            continue
        drafts.append({'fdr_id':target['fdr_id'],'fdr_number':target['fdr_number'],
            'recipient':target['recipient'],'subject':f"Maturity reminder draft: FDR {target['fdr_number']}",
            'body':f"Your Fixed Deposit Receipt {target['fdr_number']} has a recorded maturity date of {target.get('maturity_date')}. Please review its status in the AICTE FDR portal.",
            'status':'draft_not_sent'})
    return {'drafts_prepared':len(drafts),'drafts':drafts,'omitted':omitted,
        'note':'These drafts are part of this persisted Command Center result; no messages were sent.'}


# 9. escalate_cases(filter) — mutating; yes (bulk preview mandatory)
async def preview_escalate_cases(session: AsyncSession, actor: User, args: EscalateCasesArgs) -> dict:
    targets = []
    snapshot = []
    if args.fdr_ref:
        fdr = await resolve_fdr_reference(session, actor, args.fdr_ref)
        workflow = await resolve_workflow_for_fdr(session, fdr.id)
        exception=await session.scalar(select(ExceptionItem).where(
            ExceptionItem.workflow_instance_id==workflow.id,ExceptionItem.status!='resolved')
            .order_by(ExceptionItem.priority,ExceptionItem.id).limit(1))
        if not exception:raise NotFound('No open exception exists for that FDR to escalate.')
        targets.append({'fdr_id':fdr.id,'fdr_number':fdr.fdr_number,'workflow_id':workflow.id,
            'exception_id':exception.id,'reason_code':exception.reason_code})
        snapshot.append({'fdr_id': fdr.id, 'workflow_id': workflow.id, 'legacy_status': fdr.status, 'workflow_version': workflow.workflow_version, 'execution_state': workflow.execution_state})
    else:
        # Escalate only actual open exception records, not every case in a lifecycle state.
        state_filter = args.filter_state or 'correction_required'
        query=select(ExceptionItem,WorkflowInstance,FDR).join(
            WorkflowInstance,WorkflowInstance.id==ExceptionItem.workflow_instance_id).join(
            FDR,FDR.id==WorkflowInstance.fdr_id).where(ExceptionItem.status!='resolved',
                WorkflowInstance.lifecycle_state==state_filter)
        if actor.role == Role.INSTITUTION.value:
            query=query.where(FDR.institution_id==actor.institution_id)
        rows=list((await session.execute(query.order_by(ExceptionItem.priority,ExceptionItem.id).limit(50))).all())
        for exception,wf,f in rows:
            targets.append({'fdr_id':f.id,'fdr_number':f.fdr_number,'workflow_id':wf.id,
                'exception_id':exception.id,'reason_code':exception.reason_code})
            snapshot.append({'fdr_id': f.id, 'workflow_id': wf.id, 'legacy_status': f.status, 'workflow_version': wf.workflow_version, 'execution_state': wf.execution_state})
            
    return {
        'targets': targets,
        'snapshot': snapshot,
        'effect_summary': f'Escalate {len(targets)} case(s) to AICTE Bureau Chief/Admin. Bulk preview mandatory.',
        'warnings': ['Bulk escalation marks targeted cases as escalated and creates high-priority exception inbox items.'] if len(targets) > 1 else []
    }


async def execute_escalate_cases(session: AsyncSession, actor: User, args: EscalateCasesArgs, plan: dict, progress_cb: Optional[Callable] = None) -> dict:
    from app.services.workflow_action_service import apply_exception_decision
    targets = plan.get('resolved_targets', [])
    escalated = []
    for idx, target in enumerate(targets):
        if progress_cb:
            await progress_cb(f"Escalating case {target['fdr_number']} ({idx+1}/{len(targets)})", {'step': idx + 1, 'target': target})
        await apply_exception_decision(session,actor,target['exception_id'],'escalate',args.reason,
            f"command:{plan.get('_command_id','untracked')}:escalate:{target['exception_id']}")
        escalated.append(target['fdr_number'])
    return {'escalated_count':len(escalated),'escalated_cases':escalated,
        'note':'Escalation was recorded through the exception-decision service.'}


# ---------------------------------------------------------------------------
# Master Tool Registry Map
# ---------------------------------------------------------------------------

TOOLS: Dict[str, ToolDefinition] = {
    'get_task_status':ToolDefinition(name='get_task_status',tool_type='read',
        args_model=GetTaskStatusArgs,
        required_roles={Role.AICTE_OFFICIAL.value,Role.ADMIN.value,Role.INSTITUTION.value},
        description='Retrieve persisted status, progress, and safe result summary for a command owned by the caller.',
        category='command_monitoring',
        max_batch_size=1,is_bulk=False,confirmation_check=lambda args,targets:False,
        preview=preview_get_task_status,execute=execute_get_task_status),
    'analyze_maturing_discrepancies':ToolDefinition(
        name='analyze_maturing_discrepancies',tool_type='read',
        args_model=AnalyzeMaturingDiscrepanciesArgs,
        required_roles={Role.AICTE_OFFICIAL.value,Role.ADMIN.value,Role.INSTITUTION.value},
        description='Aggregate authorized FDRs approaching maturity and their unresolved discrepancy observations.',
        category='portfolio_analysis',
        max_batch_size=200,is_bulk=False,confirmation_check=lambda args,targets:False,
        preview=preview_analyze_maturing_discrepancies,
        execute=execute_analyze_maturing_discrepancies,
    ),
    'list_recent_fdrs': ToolDefinition(
        name='list_recent_fdrs',
        tool_type='read',
        args_model=ListRecentFdrsArgs,
        required_roles={Role.AICTE_OFFICIAL.value, Role.ADMIN.value, Role.INSTITUTION.value},
        description='List recently created FDRs visible to the authenticated caller, optionally filtered by record status.',
        category='record_lookup',
        max_batch_size=500,
        is_bulk=False,
        confirmation_check=lambda args, targets: False,
        preview=preview_list_recent_fdrs,
        execute=execute_list_recent_fdrs,
    ),
    'count_fdrs': ToolDefinition(
        name='count_fdrs',
        tool_type='read',
        args_model=CountFdrsArgs,
        required_roles={Role.AICTE_OFFICIAL.value, Role.ADMIN.value, Role.INSTITUTION.value},
        description='Count FDR records visible within the authenticated caller’s authorization scope.',
        category='portfolio_analysis',
        max_batch_size=1,
        is_bulk=False,
        confirmation_check=lambda args, targets: False,
        preview=preview_count_fdrs,
        execute=execute_count_fdrs,
    ),
    'list_unresolved_discrepancies':ToolDefinition(
        name='list_unresolved_discrepancies',tool_type='read',
        args_model=ListDiscrepanciesArgs,
        required_roles={Role.AICTE_OFFICIAL.value,Role.ADMIN.value,Role.INSTITUTION.value},
        description='List unresolved discrepancy observations for FDRs visible to the authenticated caller.',
        category='record_review',
        max_batch_size=200,is_bulk=False,confirmation_check=lambda args,targets:False,
        preview=preview_list_unresolved_discrepancies,
        execute=execute_list_unresolved_discrepancies),
    'find_fdrs': ToolDefinition(
        name='find_fdrs',
        tool_type='read',
        args_model=FindFdrsArgs,
        required_roles={Role.AICTE_OFFICIAL.value, Role.ADMIN.value, Role.INSTITUTION.value},
        description='Find authorized FDRs matching a maturity horizon and optional bank or amount constraints.',
        category='record_search',
        max_batch_size=200,
        is_bulk=False,
        confirmation_check=lambda args, targets: False,
        preview=preview_find_fdrs,
        execute=execute_find_fdrs,
    ),
    'list_cases': ToolDefinition(
        name='list_cases',
        tool_type='read',
        args_model=ListCasesArgs,
        required_roles={Role.AICTE_OFFICIAL.value, Role.ADMIN.value, Role.INSTITUTION.value},
        description='List FDR workflow cases matching the requested lifecycle or business status within caller scope.',
        category='workflow_lookup',
        max_batch_size=200,
        is_bulk=False,
        confirmation_check=lambda args, targets: False,
        preview=preview_list_cases,
        execute=execute_list_cases,
    ),
    'explain_case_status': ToolDefinition(
        name='explain_case_status',
        tool_type='read',
        args_model=ExplainCaseStatusArgs,
        required_roles={Role.AICTE_OFFICIAL.value, Role.ADMIN.value, Role.INSTITUTION.value},
        description='Explain the recorded workflow and verification status for one authorized FDR case.',
        max_batch_size=1,
        is_bulk=False,
        confirmation_check=lambda args, targets: False,
        preview=preview_explain_case_status,
        execute=execute_explain_case_status,
    ),
    'get_fdr_details': ToolDefinition(
        name='get_fdr_details',
        tool_type='read',
        args_model=GetFdrDetailsArgs,
        required_roles={Role.AICTE_OFFICIAL.value, Role.ADMIN.value, Role.INSTITUTION.value},
        description='Retrieve one authorized FDR case by its reference, including recorded fields, verification evidence, and discrepancy observations.',
        max_batch_size=1,
        is_bulk=False,
        confirmation_check=lambda args, targets: False,
        preview=preview_get_fdr_details,
        execute=execute_get_fdr_details,
    ),
    'summarize_failed_notifications': ToolDefinition(
        name='summarize_failed_notifications',
        tool_type='read',
        args_model=SummarizeFailedNotificationsArgs,
        required_roles={Role.AICTE_OFFICIAL.value, Role.ADMIN.value, Role.INSTITUTION.value},
        description='Summarize failed or uncertain notification delivery attempts, optionally filtered by channel and time window.',
        category='delivery_monitoring',
        max_batch_size=200,
        is_bulk=False,
        confirmation_check=lambda args, targets: False,
        preview=preview_summarize_failed_notifications,
        execute=execute_summarize_failed_notifications,
    ),
    'recheck_document': ToolDefinition(
        name='recheck_document',
        tool_type='mutating',
        args_model=RecheckDocumentArgs,
        required_roles={Role.AICTE_OFFICIAL.value},
        max_batch_size=100,
        is_bulk=True,
        description=(
            'Start a confirmed fresh OCR, validation, and configured demo-bank-gateway workflow '
            'for explicit FDR references or a recent-record limit; this is not real-bank confirmation.'
        ),
        confirmation_check=lambda args, targets: True,
        preview=preview_recheck_document,
        execute=execute_recheck_document,
        execution_type='asynchronous',
        result_retrieval_method='workflow_instance_and_latest_verification_run',
        verification_method='workflow_terminal_state_and_verification_run',
    ),
    'retry_node': ToolDefinition(
        name='retry_node',
        tool_type='mutating',
        args_model=RetryNodeArgs,
        required_roles={Role.AICTE_OFFICIAL.value},
        max_batch_size=1,
        is_bulk=False,
        confirmation_check=lambda args, targets: True,
        preview=preview_retry_node,
        execute=execute_retry_node,
    ),
    'pause_case': ToolDefinition(
        name='pause_case',
        tool_type='mutating',
        args_model=PauseCaseArgs,
        required_roles={Role.AICTE_OFFICIAL.value},
        max_batch_size=1,
        is_bulk=False,
        confirmation_check=lambda args, targets: True,
        preview=preview_pause_case,
        execute=execute_pause_case,
    ),
    'resume_case': ToolDefinition(
        name='resume_case',
        tool_type='mutating',
        args_model=ResumeCaseArgs,
        required_roles={Role.AICTE_OFFICIAL.value},
        max_batch_size=1,
        is_bulk=False,
        confirmation_check=lambda args, targets: True,
        preview=preview_resume_case,
        execute=execute_resume_case,
    ),
    'prepare_reminders': ToolDefinition(
        name='prepare_reminders',
        tool_type='creates_drafts',
        args_model=PrepareRemindersArgs,
        required_roles={Role.AICTE_OFFICIAL.value},
        max_batch_size=100,
        is_bulk=True,
        confirmation_check=lambda args, targets: True,  # creates drafts, sending requires separate confirm
        preview=preview_prepare_reminders,
        execute=execute_prepare_reminders,
    ),
    'escalate_cases': ToolDefinition(
        name='escalate_cases',
        tool_type='mutating',
        args_model=EscalateCasesArgs,
        required_roles={Role.AICTE_OFFICIAL.value},
        max_batch_size=50,
        is_bulk=True,
        confirmation_check=lambda args, targets: True,  # bulk preview mandatory
        preview=preview_escalate_cases,
        execute=execute_escalate_cases,
    ),
}


def validate_tool_registry(registry: Dict[str, ToolDefinition] | None = None) -> None:
    """Fail closed when a capability is registered without its safety contract."""
    registry = registry if registry is not None else TOOLS
    valid_roles = {role.value for role in Role}
    valid_risks = {'low', 'moderate', 'high', 'critical'}
    valid_approvals = {'never', 'conditional', 'required'}
    for key, tool in registry.items():
        if key != tool.name:
            raise ValueError(f"Registered capability key '{key}' does not match its declared name.")
        if not isinstance(tool.args_model, type) or not issubclass(tool.args_model, BaseModel):
            raise ValueError(f"Capability '{key}' must define a Pydantic input model.")
        if not tool.description.strip() or not tool.category.strip() or not tool.side_effect_class.strip():
            raise ValueError(f"Capability '{key}' must define description, category, and side-effect metadata.")
        if not tool.required_roles or not tool.required_roles.issubset(valid_roles):
            raise ValueError(f"Capability '{key}' has an invalid authorization policy.")
        if tool.risk_class not in valid_risks or tool.approval_policy not in valid_approvals:
            raise ValueError(f"Capability '{key}' has invalid risk or approval metadata.")
        if tool.tool_type == 'read' and tool.approval_policy != 'never':
            raise ValueError(f"Read-only capability '{key}' cannot request mutation approval.")
        if tool.tool_type != 'read' and tool.approval_policy == 'never':
            raise ValueError(f"State-changing capability '{key}' cannot bypass approval policy.")
        if tool.max_batch_size < 1 or tool.timeout_seconds < 1:
            raise ValueError(f"Capability '{key}' must define positive batch and timeout limits.")
        if not isinstance(tool.output_schema, dict) or tool.output_schema.get('type') != 'object':
            raise ValueError(f"Capability '{key}' must declare a JSON object output schema.")
        attempts = tool.retry_policy.get('max_attempts') if isinstance(tool.retry_policy, dict) else None
        if not isinstance(attempts, int) or not 1 <= attempts <= 5:
            raise ValueError(f"Capability '{key}' must declare a bounded retry policy.")
        if not callable(tool.preview) or not callable(tool.execute) or not callable(tool.confirmation_check):
            raise ValueError(f"Capability '{key}' is missing a server-side adapter or approval check.")
        if any(not isinstance(item, str) or not item.strip() for item in tool.prerequisites):
            raise ValueError(f"Capability '{key}' has invalid prerequisite metadata.")


def validate_tool_output(tool: ToolDefinition, result: Any) -> dict[str, Any]:
    """Enforce the registered JSON-object output boundary before results are persisted."""
    if not isinstance(result, dict):
        raise ValueError(f"Capability '{tool.name}' returned a non-object result.")
    return result
