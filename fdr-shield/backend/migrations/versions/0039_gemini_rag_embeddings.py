"""Add Gemini 768-dimensional RAG vectors without deleting legacy vectors."""

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy import inspect

revision = '0039_gemini_rag_embeddings'
down_revision = '0038_operation_agent'
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if 'rag_chunks' not in inspector.get_table_names():
        raise RuntimeError(
            'rag_chunks does not exist. Apply/fix migration 0037 before 0039.'
        )

    columns = {column['name']: column for column in inspector.get_columns('rag_chunks')}
    if 'embedding_gemini' not in columns:
        op.add_column(
            'rag_chunks',
            sa.Column('embedding_gemini', Vector(768), nullable=True),
        )
    if 'embedding' in columns and not columns['embedding']['nullable']:
        op.alter_column('rag_chunks', 'embedding', existing_type=Vector(384), nullable=True)

    indexes = {index['name'] for index in inspect(op.get_bind()).get_indexes('rag_chunks')}
    if 'ix_rag_chunks_embedding_gemini' not in indexes:
        op.execute(
            'CREATE INDEX ix_rag_chunks_embedding_gemini ON rag_chunks '
            'USING hnsw (embedding_gemini vector_cosine_ops) '
            'WITH (m = 16, ef_construction = 64) '
            'WHERE embedding_gemini IS NOT NULL'
        )


def downgrade() -> None:
    op.execute('DROP INDEX IF EXISTS ix_rag_chunks_embedding_gemini')
    op.drop_column('rag_chunks', 'embedding_gemini')
    # Do not restore NOT NULL: new Gemini-only rows intentionally have no
    # legacy 384-dimensional vector, and forcing it would make downgrade fail.
