"""RAG (Retrieval-Augmented Generation) API routes.

Provides document ingestion and semantic/hybrid search endpoints for
the Institutional AI Assistant and AICTE Command Center.
"""

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, ConfigDict, Field
from typing import Any, Dict, List, Optional

from app.core.database import get_session
from app.core.deps import get_current_user, require_roles
from app.models.user import User
from app.models.fdr import FDR
from app.services import rag_service
from app.services.rag_service import ingest_document, ingest_fdr_document, ingest_policy_document, hybrid_search, assemble_context

router = APIRouter()


# --- Schemas ---


class IngestDocumentRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    document_type: str = Field(..., description='Type of document (e.g., fdr_scan, policy, guideline)')
    source_type: str = Field(..., description='Source type (e.g., ocr_extraction, manual_entry, policy_document)')
    source_reference: str = Field(..., description='Unique reference identifier for the source')
    content: str = Field(..., description='Document text content to ingest')
    institution_id: Optional[int] = Field(None, description='Institution ID for institution-scoped documents')
    fdr_id: Optional[int] = Field(None, description='Associated FDR ID if applicable')
    document_version: Optional[int] = Field(None, description='Document version number')
    page_number: Optional[int] = Field(None, description='Page number in source document')
    section_name: Optional[str] = Field(None, description='Section name within document')


class IngestDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    document_type: str
    source_type: str
    source_reference: str
    institution_id: Optional[int]
    fdr_id: Optional[int]
    processing_status: str
    created_at: str


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    query_text: str = Field(..., description='Natural language search query')
    institution_id: Optional[int] = Field(None, description='Filter by institution')
    fdr_id: Optional[int] = Field(None, description='Filter by FDR')
    document_type: Optional[str] = Field(None, description='Filter by document type')
    source_type: Optional[str] = Field(None, description='Filter by source type')
    top_k: int = Field(5, ge=1, le=50, description='Maximum number of results')
    similarity_threshold: float = Field(0.3, ge=0.0, le=1.0, description='Minimum similarity score')


class SearchResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    chunk_id: int
    document_id: int
    content: str
    content_hash: str
    similarity: float
    source_type: str
    source_reference: str
    institution_id: Optional[int]
    fdr_id: Optional[int]
    page_number: Optional[int]
    section_name: Optional[str]
    char_start: Optional[int]
    char_end: Optional[int]
    embedding_model: str
    created_at: str


class SearchResponse(BaseModel):
    results: List[SearchResult]
    count: int
    query_text: str


class AssembleContextRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    query_text: str = Field(..., description='Natural language query')
    institution_id: Optional[int] = Field(None, description='Filter by institution')
    fdr_id: Optional[int] = Field(None, description='Filter by FDR')
    document_type: Optional[str] = Field(None, description='Filter by document type')
    source_type: Optional[str] = Field(None, description='Filter by source type')
    top_k: int = Field(5, ge=1, le=50, description='Maximum number of results')


class AssembleContextResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    context: str
    sources: List[dict]
    structured_data: dict
    search_results: List[SearchResult]


class IngestFDRRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    fdr_id: int = Field(..., description='FDR ID to ingest')
    document_type: str = Field('fdr_scan_ocr', description='Document type')
    source_type: str = Field('ocr_extraction', description='Source type')
    content: str = Field(..., description='OCR extracted text content')


class IngestPolicyRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    source_reference: str = Field(..., description='Policy document reference')
    content: str = Field(..., description='Policy document text content')
    document_type: str = Field('policy', description='Document type')
    document_version: Optional[int] = Field(None, description='Document version')


# --- Endpoints ---


