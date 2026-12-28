"""RAG (Retrieval-Augmented Generation) service.

Provides document ingestion, semantic retrieval, hybrid search, and
context assembly for the AICTE FDR Management Portal. All operations are
tenant-scoped by institution_id for multi-tenant security.

Architecture:
- Documents are ingested, chunked, embedded, and stored in pgvector
- Retrieval combines semantic (vector) + keyword (full-text) search
- Results are filtered by institution/role before returning to the LLM
- Citations point back to source documents and FDR records
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, or_, select, text, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.enums import Role
from app.models.fdr import FDR
from app.models.rag_document import RAGDocument, RAGDocumentChunk
from app.services.embedding_service import embed_documents, embed_query

logger = logging.getLogger(__name__)

# Default chunking parameters
DEFAULT_CHUNK_SIZE = 512
DEFAULT_CHUNK_OVERLAP = 50
DEFAULT_TOP_K = 5
DEFAULT_HYBRID_TOP_K = 10
MAX_CONTEXT_CHARS = 8000


def _chunk_text(
    text: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> List[str]:
    """Split text into overlapping chunks.

    Attempts to split on sentence boundaries first, then falls back to
    character-based splitting. Preserves sentence boundaries where possible
    to keep context coherent.
    """
    if not text:
        return []

    # Normalize whitespace
    text = re.sub(r'\s+', ' ', text).strip()
    if not text:
        return []

    # Split into sentences first
    sentence_endings = re.compile(r'(?<=[.!?])\s+')
    sentences = sentence_endings.split(text)

    chunks: List[str] = []
    current_chunk = ""

    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue

        # If adding this sentence would exceed chunk_size, save current chunk
        if current_chunk and len(current_chunk) + len(sentence) + 1 > chunk_size:
            chunks.append(current_chunk)
            # Start new chunk with overlap
            overlap = current_chunk[-chunk_overlap:] if chunk_overlap > 0 else ""
            current_chunk = overlap + " " + sentence if overlap else sentence
        else:
            current_chunk = current_chunk + " " + sentence if current_chunk else sentence

    # Don't forget the last chunk
    if current_chunk:
        chunks.append(current_chunk)

    return chunks


async def _embed_chunks(chunks: List[str]) -> List[List[float]]:
    """Embed a list of text chunks."""
    return await embed_documents(chunks)


async def _store_chunks(
    session: AsyncSession,
    document: RAGDocument,
    chunks: List[str],
    embeddings: List[List[float]],
) -> None:
    """Store chunk embeddings in the database."""
    for idx, (chunk_text_val, embedding) in enumerate(zip(chunks, embeddings)):
        content_hash = hashlib.sha256(chunk_text_val.encode('utf-8')).hexdigest()
        chunk = RAGDocumentChunk(
            document_id=document.id,
            chunk_index=idx,
            content=chunk_text_val,
            content_hash=content_hash,
            embedding=embedding,
            embedding_model=document.embedding_model,
        )
        session.add(chunk)


async def ingest_document(
    session: AsyncSession,
    *,
    document_type: str,
    source_type: str,
    source_reference: str,
    content: str,
    institution_id: Optional[int] = None,
    fdr_id: Optional[int] = None,
    document_version: Optional[int] = None,
    page_number: Optional[int] = None,
    section_name: Optional[str] = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
    access_scope: Optional[str] = None,
) -> RAGDocument:
    """Ingest a document into the RAG system.

    Steps:
    1. Compute content hash for deduplication
    2. Chunk the text
    3. Embed each chunk
    4. Store document and chunks in PostgreSQL with pgvector
    """
    content_hash = hashlib.sha256(content.encode('utf-8')).hexdigest()

    # Check if an equivalent document already exists within the same tenant
    # and source scope. Deduplication must never return another institution's
    # document (or collapse two institutions' identical scans into one row).
    existing_stmt = select(RAGDocument).where(
        RAGDocument.content_hash == content_hash,
        RAGDocument.document_type == document_type,
        RAGDocument.source_type == source_type,
    )
    if institution_id is None:
        existing_stmt = existing_stmt.where(RAGDocument.institution_id.is_(None))
    else:
        existing_stmt = existing_stmt.where(
            RAGDocument.institution_id == institution_id,
        )
    if fdr_id is None:
        existing_stmt = existing_stmt.where(RAGDocument.fdr_id.is_(None))
    else:
        existing_stmt = existing_stmt.where(RAGDocument.fdr_id == fdr_id)
    existing = await session.scalar(existing_stmt)
    if existing:
        logger.info(
            'Document with content_hash %s already exists (id=%d)',
            content_hash,
            existing.id,
        )
        return existing

    settings = get_settings()
    embedding_model = settings.embedding_model

    document = RAGDocument(
        document_type=document_type,
        source_type=source_type,
        source_reference=source_reference,
        institution_id=institution_id,
        fdr_id=fdr_id,
        document_version=document_version,
        page_number=page_number,
        section_name=section_name,
        content_hash=content_hash,
        embedding_model=embedding_model,
        embedding_version=f'{settings.embedding_model}-{settings.embedding_dimensions}',
        processing_status='processing',
        access_scope=access_scope or ('institution' if institution_id else 'aicte'),
    )
    session.add(document)
    await session.flush()

    # Chunk and embed
    chunks = _chunk_text(content, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    if not chunks:
        document.processing_status = 'completed'
        await session.commit()
        return document

    embeddings = await embed_documents(chunks)
    await _store_chunks(session, document, chunks, embeddings)

    document.processing_status = 'completed'
    await session.commit()
    await session.refresh(document)

    logger.info(
        'Ingested document %s (%s chunks, %d embeddings)',
        document.id,
        len(chunks),
        len(embeddings),
    )
    return document


async def semantic_search(
    session: AsyncSession,
    *,
    query_text: str,
    institution_id: Optional[int] = None,
    fdr_id: Optional[int] = None,
    document_type: Optional[str] = None,
    source_type: Optional[str] = None,
    top_k: int = DEFAULT_TOP_K,
    similarity_threshold: float = 0.3,
) -> List[dict]:
    """Semantic vector search using pgvector.

    Returns chunks ranked by cosine similarity, filtered by tenant scope.
    """
    query_embedding = await embed_query(query_text)

    # Build base query
    stmt = (
        select(
            RAGDocumentChunk,
            RAGDocument,
            RAGDocumentChunk.embedding.cosine_distance(query_embedding).label('distance'),
        )
        .join(RAGDocument, RAGDocument.id == RAGDocumentChunk.document_id)
        .where(RAGDocument.processing_status == 'completed')
        .where(RAGDocumentChunk.embedding.is_not(None))
    )

    # Apply tenant isolation. Institution callers see their own documents plus
    # AICTE-wide policy documents (institution_id NULL, access_scope aicte).
    # Callers without an institution only see AICTE-wide documents.
    if institution_id is not None:
        stmt = stmt.where(or_(
            RAGDocument.institution_id == institution_id,
            and_(
                RAGDocument.institution_id.is_(None),
                RAGDocument.access_scope == 'aicte',
            ),
        ))
    else:
        stmt = stmt.where(
            RAGDocument.institution_id.is_(None),
            RAGDocument.access_scope == 'aicte',
        )
    if fdr_id is not None:
        stmt = stmt.where(RAGDocument.fdr_id == fdr_id)

    if document_type:
        stmt = stmt.where(RAGDocument.document_type == document_type)
    if source_type:
        stmt = stmt.where(RAGDocument.source_type == source_type)

    # Order by similarity and limit
    stmt = stmt.order_by(RAGDocumentChunk.embedding.cosine_distance(query_embedding)).limit(top_k)

    rows = (await session.execute(stmt)).all()

    results = []
    for chunk, document, distance in rows:
        similarity = 1.0 - float(distance) if distance is not None else 0.0
        if similarity < similarity_threshold:
            continue
        results.append({
            'chunk_id': chunk.id,
            'document_id': document.id,
            'content': chunk.content,
            'content_hash': chunk.content_hash,
            'similarity': round(similarity, 4),
            'source_type': document.source_type,
            'source_reference': document.source_reference,
            'institution_id': document.institution_id,
            'fdr_id': document.fdr_id,
            'page_number': chunk.page_number,
            'section_name': chunk.section_name,
            'char_start': chunk.char_start,
            'char_end': chunk.char_end,
            'embedding_model': document.embedding_model,
            'created_at': document.created_at.isoformat() if document.created_at else None,
        })

    return results


async def keyword_search(
    session: AsyncSession,
    *,
    query_text: str,
    institution_id: Optional[int] = None,
    fdr_id: Optional[int] = None,
    document_type: Optional[str] = None,
    source_type: Optional[str] = None,
    top_k: int = DEFAULT_TOP_K,
) -> List[dict]:
    """Keyword (full-text) search using PostgreSQL to_tsvector.

    Good for exact matches on FDR numbers, institution names, and
    technical terms that may not match well semantically.
    """
    # Convert query to tsquery format using only safe alphanumeric tokens.
    # OR semantics improve recall for natural-language questions while
    # ts_rank_cd still ranks chunks matching more terms higher.
    query_words = [w for w in re.findall(r'[A-Za-z0-9]+', query_text.lower()) if len(w) > 1]
    if not query_words:
        return []

    # Deduplicate while preserving order and bound query size.
    seen: set[str] = set()
    unique_words = []
    for word in query_words:
        if word not in seen:
            seen.add(word)
            unique_words.append(word)
    unique_words = unique_words[:16]
    tsquery = ' | '.join(unique_words)

    stmt = (
        select(
            RAGDocumentChunk,
            RAGDocument,
            func.ts_rank_cd(
                func.to_tsvector('english', RAGDocumentChunk.content),
                func.to_tsquery('english', tsquery),
            ).label('rank'),
        )
        .join(RAGDocument, RAGDocument.id == RAGDocumentChunk.document_id)
        .where(RAGDocument.processing_status == 'completed')
        .where(func.to_tsvector('english', RAGDocumentChunk.content).op('@@')(func.to_tsquery('english', tsquery)))
    )

    # Apply the same tenant isolation as semantic_search.
    if institution_id is not None:
        stmt = stmt.where(or_(
            RAGDocument.institution_id == institution_id,
            and_(
                RAGDocument.institution_id.is_(None),
                RAGDocument.access_scope == 'aicte',
            ),
        ))
    else:
        stmt = stmt.where(
            RAGDocument.institution_id.is_(None),
            RAGDocument.access_scope == 'aicte',
        )
    if fdr_id is not None:
        stmt = stmt.where(RAGDocument.fdr_id == fdr_id)

    if document_type:
        stmt = stmt.where(RAGDocument.document_type == document_type)
    if source_type:
        stmt = stmt.where(RAGDocument.source_type == source_type)

    stmt = stmt.order_by(func.ts_rank_cd(
        func.to_tsvector('english', RAGDocumentChunk.content),
        func.to_tsquery('english', tsquery),
    ).desc()).limit(top_k)

    rows = (await session.execute(stmt)).all()

    results = []
    for chunk, document, rank in rows:
        results.append({
            'chunk_id': chunk.id,
            'document_id': document.id,
            'content': chunk.content,
            'content_hash': chunk.content_hash,
            'similarity': round(float(rank), 4),
            'source_type': document.source_type,
            'source_reference': document.source_reference,
            'institution_id': document.institution_id,
            'fdr_id': document.fdr_id,
            'page_number': chunk.page_number,
            'section_name': chunk.section_name,
            'char_start': chunk.char_start,
            'char_end': chunk.char_end,
            'embedding_model': document.embedding_model,
            'created_at': document.created_at.isoformat() if document.created_at else None,
        })

    return results


async def hybrid_search(
    session: AsyncSession,
    *,
    query_text: str,
    institution_id: Optional[int] = None,
    fdr_id: Optional[int] = None,
    document_type: Optional[str] = None,
    source_type: Optional[str] = None,
    top_k: int = DEFAULT_TOP_K,
    semantic_weight: float = 0.7,
    keyword_weight: float = 0.3,
) -> List[dict]:
    """Hybrid search combining semantic and keyword search.

    Uses Reciprocal Rank Fusion (RRF) to combine results from both
    search methods, then re-ranks by combined score.
    """
    try:
        semantic_results = await semantic_search(
            session,
            query_text=query_text,
            institution_id=institution_id,
            fdr_id=fdr_id,
            document_type=document_type,
            source_type=source_type,
            top_k=top_k * 2,  # Get more for fusion
        )
    except Exception as exc:
        # The embedding provider can be down or rate-limited; keyword search
        # still works without vectors, so keep retrieval usable.
        logger.warning(
            'Semantic search unavailable (%s); using keyword search only.',
            type(exc).__name__,
        )
        semantic_results = []
    keyword_results = await keyword_search(
        session,
        query_text=query_text,
        institution_id=institution_id,
        fdr_id=fdr_id,
        document_type=document_type,
        source_type=source_type,
        top_k=top_k * 2,
    )

    # RRF fusion
    rrf_results: Dict[str, dict] = {}
    k = 60  # RRF constant

    for rank, result in enumerate(semantic_results):
        chunk_id = result['chunk_id']
        score = semantic_weight / (k + rank + 1)
        if chunk_id not in rrf_results:
            rrf_results[chunk_id] = {**result, '_rrf_score': 0.0, '_sources': set()}
        rrf_results[chunk_id]['_rrf_score'] += score
        rrf_results[chunk_id]['_sources'].add('semantic')

    for rank, result in enumerate(keyword_results):
        chunk_id = result['chunk_id']
        score = keyword_weight / (k + rank + 1)
        if chunk_id not in rrf_results:
            rrf_results[chunk_id] = {**result, '_rrf_score': 0.0, '_sources': set()}
        rrf_results[chunk_id]['_rrf_score'] += score
        rrf_results[chunk_id]['_sources'].add('keyword')

    # Sort by combined score
    sorted_results = sorted(rrf_results.values(), key=lambda r: r['_rrf_score'], reverse=True)

    # Clean up internal fields
    final_results = []
    for result in sorted_results[:top_k]:
        result.pop('_rrf_score', None)
        result.pop('_sources', None)
        result['retrieval_method'] = 'hybrid'
        final_results.append(result)

    return final_results


def rerank_results(
    results: List[dict],
    query_text: str,
    *,
    top_k: Optional[int] = None,
) -> List[dict]:
    """Deterministically rerank retrieved chunks using similarity + lexical overlap.

    Preserves tenant filtering (input results are already tenant-scoped) and
    returns a stable ordering with the original similarity retained.
    """
    if not results:
        return []
    query_terms = {
        term for term in re.findall(r'[a-z0-9]+', (query_text or '').lower())
        if len(term) > 2
    }
    scored: List[tuple[float, int, dict]] = []
    for index, result in enumerate(results):
        content = str(result.get('content') or '').lower()
        content_terms = set(re.findall(r'[a-z0-9]+', content))
        overlap = (
            len(query_terms & content_terms) / len(query_terms)
            if query_terms else 0.0
        )
        try:
            similarity = float(result.get('similarity', 0.0) or 0.0)
        except (TypeError, ValueError):
            similarity = 0.0
        # Keep the original similarity dominant; lexical overlap breaks ties
        # and slightly boosts chunks that explicitly cover the query terms.
        combined = similarity + (0.05 * overlap)
        enriched = {
            **result,
            'rerank_score': round(combined, 4),
            'lexical_overlap': round(overlap, 4),
        }
        scored.append((combined, -index, enriched))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    ranked = [item[2] for item in scored]
    if top_k is not None:
        ranked = ranked[:max(1, int(top_k))]
    return ranked


async def assemble_context(
    session: AsyncSession,
    *,
    query_text: str,
    institution_id: Optional[int] = None,
    fdr_id: Optional[int] = None,
    document_type: Optional[str] = None,
    source_type: Optional[str] = None,
    top_k: int = DEFAULT_TOP_K,
) -> dict:
    """Assemble context for LLM consumption.

    Performs hybrid search and returns structured context with citations.
    Also fetches any structured database results (FDR details) for
    complementary structured data.

    Returns:
        dict with 'context' (formatted text), 'sources' (list of source
        dicts), and 'structured_data' (any structured query results).
    """
    # Perform hybrid search
    results = await hybrid_search(
        session,
        query_text=query_text,
        institution_id=institution_id,
        fdr_id=fdr_id,
        document_type=document_type,
        source_type=source_type,
        top_k=top_k,
    )
    results = rerank_results(results, query_text, top_k=top_k)

    if not results:
        return {
            'context': '',
            'sources': [],
            'structured_data': {},
            'search_results': [],
        }

    # Build context text with citations
    context_parts = []
    sources = []

    for i, result in enumerate(results):
        citation_id = f'[{i+1}]'
        context_parts.append(
            f'{citation_id} {result["content"]}'
        )
        sources.append({
            'citation_id': citation_id,
            'source_type': result.get('source_type', 'unknown'),
            'source_reference': result.get('source_reference', ''),
            'fdr_id': result.get('fdr_id'),
            'page_number': result.get('page_number'),
            'section_name': result.get('section_name'),
            'similarity': result.get('similarity', 0.0),
        })

    context_text = '\n\n'.join(context_parts)

    # Truncate if too long
    if len(context_text) > MAX_CONTEXT_CHARS:
        context_text = context_text[:MAX_CONTEXT_CHARS] + '...'

    # Also fetch any FDR details if fdr_id is provided
    structured_data = {}
    if fdr_id:
        fdr = await session.get(FDR, fdr_id)
        if fdr:
            structured_data = {
                'fdr_number': fdr.fdr_number,
                'bank_name': fdr.bank_name,
                'amount': float(fdr.amount) if fdr.amount else None,
                'issue_date': fdr.issue_date.isoformat() if fdr.issue_date else None,
                'maturity_date': fdr.maturity_date.isoformat() if fdr.maturity_date else None,
                'status': fdr.status,
                'trust_badge': fdr.trust_badge,
                'verification_level': fdr.verification_level,
                'lifecycle_state': fdr.lifecycle_state,
            }

    return {
        'context': context_text,
        'sources': sources,
        'structured_data': structured_data,
        'search_results': results,
    }


async def ingest_fdr_document(
    session: AsyncSession,
    fdr_id: int,
    institution_id: int,
    content: str,
    document_type: str = 'fdr_scan_ocr',
    source_type: str = 'ocr_extraction',
) -> RAGDocument:
    """Convenience function to ingest an FDR document into RAG."""
    return await ingest_document(
        session,
        document_type=document_type,
        source_type=source_type,
        source_reference=f'fdr:{fdr_id}',
        content=content,
        institution_id=institution_id,
        fdr_id=fdr_id,
    )


async def ingest_policy_document(
    session: AsyncSession,
    *,
    source_reference: str,
    content: str,
    document_type: str = 'policy',
    document_version: Optional[int] = None,
) -> RAGDocument:
    """Ingest an AICTE policy/compliance document (AICTE-wide scope)."""
    return await ingest_document(
        session,
        document_type=document_type,
        source_type='policy',
        source_reference=source_reference,
        content=content,
        institution_id=None,  # AICTE-wide
        document_version=document_version,
        access_scope='aicte',
    )


def build_fdr_ocr_text(ocr_data: Optional[Dict[str, Any]]) -> str:
    """Render structured OCR fields of an FDR scan as readable RAG text."""
    if not isinstance(ocr_data, dict):
        return ''
    labels = (
        ('fdr_number', 'FDR number'),
        ('bank_name', 'Bank'),
        ('branch', 'Branch'),
        ('holder_name', 'Holder'),
        ('amount', 'Amount'),
        ('issue_date', 'Issue date'),
        ('maturity_date', 'Maturity date'),
        ('document_format', 'Document format'),
        ('format_reason', 'Format note'),
    )
    parts: List[str] = []
    for key, label in labels:
        value = ocr_data.get(key)
        if value is None or str(value).strip() == '':
            continue
        parts.append(f'{label}: {value}')
    return '. '.join(parts)


async def ingest_fdr_ocr_data(
    session: AsyncSession,
    *,
    fdr_id: int,
    institution_id: Optional[int],
    ocr_data: Optional[Dict[str, Any]],
) -> Optional[RAGDocument]:
    """Ingest one FDR's OCR field text into RAG.

    Returns ``None`` when there is no usable text or no tenant to scope it to.
    Re-ingesting the same content is deduplicated by ``ingest_document``.
    """
    if institution_id is None:
        return None
    content = build_fdr_ocr_text(ocr_data)
    if not content:
        return None
    return await ingest_fdr_document(
        session,
        fdr_id=fdr_id,
        institution_id=int(institution_id),
        content=content,
    )
