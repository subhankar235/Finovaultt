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
async def test_deliver_email_awaits_async_sender_and_accepts_sync_sender():
    from app.integrations.email_client import deliver_email

    async_calls = []
    sync_calls = []

    async def async_sender(to, subject, html):
        async_calls.append((to, subject, html))
        return {'accepted': True}

    def sync_sender(to, subject, html):
        sync_calls.append((to, subject, html))
        return True

    assert await deliver_email(async_sender, 'async@example.test', 'S1', '<p>1</p>') is True
    assert await deliver_email(sync_sender, 'sync@example.test', 'S2', '<p>2</p>') is True
    assert async_calls == [('async@example.test', 'S1', '<p>1</p>')]
    assert sync_calls == [('sync@example.test', 'S2', '<p>2</p>')]


@pytest.mark.asyncio
async def test_smtp_provider_fails_closed_without_credentials(monkeypatch):
    from app.core.config import get_settings
    from app.integrations.email_client import send_email

    monkeypatch.setenv('EMAIL_PROVIDER', 'smtp')
    monkeypatch.setenv('EMAIL_ENABLED', 'true')
    monkeypatch.setenv('SMTP_USER', '')
    monkeypatch.setenv('SMTP_PASS', '')
    monkeypatch.setenv('EMAIL_FROM', '')
    get_settings.cache_clear()
    try:
        assert await send_email('user@example.test', 'Subject', '<p>Body</p>') is False
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_smtp_delivery_uses_the_per_message_recipient(monkeypatch):
    from app.core.config import get_settings
    from app.integrations.email_client import send_email_result

    captured = {}

    def fake_send_email(to, subject, html):
        captured.update({'to': to, 'subject': subject, 'html': html})
        return {'accepted': True, 'provider': 'smtp', 'message_id': None, 'retryable': False, 'error': None}

    monkeypatch.setattr('app.integrations.email_client._send_email', fake_send_email)
    monkeypatch.setenv('EMAIL_PROVIDER', 'smtp')
    monkeypatch.setenv('EMAIL_ENABLED', 'true')
    monkeypatch.setenv('SMTP_HOST', 'smtp.gmail.com')
    monkeypatch.setenv('SMTP_PORT', '465')
    monkeypatch.setenv('SMTP_USER', 'test@example.com')
    monkeypatch.setenv('SMTP_PASS', 'app-password')
    monkeypatch.setenv('EMAIL_FROM', 'test@example.com')
    get_settings.cache_clear()
    try:
        result = await send_email_result('different-user@example.test', 'Subject', '<p>Test</p>')
        assert result['accepted'] is True
        assert result['provider'] == 'smtp'
        assert captured['to'] == 'different-user@example.test'
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_verification_email_contains_exact_url_encoded_token(monkeypatch):
    from app.core.config import get_settings
    from app.integrations import email_client

    get_settings.cache_clear()
    captured = {}

    async def fake_send_email_result(to, subject, html_body):
        captured.update({'to': to, 'subject': subject, 'html': html_body})
        return {'accepted': True, 'provider': 'smtp'}

    monkeypatch.setattr(email_client, 'send_email_result', fake_send_email_result)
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
