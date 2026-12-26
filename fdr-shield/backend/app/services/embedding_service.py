"""Async Gemini Embedding API service for RAG document and query vectors."""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

from google import genai
from google.genai import types

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_client: Any = None
_client_key: str | None = None
BATCH_SIZE = 50


def _get_client():
    """Create one reusable Gemini SDK client for the configured API key."""
    global _client, _client_key
    settings = get_settings()
    key = settings.gemini_api_key.strip()
    if not key:
        raise RuntimeError('GEMINI_API_KEY is required for RAG embeddings.')
    if _client is None or _client_key != key:
        _client = genai.Client(api_key=key)
        _client_key = key
    return _client


def _status_code(exc: Exception) -> int | None:
    for value in (getattr(exc, 'status_code', None), getattr(exc, 'code', None),
                  getattr(getattr(exc, 'response', None), 'status_code', None)):
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _retry_after(exc: Exception) -> float | None:
    response = getattr(exc, 'response', None)
    headers = getattr(response, 'headers', None)
    if headers:
        value = headers.get('Retry-After') or headers.get('retry-after')
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return None
    return None


async def _embed_batch(texts: list[str], task_type: str) -> list[list[float]]:
    settings = get_settings()
    client = _get_client()
    last_error: Exception | None = None
    for attempt in range(settings.embedding_max_retries):
        try:
            response = await client.aio.models.embed_content(
                model=settings.embedding_model,
                contents=texts if task_type == 'RETRIEVAL_DOCUMENT' else texts[0],
                config=types.EmbedContentConfig(
                    task_type=task_type,
                    output_dimensionality=settings.embedding_dimensions,
                ),
            )
        except Exception as exc:
            last_error = exc
            code = _status_code(exc)
            transient = code in {429, 500, 502, 503, 504} or isinstance(
                exc, (TimeoutError, ConnectionError, asyncio.TimeoutError)
            )
            if not transient or attempt + 1 >= settings.embedding_max_retries:
                logger.warning(
                    'Gemini embedding request failed (task=%s, status=%s, attempt=%d).',
                    task_type, code or 'unknown', attempt + 1,
                )
                raise RuntimeError(
                    f'Gemini embedding request failed (status={code or "unknown"}).'
                ) from exc
            delay = _retry_after(exc)
            if delay is None:
                delay = settings.embedding_retry_base_seconds * (2 ** attempt)
                delay += random.uniform(0, min(1.0, delay * 0.2))
            logger.warning(
                'Temporary Gemini embedding failure (status=%s); retry %d/%d in %.1fs.',
                code or 'unknown', attempt + 1, settings.embedding_max_retries - 1, delay,
            )
            await asyncio.sleep(delay)
            continue

        vectors = [
            list(embedding.values or [])
            for embedding in (getattr(response, 'embeddings', None) or [])
        ]
        if len(vectors) != len(texts):
            raise RuntimeError(
                f'Gemini returned {len(vectors)} embeddings for {len(texts)} inputs.'
            )
        for vector in vectors:
            if len(vector) != settings.embedding_dimensions:
                raise RuntimeError(
                    'Gemini embedding dimension mismatch: expected '
                    f'{settings.embedding_dimensions}, received {len(vector)}.'
                )
        return vectors
    raise RuntimeError('Gemini embedding request failed.') from last_error


async def embed_documents(texts: list[str]) -> list[list[float]]:
    """Embed documents in ordered batches of at most 50 strings."""
    if not texts:
        return []
    if any(not isinstance(value, str) or not value.strip() for value in texts):
        raise ValueError('Document embedding inputs must be non-empty strings.')
    vectors: list[list[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        vectors.extend(await _embed_batch(texts[start:start + BATCH_SIZE], 'RETRIEVAL_DOCUMENT'))
    return vectors


async def embed_query(query: str) -> list[float]:
    """Embed one non-empty retrieval query."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError('Embedding query must be a non-empty string.')
    return (await _embed_batch([query], 'RETRIEVAL_QUERY'))[0]


# Compatibility aliases for existing internal callers.
async def embed_texts(texts: list[str]) -> list[list[float]]:
    return await embed_documents(texts)


async def embed_text(text: str) -> list[float]:
    return await embed_query(text)


def get_embedding_dim() -> int:
    """Return the configured embedding dimension without making an API call."""
    return get_settings().embedding_dimensions
