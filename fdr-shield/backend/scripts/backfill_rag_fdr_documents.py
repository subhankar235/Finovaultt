"""Backfill RAG with OCR text from existing FDR records.

Usage:
    python scripts/backfill_rag_fdr_documents.py

Every FDR that has OCR data and an institution is ingested into RAG with its
extracted fields. Safe to re-run: identical content is deduplicated.
"""

import asyncio
from pathlib import Path
import sys

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.fdr import FDR
from app.services.rag_service import ingest_fdr_ocr_data


async def backfill() -> None:
    settings = get_settings()
    if not settings.gemini_api_key.strip():
        raise RuntimeError('Set GEMINI_API_KEY before running the RAG backfill script.')

    async with SessionLocal() as session:
        rows = (await session.execute(
            select(FDR.id, FDR.institution_id, FDR.ocr_data).order_by(FDR.id)
        )).all()
        ingested = skipped = failed = 0
        for fdr_id, institution_id, ocr_data in rows:
            try:
                document = await ingest_fdr_ocr_data(
                    session,
                    fdr_id=fdr_id,
                    institution_id=institution_id,
                    ocr_data=ocr_data,
                )
            except Exception as exc:
                failed += 1
                await session.rollback()
                print(f'FDR {fdr_id}: failed ({type(exc).__name__}: {exc})')
                continue
            if document is None:
                skipped += 1
            else:
                ingested += 1
                print(f'FDR {fdr_id}: ingested document {document.id}')
        print(f'Done. ingested={ingested} skipped={skipped} failed={failed}')


if __name__ == '__main__':
    asyncio.run(backfill())
