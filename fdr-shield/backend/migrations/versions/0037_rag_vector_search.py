"""Add pgvector extension and RAG document chunk tables for retrieval-augmented generation.

Creates:
- pgvector extension for vector similarity search
- rag_documents table - metadata for ingested documents
- rag_chunks table - chunked text with vector embeddings for semantic search

All tables are tenant-scoped (institution-scoped for institutional documents,
AICTE-wide for compliance/policy documents). Migration is idempotent where
practical and does not touch existing production data.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from pgvector.sqlalchemy import Vector

revision = '0037_rag_vector_search'
down_revision = '0036_renewal_alerts_notifications'
branch_labels = None
depends_on = None


def _indexes_exist(table_name: str) -> set:
    conn = op.get_bind()
    inspector = inspect(conn)
    try:
        return {idx['name'] for idx in inspector.get_indexes(table_name)}
    except Exception:
        return set()


def _tables_exist() -> set:
    conn = op.get_bind()
    inspector = inspect(conn)
    try:
        return set(inspector.get_table_names())
    except Exception:
        return set()


def _columns_exist(table_name: str) -> set:
    conn = op.get_bind()
    inspector = inspect(conn)
    try:
        return {column['name'] for column in inspector.get_columns(table_name)}
    except Exception:
        return set()


def upgrade() -> None:
    conn = op.get_bind()

    # Enable pgvector extension (PostgreSQL must have pgvector installed)
    op.execute('CREATE EXTENSION IF NOT EXISTS vector')

    existing_tables = _tables_exist()

    # --- rag_documents: metadata for ingested documents ---
    if 'rag_documents' not in existing_tables:
        op.create_table(
            'rag_documents',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('document_type', sa.String(length=64), nullable=False),
            sa.Column('source_type', sa.String(length=64), nullable=False),
            sa.Column('source_reference', sa.String(length=255), nullable=False),
            sa.Column('institution_id', sa.Integer(), nullable=True),
            sa.Column('fdr_id', sa.Integer(), nullable=True),
            sa.Column('document_version', sa.Integer(), nullable=True),
            sa.Column('page_number', sa.Integer(), nullable=True),
            sa.Column('section_name', sa.String(length=255), nullable=True),
            sa.Column('content_hash', sa.String(length=64), nullable=True),
            sa.Column('embedding_model', sa.String(length=100), nullable=False),
            sa.Column('embedding_version', sa.String(length=100), nullable=False),
            sa.Column('processing_status', sa.String(length=32), nullable=False,
                      server_default='pending'),
            sa.Column('access_scope', sa.String(length=32), nullable=False,
                      server_default='institution'),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False,
                      onupdate=sa.func.now()),
            sa.ForeignKeyConstraint(['institution_id'], ['institutions.id'],
                                    ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['fdr_id'], ['fdrs.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_rag_documents_institution', 'rag_documents', ['institution_id'])
        op.create_index('ix_rag_documents_fdr', 'rag_documents', ['fdr_id'])
        op.create_index('ix_rag_documents_processing', 'rag_documents',
                        ['processing_status'])

    # --- rag_chunks: chunked text with vector embeddings ---
    if 'rag_chunks' not in existing_tables:
        op.create_table(
            'rag_chunks',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('document_id', sa.Integer(), nullable=False),
            sa.Column('chunk_index', sa.Integer(), nullable=False),
            sa.Column('content', sa.Text(), nullable=False),
            sa.Column('content_hash', sa.String(length=64), nullable=False),
            sa.Column('embedding', Vector(384), nullable=False),
            sa.Column('embedding_model', sa.String(length=100), nullable=False),
            sa.Column('page_number', sa.Integer(), nullable=True),
            sa.Column('section_name', sa.String(length=255), nullable=True),
            sa.Column('char_start', sa.Integer(), nullable=True),
            sa.Column('char_end', sa.Integer(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(['document_id'], ['rag_documents.id'],
                                    ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('document_id', 'chunk_index',
                                name='uq_rag_chunks_document_chunk'),
        )
        op.create_index('ix_rag_chunks_document', 'rag_chunks', ['document_id'])
        # Create HNSW index using raw SQL (pgvector integration)
        op.execute(
            "CREATE INDEX ix_rag_chunks_embedding ON rag_chunks "
            "USING hnsw (embedding vector_cosine_ops) "
            "WITH (m = 16, ef_construction = 64)"
        )

    # --- indexes on existing tables ---
    document_idx = _indexes_exist('documents')
    document_columns = _columns_exist('documents')
    if 'institution_id' in document_columns and 'ix_documents_institution_id' not in document_idx:
        op.create_index('ix_documents_institution_id', 'documents',
                        ['institution_id'])

    # Ensure fdr table has index on institution_id for join performance
    fdr_idx = _indexes_exist('fdrs')
    if 'ix_fdrs_institution_id' not in fdr_idx:
        op.create_index('ix_fdrs_institution_id', 'fdrs', ['institution_id'])


def downgrade() -> None:
    op.execute('DROP INDEX IF EXISTS ix_rag_chunks_embedding')
    op.drop_index('ix_rag_chunks_document', table_name='rag_chunks')
    op.drop_table('rag_chunks')
    op.drop_index('ix_rag_documents_processing', table_name='rag_documents')
    op.drop_index('ix_rag_documents_fdr', table_name='rag_documents')
    op.drop_index('ix_rag_documents_institution', table_name='rag_documents')
    op.drop_table('rag_documents')
    op.execute('DROP EXTENSION IF EXISTS vector')
    op.drop_index('ix_fdrs_institution_id', table_name='fdrs')
    op.execute('DROP INDEX IF EXISTS ix_documents_institution_id')
