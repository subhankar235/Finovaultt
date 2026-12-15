from datetime import datetime, timezone

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.user import User
from app.services.notification_email_preference_service import (
    resolve_recipient, set_preference, verify_token,
)


@pytest.mark.asyncio
async def test_notification_email_preferences_are_user_scoped_and_custom_requires_verification():
    engine = create_async_engine(
        'sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
        connect_args={'check_same_thread': False},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        async with factory() as session:
            first = User(email='first@example.test', role='admin', status='active')
            second = User(email='second@example.test', role='admin', status='active')
            session.add_all([first, second])
            await session.flush()

            result, token = await set_preference(
                session, first, 'custom', 'first.custom@example.test', '127.0.0.1',
            )
            assert token
            assert result['custom_email_verified'] is False
            assert result['selected_recipient'] == first.email
            assert await resolve_recipient(session, first.id) == first.email
            assert await resolve_recipient(session, second.id) == second.email

            verification_result = await verify_token(session, token)
            assert verification_result['verified'] is True
            assert await resolve_recipient(session, first.id) == 'first.custom@example.test'
            assert await resolve_recipient(session, second.id) == second.email
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_resend_provider_fails_closed_without_credentials(monkeypatch):
    from app.core.config import get_settings
    from app.integrations.email_client import send_email

    monkeypatch.setenv('EMAIL_PROVIDER', 'resend')
    monkeypatch.setenv('EMAIL_ENABLED', 'true')
    monkeypatch.setenv('RESEND_API_KEY', '')
    get_settings.cache_clear()
    try:
        assert await send_email('user@example.test', 'Subject', '<p>Body</p>') is False
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_resend_payload_uses_the_per_message_recipient(monkeypatch):
    import httpx
    from app.core.config import get_settings
    from app.integrations.email_client import send_email_result

    captured = {}

    class FakeResponse:
        is_success = True

        @staticmethod
        def json():
            return {'id': 'resend-message-123'}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *, headers, json):
            captured.update({'url': url, 'headers': headers, 'json': json})
            return FakeResponse()

    monkeypatch.setattr(httpx, 'AsyncClient', FakeClient)
    monkeypatch.setenv('EMAIL_PROVIDER', 'resend')
    monkeypatch.setenv('EMAIL_ENABLED', 'true')
    monkeypatch.setenv('RESEND_API_KEY', 'test-only-key')
    get_settings.cache_clear()
    try:
        result = await send_email_result('different-user@example.test', 'Subject', '<p>Test</p>')
        assert result == {
            'accepted': True, 'provider': 'resend', 'message_id': 'resend-message-123',
        }
        assert captured['json']['to'] == ['different-user@example.test']
        assert captured['headers']['Authorization'] == 'Bearer test-only-key'
    finally:
        get_settings.cache_clear()
