from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool
from sqlalchemy import select

from app.core.database import Base
from app.models.user import User
from app.models.notification_preference import NotificationEmailPreference
from app.core.exceptions import VerificationTokenError
from app.services.notification_email_preference_service import (
    inspect_token, resolve_recipient, set_preference, verify_token,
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
            assert await inspect_token(session, token) == {
                'status': 'already_used', 'code': 'TOKEN_ALREADY_USED',
            }
            with pytest.raises(VerificationTokenError) as duplicate_error:
                await verify_token(session, token)
            assert duplicate_error.value.code == 'TOKEN_ALREADY_USED'
            assert await resolve_recipient(session, first.id) == 'first.custom@example.test'
            assert await resolve_recipient(session, second.id) == second.email
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_status_preview_does_not_consume_and_reissue_replaces_old_token():
    engine = create_async_engine(
        'sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
        connect_args={'check_same_thread': False},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        async with factory() as session:
            user = User(email='preview@example.test', role='admin', status='active')
            session.add(user)
            await session.flush()

            _, old_token = await set_preference(
                session, user, 'custom', 'preview.custom@example.test', '127.0.0.1',
            )
            assert await inspect_token(session, old_token) == {
                'status': 'active', 'code': 'TOKEN_ACTIVE',
            }
            assert await resolve_recipient(session, user.id) == user.email

            _, new_token = await set_preference(
                session, user, 'custom', 'preview.custom@example.test', '127.0.0.1',
            )
            assert await inspect_token(session, old_token) == {
                'status': 'replaced', 'code': 'TOKEN_REPLACED',
            }
            assert await verify_token(session, new_token) == {'verified': True}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_expired_and_invalid_tokens_have_distinct_results():
    engine = create_async_engine(
        'sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
        connect_args={'check_same_thread': False},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        async with factory() as session:
            user = User(email='expiry@example.test', role='admin', status='active')
            session.add(user)
            await session.flush()
            _, token = await set_preference(
                session, user, 'custom', 'expiry.custom@example.test', '127.0.0.1',
            )
            preference = await session.scalar(
                select(NotificationEmailPreference).where(
                    NotificationEmailPreference.user_id == user.id
                )
            )
            preference.verification_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            await session.commit()

            assert await inspect_token(session, token) == {
                'status': 'expired', 'code': 'TOKEN_EXPIRED',
            }
            with pytest.raises(VerificationTokenError) as expired_error:
                await verify_token(session, token)
            assert expired_error.value.code == 'TOKEN_EXPIRED'

            assert await inspect_token(session, 'invalid-token-not-in-database') == {
                'status': 'invalid', 'code': 'TOKEN_NOT_FOUND',
            }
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


@pytest.mark.asyncio
async def test_verification_email_contains_exact_url_encoded_token(monkeypatch):
    from app.core.config import get_settings
    from app.integrations import email_client

    get_settings.cache_clear()
    captured = {}

    async def fake_send_email(to, subject, html_body):
        captured.update({'to': to, 'subject': subject, 'html': html_body})
        return True

    monkeypatch.setattr(email_client, 'send_email', fake_send_email)
    monkeypatch.setenv('APP_BASE_URL', 'https://finovaultt.vercel.app')
    get_settings.cache_clear()
    try:
        token = 'test-token_with-url-safe_chars'
        assert await email_client.send_custom_email_verification(
            'recipient@example.test', token,
        )
        assert 'verify-notification-email?token=test-token_with-url-safe_chars' in captured['html']
    finally:
        get_settings.cache_clear()
