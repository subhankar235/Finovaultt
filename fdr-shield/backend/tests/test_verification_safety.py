import asyncio
import hashlib
import logging
import sys
import types
from types import SimpleNamespace

import pytest

from app.services.event_bus import EventBus
from app.services.fdr_verification_engine import verify_fdr_document_integrity


def test_document_integrity_accepts_matching_upload_hash():
    contents = b'%PDF-1.7\nverified fixture'
    document = SimpleNamespace(
        content_type='application/pdf',
        sha256=hashlib.sha256(contents).hexdigest(),
    )

    assert verify_fdr_document_integrity(document, contents) == document.sha256


@pytest.mark.parametrize(
    ('content_type', 'stored_hash', 'contents'),
    [
        ('application/pdf', None, b'not a pdf'),
        ('application/octet-stream', None, b'%PDF-1.7\nfixture'),
        ('application/pdf', '0' * 64, b'%PDF-1.7\nfixture'),
    ],
)
def test_document_integrity_rejects_unsupported_or_changed_bytes(
    content_type, stored_hash, contents,
):
    document = SimpleNamespace(content_type=content_type, sha256=stored_hash)

    with pytest.raises(ValueError):
        verify_fdr_document_integrity(document, contents)


def test_redis_connection_log_never_exposes_credentials(monkeypatch, caplog):
    secret_url = 'rediss://user:do-not-log-this@example.invalid:6379/0'

    class FakeRedisClient:
        async def ping(self):
            return True

    redis_pkg = types.ModuleType('redis')
    redis_pkg.__path__ = []
    redis_asyncio = types.ModuleType('redis.asyncio')
    redis_asyncio.from_url = lambda *_args, **_kwargs: FakeRedisClient()
    monkeypatch.setitem(sys.modules, 'redis', redis_pkg)
    monkeypatch.setitem(sys.modules, 'redis.asyncio', redis_asyncio)
    monkeypatch.setattr(
        'app.services.event_bus.get_settings',
        lambda: SimpleNamespace(redis_url=secret_url),
    )

    with caplog.at_level(logging.INFO):
        result = asyncio.run(EventBus()._get_redis_client())

    assert result is not None
    assert 'Connected to Redis pub/sub' in caplog.text
    assert secret_url not in caplog.text
    assert 'do-not-log-this' not in caplog.text
