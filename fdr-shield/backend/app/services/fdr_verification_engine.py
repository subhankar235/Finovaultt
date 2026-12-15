"""Reusable, internal verification operations used by the durable FDR workflow.

These functions are domain services, not separate AI-callable command tools. The
command layer authorizes and resolves targets before starting a workflow; every
operation here consumes persisted FDR/document state and returns evidence for the
next deterministic workflow stage.
"""
from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import VerificationLevel
from app.integrations import storage_client
from app.integrations.upload_validation import UPLOAD_SIGNATURES
from app.models.discrepancy import Discrepancy
from app.models.document import Document
from app.models.fdr import FDR
from app.models.workflow import VerificationRun, WorkflowInstance
from app.schemas.verification import BankVerifyResponse, OcrResult
from app.services import (
    bank_verification_service, fraud_service, ocr_service, trust_score_service,
    validation_service,
)
from app.services.validation_service import make_extraction_result


async def get_fdr_context(
    session: AsyncSession, fdr_id: int, document_id: int | None = None,
) -> dict[str, Any]:
    """Load persisted case, document-version, history, and discrepancy context.

    Authorization is enforced by the command/API before creating the workflow;
    worker calls use the already-resolved database FDR ID, never model-provided IDs.
    """
    fdr = await session.get(FDR, fdr_id)
    if fdr is None:
        raise ValueError('FDR record no longer exists.')
    documents = list((await session.scalars(select(Document).where(
        Document.fdr_id == fdr_id, Document.doc_type == 'fdr_scan',
    ).order_by(Document.version_no.desc(), Document.id.desc()))).all())
    selected = await session.get(Document, document_id) if document_id else None
    if selected and (selected.fdr_id != fdr_id or selected.doc_type != 'fdr_scan'):
        raise ValueError('The workflow document does not belong to this FDR.')
    latest = selected or (documents[0] if documents else None)
    history = list((await session.scalars(select(VerificationRun).where(
        VerificationRun.fdr_id == fdr_id,
    ).order_by(VerificationRun.created_at.desc(), VerificationRun.id.desc()).limit(20))).all())
    discrepancies = list((await session.scalars(select(Discrepancy).where(
        Discrepancy.fdr_id == fdr_id, Discrepancy.resolved.is_(False),
    ).order_by(Discrepancy.id.desc()).limit(200))).all())
    workflow = await session.scalar(select(WorkflowInstance).where(
        WorkflowInstance.fdr_id == fdr_id,
    ).order_by(WorkflowInstance.execution_version.desc()).limit(1))
    return {
        'fdr': fdr,
        'institution_id': fdr.institution_id,
        'documents': documents,
        'latest_document': latest,
        'latest_document_version': latest.version_no if latest else None,
        'verification_history': history,
        'discrepancies': discrepancies,
        'workflow': workflow,
    }


async def retrieve_fdr_document(document: Document) -> dict[str, Any]:
    """Fetch and integrity-check the document before any extraction/OCR."""
    try:
        data = await asyncio.to_thread(storage_client.get, document.s3_key)
    except (TimeoutError, ConnectionError, OSError) as exc:
        raise ConnectionError('FDR document storage is temporarily unavailable.') from exc
    digest = verify_fdr_document_integrity(document, data)
    return {
        'document': document,
        'document_id': document.id,
        'version': document.version_no,
        'storage_reference': document.s3_key,
        'sha256': digest,
        'integrity_status': 'verified',
        'data': data,
    }


def verify_fdr_document_integrity(document: Document, data: bytes) -> str:
    """Validate stored bytes against upload MIME/signature and SHA-256 metadata."""
    signature = UPLOAD_SIGNATURES.get(document.content_type)
    if signature is None:
        raise ValueError('FDR document has an unsupported stored MIME type.')
    if not data.startswith(signature):
        raise ValueError('Stored FDR document signature does not match its MIME type.')
    digest = hashlib.sha256(data).hexdigest()
    if document.sha256 and digest.casefold() != document.sha256.casefold():
        raise ValueError('Stored FDR document failed its SHA-256 integrity check.')
    return digest


async def extract_fdr_document_data(
    fdr: FDR, document: Document, data: bytes,
) -> dict[str, Any]:
    """Use the configured extractor and retain field/source evidence."""
    extracted = await ocr_service.extract_fdr_fields(
        data, document.content_type, raise_errors=True,
    )
    spans = await ocr_service.extract_source_spans(
        data, document.content_type,
        extracted.model_dump(mode='json', exclude={'confidence'}),
    )
    settings = __import__('app.core.config', fromlist=['get_settings']).get_settings()
    engine_version = (
        settings.ollama_model if settings.ocr_engine == 'ollama_vision'
        else settings.ocr_engine
    )
    extraction = make_extraction_result(
        fdr, document, extracted, engine_version, source_spans=spans,
    )
    return {'extracted': extracted, 'source_spans': spans, 'extraction': extraction}


