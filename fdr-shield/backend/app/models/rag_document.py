"""RAG document chunk models for retrieval-augmented generation.

Stores document metadata and chunked text with vector embeddings for
semantic search across FDR records, verification reports, and policy
documents. Multi-tenant by institution_id for AICTE-wide and
institution-scoped access.
"""

from datetime import datetime, timezone
from typing import Any, List, Optional

import sqlalchemy as sa
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    Index,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSON as PGJSON
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class RAGDocument(Base):
    """Metadata for an ingested document used in RAG retrieval.

    One document can have many chunks (RAGDocumentChunk). Documents are
    scoped either to a specific institution (institution-specific scans,
    OCR results) or AICTE-wide (compliance policies, guidelines).
    """

    __tablename__ = 'rag_documents'
    __table_args__ = (
        Index('ix_rag_documents_institution', 'institution_id'),
        Index('ix_rag_documents_fdr', 'fdr_id'),
        Index('ix_rag_documents_processing', 'processing_status'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    institution_id: Mapped[int | None] = mapped_column(
        ForeignKey('institutions.id', ondelete='CASCADE'),
        nullable=True,
        index=True,
    )
    fdr_id: Mapped[int | None] = mapped_column(
        ForeignKey('fdrs.id', ondelete='CASCADE'),
        nullable=True,
        index=True,
    )
    document_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)
    embedding_version: Mapped[str] = mapped_column(String(100), nullable=False)
    processing_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='pending'
    )
    access_scope: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default='institution'
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )

    chunks: Mapped[List['RAGDocumentChunk']] = relationship(
        'RAGDocumentChunk',
        back_populates='document',
        cascade='all, delete-orphan',
    )


class RAGDocumentChunk(Base):
    """One chunk of a document with its vector embedding.

    Stored with pgvector for semantic similarity search. Each chunk
    carries metadata linking it back to its source document and FDR.
    """

    __tablename__ = 'rag_chunks'
    __table_args__ = (
        UniqueConstraint('document_id', 'chunk_index',
                         name='uq_rag_chunks_document_chunk'),
        Index('ix_rag_chunks_document', 'document_id'),
        # HNSW index is created via raw SQL in migration 0037_rag_vector_search
        # because this SQLAlchemy version doesn't support postgresql_opclass
        # in Index()
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey('rag_documents.id', ondelete='CASCADE'),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Preserved legacy MiniLM vector; new ingestion leaves this empty.
    legacy_embedding: Mapped[Any | None] = mapped_column(
        'embedding', Vector(384), nullable=True
    )
    # New Gemini vectors live beside the legacy 384-dimension `embedding`
    # column until documents are explicitly re-indexed.
    embedding: Mapped[Any | None] = mapped_column(
        'embedding_gemini', Vector(768), nullable=True
    )
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    char_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )

    document: Mapped['RAGDocument'] = relationship(
        'RAGDocument', back_populates='chunks'
    )


__all__ = ['RAGDocument', 'RAGDocumentChunk']