@router.post('/ingest', response_model=IngestDocumentResponse)
async def ingest_document_endpoint(
    body: IngestDocumentRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
):
    """Ingest a document into the RAG system for semantic search.

    The document is chunked, embedded, and stored in pgvector for
    semantic retrieval. Access is scoped to the user's institution.
    """
    # Verify institution access
    if user.role == 'institution' and body.institution_id != user.institution_id:
        raise HTTPException(status_code=403, detail='Cannot ingest documents for another institution.')

    document = await ingest_document(
        session,
        document_type=body.document_type,
        source_type=body.source_type,
        source_reference=body.source_reference,
        content=body.content,
        institution_id=body.institution_id or (user.institution_id if user.role == 'institution' else None),
        fdr_id=body.fdr_id,
        document_version=body.document_version,
        page_number=body.page_number,
        section_name=body.section_name,
    )

    return IngestDocumentResponse(
        id=document.id,
        document_type=document.document_type,
        source_type=document.source_type,
        source_reference=document.source_reference,
        institution_id=document.institution_id,
        fdr_id=document.fdr_id,
        processing_status=document.processing_status,
        created_at=document.created_at.isoformat() if document.created_at else None,
    )


@router.post('/ingest/fdr', response_model=IngestDocumentResponse)
async def ingest_fdr_document_endpoint(
    body: IngestFDRRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
):
    """Ingest an existing FDR's OCR content into RAG.

    Verifies the FDR exists and is accessible to the caller before ingesting.
    """
    from app.models.fdr import FDR as FDRModel

    fdr = await session.get(FDRModel, body.fdr_id)
    if not fdr:
        raise HTTPException(status_code=404, detail='FDR not found.')

    if user.role == 'institution' and fdr.institution_id != user.institution_id:
        raise HTTPException(status_code=403, detail='Cannot ingest documents for another institution.')

    document = await ingest_fdr_document(
        session,
        fdr_id=body.fdr_id,
        institution_id=fdr.institution_id,
        content=body.content,
        document_type=body.document_type,
        source_type=body.source_type,
    )

    return IngestDocumentResponse(
        id=document.id,
        document_type=document.document_type,
        source_type=document.source_type,
        source_reference=document.source_reference,
        institution_id=document.institution_id,
        fdr_id=document.fdr_id,
        processing_status=document.processing_status,
        created_at=document.created_at.isoformat() if document.created_at else None,
    )


@router.post('/ingest/policy', response_model=IngestDocumentResponse)
async def ingest_policy_document_endpoint(
    body: IngestPolicyRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(require_roles('aicte_official', 'admin')),
):
    """Ingest an AICTE policy/compliance document into RAG.

    Only AICTE Officials and Super Admins can ingest policy documents.
    These are AICTE-wide (institution_id=None) so all officials can access them.
    """
    document = await ingest_policy_document(
        session,
        source_reference=body.source_reference,
        content=body.content,
        document_type=body.document_type,
        document_version=body.document_version,
    )

    return IngestDocumentResponse(
        id=document.id,
        document_type=document.document_type,
        source_type=document.source_type,
        source_reference=document.source_reference,
        institution_id=document.institution_id,
        fdr_id=document.fdr_id,
        processing_status=document.processing_status,
        created_at=document.created_at.isoformat() if document.created_at else None,
    )


@router.post('/search', response_model=SearchResponse)
async def search_documents(
    body: SearchRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
):
    """Hybrid semantic + keyword search over RAG documents.

    Results are filtered by the caller's institution scope. AICTE Officials
    and Admins can search across all institutions; Institution users only
    see their own institution's documents.
    """
    # Determine effective institution_id for scoping
    effective_institution_id = body.institution_id
    if user.role == 'institution':
        effective_institution_id = user.institution_id
    elif body.institution_id is not None and user.role not in ('aicte_official', 'admin'):
        raise HTTPException(status_code=403, detail='Cannot search another institution documents.')

    results = await hybrid_search(
        session,
        query_text=body.query_text,
        institution_id=effective_institution_id,
        fdr_id=body.fdr_id,
        document_type=body.document_type,
        source_type=body.source_type,
        top_k=body.top_k,
    )

    return SearchResponse(
        results=[SearchResult(**r) for r in results],
        count=len(results),
        query_text=body.query_text,
    )