async def validate_fdr_data(
    session: AsyncSession, fdr: FDR, extraction: Any,
) -> Any:
    """Run deterministic schema/business validation; model output cannot override it."""
    policy, policy_version = await validation_service.current_validation_policy(session)
    return await validation_service.validate_fdr(
        session, fdr, extraction, policy=policy, policy_version=policy_version,
    )


async def detect_fdr_discrepancies(
    fdr: FDR, extracted: OcrResult, bank: BankVerifyResponse | None,
) -> list:
    """Compare declared, extracted, and only actually returned bank evidence."""
    return await fraud_service.compare_records(fdr.declared_data or {}, extracted, bank)


async def verify_fdr_with_bank(fdr: FDR) -> BankVerifyResponse:
    """Use only the configured authorized adapter (the current one is demo-only)."""
    return await bank_verification_service.verify_with_bank(
        fdr.bank_name, fdr.fdr_number, (fdr.declared_data or {}).get('holder', ''),
    )


def evaluate_fdr_verification(
    validation: Any, discrepancies: list, bank: BankVerifyResponse,
) -> dict[str, Any]:
    """Return evidence-backed routing advice, never an automatic official approval."""
    reasons = []
    if not validation.passed:
        reasons.append('deterministic_validation_failed')
    if any(item.severity == 'high' for item in discrepancies):
        reasons.append('high_severity_discrepancy')
    if bank.verification_status in {'gateway_unavailable', 'unsupported_bank'}:
        reasons.append('bank_verification_unavailable')
    # The available adapter is a demo fixture. Even a match is not real-bank
    # evidence or an official decision, so this engine never outputs VERIFIED.
    reasons.append('official_review_required')
    return {
        'outcome': 'MANUAL_REVIEW_REQUIRED',
        'reasons': list(dict.fromkeys(reasons)),
        'bank_status': bank.verification_status,
        'verification_level': (
            VerificationLevel.MOCK_VERIFIED.value if bank.found
            else VerificationLevel.EXTRACTED.value
        ),
    }


async def save_fdr_verification_result(
    session: AsyncSession,
    *,
    fdr: FDR,
    document: Document,
    extracted: OcrResult,
    bank: BankVerifyResponse,
    discrepancies: list,
    validation: Any,
    workflow_id: int,
    attempt: int,
) -> VerificationRun:
    """Persist immutable attempt evidence and update current discrepancy projection."""
    workflow = await session.get(WorkflowInstance, workflow_id)
    if workflow is None:
        raise ValueError('Workflow no longer exists for verification persistence.')
    idempotency_key = (
        f'workflow:{workflow_id}:execution:{workflow.execution_version}:verification_result'
    )
    existing = await session.scalar(select(VerificationRun).where(
        VerificationRun.idempotency_key == idempotency_key,
    ))
    if existing is not None:
        return existing
    fdr.bank_data = bank.model_dump(mode='json')
    if bank.found:
        fdr.verification_level = VerificationLevel.MOCK_VERIFIED.value
    await fraud_service.persist_discrepancies(
        session, fdr.id, discrepancies, validation.discrepancies,
    )
    await trust_score_service.apply_badge(
        session, fdr.id, persist_workflow_event=False,
    )
    settings = __import__('app.core.config', fromlist=['get_settings']).get_settings()
    source = (
        'mock_bank_gateway'
        if bank.verification_status in {'matched', 'no_match'}
        else 'mock_bank_unavailable'
    )
    run = VerificationRun(
        fdr_id=fdr.id,
        document_id=document.id,
        extraction_engine=settings.ocr_engine,
        engine_version=(
            settings.ollama_model if settings.ocr_engine == 'ollama_vision'
            else settings.ocr_engine
        ),
        source=source,
        verification_level=(
            VerificationLevel.MOCK_VERIFIED.value if bank.found
            else VerificationLevel.EXTRACTED.value
        ),
        idempotency_key=idempotency_key,
        declared_snapshot=fdr.declared_data or {},
        extracted_fields=extracted.model_dump(mode='json'),
        bank_result=bank.model_dump(mode='json'),
        discrepancies=[
            item.model_dump(mode='json') for item in discrepancies
        ] + [
            item.model_dump(mode='json') for item in validation.discrepancies
        ],
        confidence=float(extracted.confidence),
    )
    session.add(run)
    await session.flush()
    return run
