"""Ingest AICTE policy/guideline text files into RAG.

Usage:
    python scripts/ingest_policy_documents.py <folder>

Every .txt or .md file in the folder becomes one AICTE-wide RAG document
(source_type='policy', visible to all institutions). Files with the same
content are deduplicated, so the script is safe to re-run.
"""

import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.services.rag_service import ingest_policy_document


async def ingest_folder(folder: Path) -> None:
    settings = get_settings()
    if not settings.gemini_api_key.strip():
        raise RuntimeError('Set GEMINI_API_KEY before running the policy ingest script.')
    if not folder.is_dir():
        raise RuntimeError(f'Folder not found: {folder}')

    files = sorted(
        path for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() in {'.txt', '.md'}
    )
    if not files:
        print(f'No .txt or .md files in {folder}.')
        return

    ingested = skipped = failed = 0
    async with SessionLocal() as session:
        for path in files:
            content = path.read_text(encoding='utf-8').strip()
            if not content:
                skipped += 1
                print(f'{path.name}: empty, skipped')
                continue
            try:
                document = await ingest_policy_document(
                    session,
                    source_reference=f'policy:{path.name}',
                    content=content,
                )
            except Exception as exc:
                failed += 1
                await session.rollback()
                print(f'{path.name}: failed ({type(exc).__name__}: {exc})')
                continue
            ingested += 1
            print(f'{path.name}: ingested document {document.id}')
    print(f'Done. ingested={ingested} skipped={skipped} failed={failed}')


if __name__ == '__main__':
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('var/policy-documents')
    asyncio.run(ingest_folder(folder))
