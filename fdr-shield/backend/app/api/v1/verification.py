"""Manual triggers & results for OCR / bank verification (USP 1 & 3)."""

from fastapi import APIRouter, Depends, Query, Header
from app.core.database import get_session
from app.core.deps import get_current_user, require_roles
from app.core.deps import pagination, Pagination
from app.core.config import get_settings
from app.services import verification_service
from app.services.fdr_service import get_fdr
from app.services.outbox_service import kick_dispatcher
from app.services.workflow_state_service import resume_or_start_execution

router = APIRouter()


@router.post("/{fdr_id}/run")
async def run_verification(fdr_id: int, reason: str = Query('AICTE Official requested a verification reprocess.', min_length=4, max_length=1000),
                           idempotency_key: str = Header(...,alias='Idempotency-Key',min_length=8,max_length=255),
                           session=Depends(get_session), user=Depends(require_roles('aicte_official'))):
    # Stale/idle active workflows resume in place; otherwise a new durable
    # execution version starts and prior node history stays immutable.
    fdr = await get_fdr(session, fdr_id)
    eager = get_settings().celery_task_always_eager
    instance, resumed = await resume_or_start_execution(
        session, fdr, user.id, reason, idempotency_key,
        allow_live_lease_takeover=eager,
    )
    from app.services.local_execution_service import run_inline_workflow_if_enabled
    ran_inline = await run_inline_workflow_if_enabled(
        session, fdr_id, resume_active=resumed and eager,
    )
    if ran_inline:
        await session.refresh(instance)
    else:
        await session.commit()
        await kick_dispatcher()
    return {'queued': not ran_inline, 'workflow_id': instance.id,
            'execution_version': instance.execution_version,
            'execution_state': instance.execution_state, 'resumed': resumed}


@router.get("/{fdr_id}/report")
async def get_report(fdr_id: int, session=Depends(get_session), user=Depends(get_current_user)):
    # Return VerificationReport (ocr, bank, discrepancies, trust badge)
    scope=user.institution_id if user.role=='institution' else None
    return await verification_service.get_report(session,fdr_id,scope,
        include_review_assessment=user.role in {'aicte_official', 'admin'})


@router.post("/discrepancies/{discrepancy_id}/resolve")
async def resolve_discrepancy(discrepancy_id: int, remarks: str, session=Depends(get_session), user=Depends(require_roles('aicte_official'))):
    # Mark resolved, recompute badge, audit
    return await verification_service.resolve_discrepancy(session,discrepancy_id,remarks,user.id,getattr(user,'email',''))


@router.get("/discrepancies")
async def list_discrepancies(resolved: bool = False, real_only: bool = False,
        page: Pagination = Depends(pagination), session=Depends(get_session), user=Depends(require_roles('aicte_official','admin'))):
    # Discrepancy Alert Board data
    return await verification_service.list_discrepancies(session,resolved,page,real_only)