@router.post('/context', response_model=AssembleContextResponse)
async def assemble_context_endpoint(
    body: AssembleContextRequest,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
):
    """Assemble RAG context for LLM consumption.

    Performs hybrid search and returns formatted context text with
    source citations, plus any structured database results (FDR details).
    """
    effective_institution_id = body.institution_id
    if user.role == 'institution':
        effective_institution_id = user.institution_id
    elif body.institution_id is not None and user.role not in ('aicte_official', 'admin'):
        raise HTTPException(status_code=403, detail='Cannot search another institution documents.')

    context = await assemble_context(
        session,
        query_text=body.query_text,
        institution_id=effective_institution_id,
        fdr_id=body.fdr_id,
        document_type=body.document_type,
        source_type=body.source_type,
        top_k=body.top_k,
    )

    return AssembleContextResponse(
        context=context['context'],
        sources=context['sources'],
        structured_data=context.get('structured_data', {}),
        search_results=[SearchResult(**r) for r in context.get('search_results', [])],
    )


@router.get('/search', response_model=SearchResponse)
async def search_documents_get(
    q: str,
    institution_id: Optional[int] = None,
    fdr_id: Optional[int] = None,
    document_type: Optional[str] = None,
    source_type: Optional[str] = None,
    top_k: int = 5,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
):
    """GET endpoint for search (convenience for simple queries)."""
    effective_institution_id = institution_id
    if user.role == 'institution':
        effective_institution_id = user.institution_id
    elif institution_id is not None and user.role not in ('aicte_official', 'admin'):
        raise HTTPException(status_code=403, detail='Cannot search another institution documents.')

    results = await hybrid_search(
        session,
        query_text=q,
        institution_id=effective_institution_id,
        fdr_id=fdr_id,
        document_type=document_type,
        source_type=source_type,
        top_k=top_k,
    )

    return SearchResponse(
        results=[SearchResult(**r) for r in results],
        count=len(results),
        query_text=q,
    )


@router.get('/documents', response_model=List[IngestDocumentResponse])
async def list_documents(
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
    document_type: Optional[str] = None,
    source_type: Optional[str] = None,
    fdr_id: Optional[int] = None,
):
    """List ingested documents for the caller's institution scope."""
    from app.models.rag_document import RAGDocument

    stmt = select(RAGDocument)
    if user.role == 'institution':
        stmt = stmt.where(RAGDocument.institution_id == user.institution_id)
    elif fdr_id is not None:
        stmt = stmt.where(RAGDocument.fdr_id == fdr_id)
    if document_type:
        stmt = stmt.where(RAGDocument.document_type == document_type)
    if source_type:
        stmt = stmt.where(RAGDocument.source_type == source_type)
    if fdr_id:
        stmt = stmt.where(RAGDocument.fdr_id == fdr_id)

    rows = (await session.scalars(stmt.limit(100))).all()
    return [
        IngestDocumentResponse(
            id=row.id,
            document_type=row.document_type,
            source_type=row.source_type,
            source_reference=row.source_reference,
            institution_id=row.institution_id,
            fdr_id=row.fdr_id,
            processing_status=row.processing_status,
            created_at=row.created_at.isoformat() if row.created_at else None,
        )
        for row in rows
    ]


@router.delete('/documents/{document_id}', status_code=204)
async def delete_document(
    document_id: int,
    session: AsyncSession = Depends(get_session),
    user=Depends(get_current_user),
):
    """Delete a RAG document and its chunks.

    Only the document owner (institution) or AICTE Official/Admin can delete.
    """
    from app.models.rag_document import RAGDocument

    document = await session.get(RAGDocument, document_id)
    if not document:
        raise HTTPException(status_code=404, detail='Document not found.')

    if user.role == 'institution' and document.institution_id != user.institution_id:
        raise HTTPException(status_code=403, detail='Cannot delete another institution document.')

    await session.delete(document)
    await session.commit()
    return None
