"""Embedding service using sentence-transformers for RAG.

Loads a local sentence-transformers model (default: all-MiniLM-L6-v2,
384-dimensional embeddings) and provides async embedding generation for
document chunks. The model name and dimensions are configurable via
environment variables.
"""

from __future__ import annotations

import asyncio
import logging
from typing import List, Optional

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_model: Optional[object] = None
_model_name: Optional[str] = None
_embedding_dim: Optional[int] = None


def _get_model():
    """Lazy-load the sentence-transformers model."""
    global _model, _model_name, _embedding_dim
    if _model is not None:
        return _model, _model_name, _embedding_dim

    settings = get_settings()
    model_name = getattr(settings, 'embedding_model', 'sentence-transformers/all-MiniLM-L6-v2')

    try:
        from sentence_transformers import SentenceTransformer

        _model = SentenceTransformer(model_name)
        _model_name = model_name
        # Determine embedding dimension by encoding a test string
        test_embedding = _model.encode(['test'], convert_to_numpy=True)
        _embedding_dim = int(test_embedding.shape[1])
        logger.info(
            'Loaded embedding model %s with dimension %d',
            model_name,
            _embedding_dim,
        )
        return _model, _model_name, _embedding_dim
    except Exception as exc:
        logger.exception('Failed to load embedding model %s', model_name)
        raise RuntimeError(f'Embedding model {model_name} could not be loaded: {exc}') from exc


async def embed_texts(texts: List[str]) -> List[List[float]]:
    """Embed a list of texts using the configured sentence-transformers model.

    Returns a list of embedding vectors (list of floats). Runs the CPU-bound
    encoding in a thread pool to avoid blocking the event loop.
    """
    if not texts:
        return []

    model, _model_name, _embedding_dim = _get_model()

    def _encode() -> List[List[float]]:
        embeddings = model.encode(texts, convert_to_numpy=True, show_progress_bar=False)
        return embeddings.tolist()

    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _encode)


async def embed_text(text: str) -> List[float]:
    """Embed a single text string."""
    result = await embed_texts([text])
    return result[0] if result else []


def get_embedding_dim() -> int:
    """Return the embedding dimension, loading the model if needed."""
    _get_model()
    assert _embedding_dim is not None
    return _embedding_dim
