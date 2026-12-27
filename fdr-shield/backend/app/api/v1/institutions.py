"""Institution CRUD (bureau), self-profile (institution), and Assistant Agent (Agent A)."""

from fastapi import APIRouter, Depends, UploadFile, File, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.database import get_session
from app.core.deps import get_current_user, require_roles, pagination, Pagination, get_client_ip
from app.core.enums import Role
from app.schemas.institution import AgentRunResponse, AssistantMessageRequest, AssistantMessageResponse, InstitutionCreate
from app.schemas.auth import AdminUserOut, RegistrationDecisionRequest
from app.services import institution_service
from app.services import institution_assistant_service
from app.services import user_admin_service

router = APIRouter()


@router.get("")
async def list_institutions(
    q: str | None = None,
    state: str | None = None,
    page: Pagination = Depends(pagination),
    session = Depends(get_session),
    user = Depends(require_roles('aicte_official', 'admin'))
):
    # Paginated search; include fdr_count and total_value
    return await institution_service.search_institutions(session, q, state, page)


@router.post("")
async def create_institution(
    body: InstitutionCreate,
    session = Depends(get_session),
    user = Depends(require_roles('admin'))
):
    # Create institution and invite its initial account holder.
    return await institution_service.create_institution(session, body, user)


# Phase 10: Step 10.1 - POST /institution/assistant/messages (caller's own cases only)
@router.post("/assistant/messages", response_model=AssistantMessageResponse)
async def assistant_messages(
    body: AssistantMessageRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user = Depends(get_current_user)
):
    if user.role not in {Role.INSTITUTION.value, Role.AICTE_OFFICIAL.value, Role.ADMIN.value}:
        raise HTTPException(403, 'Institution Assistant is only accessible to authenticated users.')
    if user.role == Role.INSTITUTION.value and not user.institution_id:
        raise HTTPException(404, 'User has no associated institution.')
    from app.services.rate_limit_service import enforce_rate_limit
    from app.core.config import get_settings
    await enforce_rate_limit('institution-assistant',f'{user.id}:{get_client_ip(request)}',get_settings().rate_limit_assistant_per_minute,60)
    result = await institution_assistant_service.process_institution_message(
        session, user, body.message, body.fdr_ref, body.conversation_id,
        confirmation_token=body.confirmation_token,
        approved=body.approved,
        idempotency_key=body.idempotency_key,
        ip=get_client_ip(request),
        user_agent=request.headers.get('user-agent', '')[:255],
    )
    return {
        'reply': result['reply'],
        'source_tag': result.get('source_tag'),
        'tool_used': result.get('tool_used'),
        'tool_results': result.get('tool_results'),
        'next_action': result.get('next_action'),
        'fdr_ref': result.get('fdr_ref'),
        'execution_status': result.get('execution_status'),
        'execution_status_detail': result.get('execution_status_detail'),
        'citations': result.get('citations'),
        'trace_id': result.get('trace_id'),
        'conversation_id': result.get('conversation_id'),
        'requires_confirmation': result.get('requires_confirmation', False),
        'run_id': result.get('run_id'),
        'run_status': result.get('run_status'),
        'plan_summary': result.get('plan_summary') or [],
    }


def _ensure_assistant_access(user) -> None:
    if user.role not in {Role.INSTITUTION.value, Role.AICTE_OFFICIAL.value, Role.ADMIN.value}:
        raise HTTPException(403, 'Institution Assistant is only accessible to authenticated users.')
    if user.role == Role.INSTITUTION.value and not user.institution_id:
        raise HTTPException(404, 'User has no associated institution.')
    if user.role in {Role.AICTE_OFFICIAL.value, Role.ADMIN.value} and not user.institution_id:
        raise HTTPException(404, 'User has no associated institution.')


@router.get("/assistant/runs/{run_id}", response_model=AgentRunResponse)
async def get_assistant_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
    user = Depends(get_current_user),
):
    _ensure_assistant_access(user)
    return await institution_assistant_service.get_institution_run(session, user, run_id)


@router.post("/assistant/runs/{run_id}/cancel", response_model=AgentRunResponse)
async def cancel_assistant_run(
    run_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user = Depends(get_current_user),
):
    _ensure_assistant_access(user)
    from app.services.rate_limit_service import enforce_rate_limit
    from app.core.config import get_settings
    await enforce_rate_limit(
        'institution-assistant-cancel',
        f'{user.id}:{get_client_ip(request)}',
        get_settings().rate_limit_assistant_per_minute,
        60,
    )
    return await institution_assistant_service.cancel_institution_run(
        session, user, run_id, ip=get_client_ip(request),
    )


@router.get('/ml/recommendations')
async def institution_ml_recommendations(fdr_id: int | None = None,
        session: AsyncSession = Depends(get_session), user=Depends(require_roles(Role.INSTITUTION))):
    if not user.institution_id:
        raise HTTPException(404, 'Institution not found')
    from app.services.ml_service import institution_recommendations
    return await institution_recommendations(session, user.institution_id, fdr_id)


@router.get('/registrations', response_model=list[AdminUserOut])
async def pending_institution_registrations(page: Pagination = Depends(pagination),
        session: AsyncSession = Depends(get_session), actor=Depends(require_roles(Role.AICTE_OFFICIAL))):
    return await user_admin_service.list_pending_registrations(session, Role.INSTITUTION.value, page)


@router.post('/registrations/{user_id}/decision', response_model=AdminUserOut)
async def decide_institution_registration(user_id: int, body: RegistrationDecisionRequest,
        session: AsyncSession = Depends(get_session), actor=Depends(require_roles(Role.AICTE_OFFICIAL))):
    return await user_admin_service.decide_registration(session, user_id,
        body.decision == 'approve', body.reason, actor)


@router.get("/{institution_id}")
async def get_institution(
    institution_id: int,
    session = Depends(get_session),
    user = Depends(get_current_user)
):
    # Return detail; institution users may only read their own
    if user.role == 'institution' and user.institution_id != institution_id:
        raise HTTPException(404, 'Institution not found')
    return await institution_service.get_institution(session, institution_id)


@router.get("/{institution_id}/fdrs")
async def institution_fdrs(
    institution_id: int,
    page: Pagination = Depends(pagination),
    session = Depends(get_session),
    user = Depends(get_current_user)
):
    # All FDRs for institution (institution-wise record maintenance)
    if user.role == 'institution' and user.institution_id != institution_id:
        raise HTTPException(404, 'Institution not found')
    return await institution_service.list_institution_fdrs(session, institution_id, page)
