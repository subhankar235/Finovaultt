from types import SimpleNamespace

import pytest

from app.services import embedding_service


def _settings(**overrides):
    values = {
        'gemini_api_key': 'test-key',
        'embedding_model': 'gemini-embedding-001',
        'embedding_dimensions': 768,
        'embedding_max_retries': 3,
        'embedding_retry_base_seconds': 0.01,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class _Models:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    async def embed_content(self, **kwargs):
        self.calls.append(kwargs)
        result = self.responder(kwargs)
        if isinstance(result, Exception):
            raise result
        return result


class _Client:
    def __init__(self, models):
        self.aio = SimpleNamespace(models=models)


def _response(count, dimensions=768):
    return SimpleNamespace(embeddings=[
        SimpleNamespace(values=[float(index)] * dimensions)
        for index in range(count)
    ])


@pytest.fixture(autouse=True)
def reset_client(monkeypatch):
    monkeypatch.setattr(embedding_service, '_client', None)
    monkeypatch.setattr(embedding_service, '_client_key', None)


@pytest.mark.asyncio
async def test_document_embedding_batches_ordered_inputs(monkeypatch):
    monkeypatch.setattr(embedding_service, 'get_settings', lambda: _settings())
    models = _Models(lambda call: _response(len(call['contents'])))
    monkeypatch.setattr(embedding_service.genai, 'Client', lambda **_: _Client(models))

    texts = [f'document {index}' for index in range(51)]
    vectors = await embedding_service.embed_documents(texts)

    assert len(vectors) == 51
    assert len(vectors[0]) == 768
    assert [len(call['contents']) for call in models.calls] == [50, 1]
    assert all(call['config'].task_type == 'RETRIEVAL_DOCUMENT' for call in models.calls)
    assert all(call['config'].output_dimensionality == 768 for call in models.calls)


@pytest.mark.asyncio
async def test_query_embedding_uses_query_task_and_returns_one_vector(monkeypatch):
    monkeypatch.setattr(embedding_service, 'get_settings', lambda: _settings())
    models = _Models(lambda _: _response(1))
    monkeypatch.setattr(embedding_service.genai, 'Client', lambda **_: _Client(models))

    vector = await embedding_service.embed_query('What is the FDR status?')

    assert len(vector) == 768
    assert models.calls[0]['contents'] == 'What is the FDR status?'
    assert models.calls[0]['config'].task_type == 'RETRIEVAL_QUERY'


@pytest.mark.asyncio
async def test_empty_input_and_invalid_dimension_are_rejected(monkeypatch):
    monkeypatch.setattr(embedding_service, 'get_settings', lambda: _settings())
    with pytest.raises(ValueError):
        await embedding_service.embed_query('  ')
    assert await embedding_service.embed_documents([]) == []

    models = _Models(lambda _: _response(1, dimensions=384))
    monkeypatch.setattr(embedding_service.genai, 'Client', lambda **_: _Client(models))
    with pytest.raises(RuntimeError, match='dimension mismatch'):
        await embedding_service.embed_query('query')


@pytest.mark.asyncio
async def test_retries_rate_limit_then_succeeds(monkeypatch):
    monkeypatch.setattr(embedding_service, 'get_settings', lambda: _settings())
    monkeypatch.setattr(embedding_service.asyncio, 'sleep', lambda _: _immediate())
    calls = 0

    def respond(_):
        nonlocal calls
        calls += 1
        return RuntimeError('temporary') if calls == 1 else _response(1)

    # Mark the first exception as an HTTP 429 for the retry classifier.
    original = respond
    def respond_with_status(call):
        result = original(call)
        if isinstance(result, Exception):
            result.code = 429
        return result

    models = _Models(respond_with_status)
    monkeypatch.setattr(embedding_service.genai, 'Client', lambda **_: _Client(models))
    assert len(await embedding_service.embed_query('retry me')) == 768
    assert calls == 2


async def _immediate():
    return None
