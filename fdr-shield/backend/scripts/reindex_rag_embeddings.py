"""Explicitly re-index stored RAG chunks with the configured Gemini model.

Run after migration 0039 and after setting GEMINI_API_KEY:
    python scripts/reindex_rag_embeddings.py
The script updates vector values and embedding provenance only; document/chunk
content and tenant metadata are retained. Work is committed in bounded batches.
"""

import asyncio
from pathlib import Path
import sys

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.rag_document import RAGDocument, RAGDocumentChunk
from app.services.embedding_service import embed_documents

BATCH_SIZE = 50


async def reindex() -> None:
    settings = get_settings()
    if not settings.gemini_api_key.strip():
        raise RuntimeError('Set GEMINI_API_KEY before running the RAG re-index script.')

    async with SessionLocal() as session:
        while True:
            chunks = list((await session.scalars(
                select(RAGDocumentChunk)
                .where(RAGDocumentChunk.embedding.is_(None))
                .order_by(RAGDocumentChunk.id)
                .limit(BATCH_SIZE)
            )).all())
            if not chunks:
                break

            vectors = await embed_documents([chunk.content for chunk in chunks])
            document_ids = set()
            for chunk, vector in zip(chunks, vectors):
                chunk.embedding = vector
                chunk.embedding_model = settings.embedding_model
                document_ids.add(chunk.document_id)

            documents = (await session.scalars(
                select(RAGDocument).where(RAGDocument.id.in_(document_ids))
            )).all()
            for document in documents:
                document.embedding_model = settings.embedding_model
                document.embedding_version = (
                    f'{settings.embedding_model}-{settings.embedding_dimensions}'
                )
            await session.commit()
            print(f'Re-indexed {len(chunks)} chunks; legacy vectors were preserved.')


if __name__ == '__main__':
    asyncio.run(reindex())
