"""Production Google Sign-In behavior: verification, account-state checks,
MFA, linking/unlinking, allowlists, audit persistence, and CSRF protection."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_session
from app.core.enums import AccountStatus, Role
from app.core.security import hash_password
from app.main import create_app
from app.models import AuditLog, Institution, User
from app.models.auth_records import LoginAttempt
from app.models.user_identity import UserIdentity
from app.services import google_auth_service
from app.services.google_auth_service import GoogleAuthError


def google_info(email='person@example.test', sub='google-sub-1',
                name='Google Person', **overrides):
    info = {
        'sub': sub,
        'email': email,
        'email_verified': True,
        'iss': 'https://accounts.google.com',
        'exp': int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()),
        'name': name,
    }
    info.update(overrides)
    return info


def stub_verified_token(monkeypatch, info):
    async def _verify(_token):
        return info
    monkeypatch.setattr(google_auth_service, 'verify_google_id_token', _verify)


async def setup_env(monkeypatch, domains=''):
    engine = create_async_engine(
        'sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
        connect_args={'check_same_thread': False},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    settings = SimpleNamespace(
        google_client_id='test-client.apps.googleusercontent.com',
        google_official_signup_domains=domains,
        refresh_token_days=30,
    )
    monkeypatch.setattr(google_auth_service, 'get_settings', lambda: settings)
    emails = []

    def capture_email(to, subject, html):
        emails.append((to, subject, html))
        return True

    monkeypatch.setattr(google_auth_service, 'send_email', capture_email)

    async def session_override():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = create_app()
    app.dependency_overrides[get_session] = session_override
    client = TestClient(app)
    return engine, factory, client, emails


async def seed_institution(factory, status='active', aicte_id='AICTE-GOOGLE-1'):
    async with factory() as session:
        institution = Institution(
            aicte_id=aicte_id, name='Google Test College', state='Delhi',
            head_name='Principal', contact_email='college@example.test',
            contact_phone='9000000000', status=status,
        )
        session.add(institution)
        await session.flush()
        await session.commit()
        return institution.id


async def seed_user(factory, *, email, role, status=AccountStatus.ACTIVE.value,
                    is_active=True, password='Google-Test-Password-2026',
                    institution_id=None, totp_secret=None, mfa_secret_enc=None,
                    locked_until=None, full_name='Google Test User'):
    async with factory() as session:
        user = User(
            email=email, full_name=full_name,
            password_hash=hash_password(password) if password else None,
            role=role, institution_id=institution_id, status=status,
            is_active=is_active, totp_secret=totp_secret,
            mfa_secret_enc=mfa_secret_enc, locked_until=locked_until,
        )
        session.add(user)
        await session.flush()
        await session.commit()
        return user.id


async def link_identity(factory, user_id, subject='google-sub-1',
                        email='person@example.test'):
    async with factory() as session:
        session.add(UserIdentity(user_id=user_id, provider='google',
                                 provider_subject=subject, provider_email=email))
        await session.commit()


async def audit_actions(factory, entity_id=None):
    async with factory() as session:
        statement = select(AuditLog.action).order_by(AuditLog.id)
        if entity_id is not None:
            statement = statement.where(AuditLog.entity_id == entity_id)
        return list((await session.scalars(statement)).all())


async def attempt_reasons(factory):
    async with factory() as session:
        return list((await session.scalars(
            select(LoginAttempt.failure_reason).order_by(LoginAttempt.id))).all())


def csrf(client):
    response = client.get('/api/v1/auth/csrf')
    assert response.status_code == 200
    return response.json()['csrf_token']


def google_login(client, portal='official', id_token='valid-google-id-token'):
    token = csrf(client)
    return client.post('/api/v1/auth/google', json={
        'id_token': id_token, 'portal': portal,
    }, headers={'X-CSRF-Token': token})


def password_login(client, email, password, portal='official'):
    token = csrf(client)
    return client.post('/api/v1/auth/login', json={
        'email': email, 'password': password, 'portal': portal,
    }, headers={'X-CSRF-Token': token})


def set_cookie_names(response):
    names = []
    for cookie in response.headers.get_list('set-cookie'):
        name, _, rest = cookie.partition('=')
        value = rest.split(';', 1)[0].strip()
        deleted = 'max-age=0' in cookie.lower() or value in ('', '""')
        if not deleted:
            names.append(name.strip().lower())
    return names


def test_google_token_verification_rejects_bad_tokens_and_missing_config(monkeypatch):
    async def run():
        monkeypatch.setattr(google_auth_service, 'get_settings',
                            lambda: SimpleNamespace(google_client_id=''))
        with pytest.raises(GoogleAuthError) as exc:
            await google_auth_service.verify_google_id_token('token')
        assert exc.value.code == 'GOOGLE_NOT_CONFIGURED'

        monkeypatch.setattr(google_auth_service, 'get_settings',
                            lambda: SimpleNamespace(google_client_id='web-client-id'))

        def verifier(return_value=None, error=None):
            def _verify(*args, **kwargs):
                if error is not None:
                    raise error
                return return_value
            monkeypatch.setattr(google_auth_service.google_id_token,
                                'verify_oauth2_token', _verify)

        verifier(error=ValueError('wrong audience'))
        with pytest.raises(GoogleAuthError) as exc:
            await google_auth_service.verify_google_id_token('bad')
        assert exc.value.code == 'INVALID_TOKEN'

        baseline = google_info()
        verifier(return_value={**baseline, 'iss': 'https://evil.example'})
        with pytest.raises(GoogleAuthError) as exc:
            await google_auth_service.verify_google_id_token('bad')
        assert exc.value.code == 'INVALID_ISSUER'

        verifier(return_value={**baseline, 'exp': int(
            (datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp())})
        with pytest.raises(GoogleAuthError) as exc:
            await google_auth_service.verify_google_id_token('bad')
        assert exc.value.code == 'TOKEN_EXPIRED'

        verifier(return_value={**baseline, 'email_verified': False})
        with pytest.raises(GoogleAuthError) as exc:
            await google_auth_service.verify_google_id_token('bad')
        assert exc.value.code == 'EMAIL_NOT_VERIFIED'

        verifier(return_value=baseline)
        assert (await google_auth_service.verify_google_id_token('good'))['email'] == baseline['email']

    asyncio.run(run())


def test_google_login_requires_csrf_token(monkeypatch):
    async def run():
        engine, _factory, client, _emails = await setup_env(monkeypatch)
        stub_verified_token(monkeypatch, google_info())
        response = client.post('/api/v1/auth/google', json={
            'id_token': 'valid-google-id-token', 'portal': 'official',
        })
        assert response.status_code == 403
        assert response.json()['error'] == 'CSRF_VALIDATION_FAILED'
        await engine.dispose()

    asyncio.run(run())


def test_google_login_rejects_wrong_portal_and_audits_attempt(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        user_id = await seed_user(factory, email='official@example.test',
                                  role=Role.AICTE_OFFICIAL.value)
        await link_identity(factory, user_id, email='official@example.test')
        stub_verified_token(monkeypatch, google_info(email='official@example.test'))

        rejected = google_login(client, portal='institution')
        assert rejected.status_code == 401
        assert rejected.json()['error']['code'] == 'WRONG_PORTAL'
        assert 'access_token' not in set_cookie_names(rejected)
        assert client.get('/api/v1/auth/me').status_code == 401
        assert 'LOGIN_FAILURE' in await audit_actions(factory, user_id)
        assert 'WRONG_PORTAL' in await attempt_reasons(factory)

        accepted = google_login(client, portal='official')
        assert accepted.status_code == 200
        assert accepted.json()['user']['role'] == Role.AICTE_OFFICIAL.value
        assert {'access_token', 'refresh_token', 'csrf_token'} <= set(set_cookie_names(accepted))
        assert client.get('/api/v1/auth/me').json()['id'] == user_id
        assert 'LOGIN_SUCCESS' in await audit_actions(factory, user_id)
        await engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize('status', [
    AccountStatus.PENDING_APPROVAL.value,
    AccountStatus.SUSPENDED.value,
    AccountStatus.DISABLED.value,
    AccountStatus.REJECTED.value,
    AccountStatus.LOCKED.value,
])
def test_google_login_blocks_non_active_linked_users_without_reactivating(monkeypatch, status):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        original_active = status == AccountStatus.LOCKED.value
        user_id = await seed_user(
            factory, email='blocked@example.test', role=Role.AICTE_OFFICIAL.value,
            status=status, is_active=original_active,
            locked_until=(datetime.now(timezone.utc) + timedelta(minutes=10))
            if status == AccountStatus.LOCKED.value else None,
        )
        await link_identity(factory, user_id, email='blocked@example.test')
        stub_verified_token(monkeypatch, google_info(email='blocked@example.test'))

        response = google_login(client, portal='official')
        assert response.status_code == 403
        assert response.json()['error']['code'] == 'ACCOUNT_STATUS'
        assert 'access_token' not in set_cookie_names(response)
        assert client.get('/api/v1/auth/me').status_code == 401

        async with factory() as session:
            user = await session.get(User, user_id)
            assert user.status == status
            assert user.is_active is original_active
        assert 'LOGIN_BLOCKED_BY_ACCOUNT_STATUS' in await audit_actions(factory, user_id)
        assert status in await attempt_reasons(factory)
        await engine.dispose()

    asyncio.run(run())


def test_google_login_blocks_active_user_with_future_lockout(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        user_id = await seed_user(
            factory, email='locked-until@example.test', role=Role.AICTE_OFFICIAL.value,
            locked_until=datetime.now(timezone.utc) + timedelta(minutes=10),
        )
        await link_identity(factory, user_id, email='locked-until@example.test')
        stub_verified_token(monkeypatch, google_info(email='locked-until@example.test'))
        response = google_login(client, portal='official')
        assert response.status_code == 403
        assert response.json()['error']['code'] == 'ACCOUNT_STATUS'
        assert 'LOGIN_BLOCKED_BY_ACCOUNT_STATUS' in await audit_actions(factory, user_id)
        await engine.dispose()

    asyncio.run(run())


def test_google_login_blocks_user_of_inactive_institution(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        institution_id = await seed_institution(factory, status='pending_approval')
        user_id = await seed_user(
            factory, email='college@example.test', role=Role.INSTITUTION.value,
            institution_id=institution_id,
        )
        await link_identity(factory, user_id, email='college@example.test')
        stub_verified_token(monkeypatch, google_info(email='college@example.test'))
        response = google_login(client, portal='institution')
        assert response.status_code == 403
        assert response.json()['error']['code'] == 'INSTITUTION_INACTIVE'
        assert 'access_token' not in set_cookie_names(response)
        assert 'LOGIN_BLOCKED_BY_ACCOUNT_STATUS' in await audit_actions(factory, user_id)
        await engine.dispose()

    asyncio.run(run())


def test_google_login_requires_manual_link_for_existing_password_account(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        user_id = await seed_user(factory, email='existing@example.test',
                                  role=Role.AICTE_OFFICIAL.value)
        stub_verified_token(monkeypatch, google_info(email='existing@example.test'))
        response = google_login(client, portal='official')
        assert response.status_code == 401
        assert response.json()['error']['code'] == 'LINK_REQUIRED'
        assert 'access_token' not in set_cookie_names(response)
        async with factory() as session:
            identity = await session.scalar(select(UserIdentity).where(
                UserIdentity.user_id == user_id))
            assert identity is None
        assert 'LOGIN_FAILURE' in await audit_actions(factory, user_id)
        await engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize('portal,role', [
    ('official', Role.AICTE_OFFICIAL.value),
    ('admin', Role.ADMIN.value),
])
def test_new_google_signup_is_persisted_pending_approval_and_audited(monkeypatch, portal, role):
    async def run():
        engine, factory, client, emails = await setup_env(monkeypatch)
        stub_verified_token(monkeypatch, google_info(email='new@example.test', sub='google-new'))

        response = google_login(client, portal=portal)
        assert response.status_code == 401
        assert response.json()['error']['code'] == 'ACCOUNT_PENDING'
        assert local_host_cookies_absent(response)

        async with factory() as session:
            user = await session.scalar(select(User).where(User.email == 'new@example.test'))
            assert user is not None
            assert user.role == role
            assert user.status == AccountStatus.PENDING_APPROVAL.value
            assert user.is_active is False
            assert user.password_hash is None
            identity = await session.scalar(select(UserIdentity).where(
                UserIdentity.user_id == user.id))
            assert identity is not None and identity.provider_subject == 'google-new'
            assert identity.provider_email == 'new@example.test'

        assert 'GOOGLE_REGISTERED' in await audit_actions(factory)
        assert emails and emails[0][0] == 'new@example.test'
        assert 'ACCOUNT_PENDING' in await attempt_reasons(factory)

        # A second attempt now resolves through the linked identity and remains blocked.
        second = google_login(client, portal=portal)
        assert second.status_code == 403
        assert second.json()['error']['code'] == 'ACCOUNT_STATUS'
        await engine.dispose()

    asyncio.run(run())


def local_host_cookies_absent(response):
    return 'access_token' not in set_cookie_names(response)


def test_google_institution_signup_requires_institution_registration(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        stub_verified_token(monkeypatch, google_info(email='college-new@example.test'))
        response = google_login(client, portal='institution')
        assert response.status_code == 401
        assert response.json()['error']['code'] == 'INSTITUTION_REQUIRED'
        async with factory() as session:
            assert await session.scalar(select(User).where(
                User.email == 'college-new@example.test')) is None
        await engine.dispose()

    asyncio.run(run())


def test_google_signup_domain_allowlist(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(
            monkeypatch, domains='aicte.gov.in, example.org')
        stub_verified_token(monkeypatch, google_info(email='outsider@unapproved.test'))

        rejected = google_login(client, portal='official')
        assert rejected.status_code == 403
        assert rejected.json()['error']['code'] == 'EMAIL_DOMAIN_NOT_ALLOWED'
        async with factory() as session:
            assert await session.scalar(select(User).where(
                User.email == 'outsider@unapproved.test')) is None

        stub_verified_token(monkeypatch, google_info(email='Officer@AICTE.GOV.IN'))
        accepted_pending = google_login(client, portal='official')
        assert accepted_pending.status_code == 401
        assert accepted_pending.json()['error']['code'] == 'ACCOUNT_PENDING'
        async with factory() as session:
            user = await session.scalar(select(User).where(
                User.email == 'officer@aicte.gov.in'))
            assert user is not None and user.status == AccountStatus.PENDING_APPROVAL.value
        await engine.dispose()

    asyncio.run(run())


def test_google_login_mfa_enforcement_and_verification(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        secret = 'JBSWY3DPEHPK3PXP'
        user_id = await seed_user(
            factory, email='mfa@example.test', role=Role.AICTE_OFFICIAL.value,
            totp_secret=secret,
        )
        await link_identity(factory, user_id, email='mfa@example.test')
        stub_verified_token(monkeypatch, google_info(email='mfa@example.test'))

        response = google_login(client, portal='official')
        assert response.status_code == 200
        payload = response.json()
        assert payload['mfa_required'] is True
        assert payload['user'] is None
        assert payload['csrf_token']
        cookies = set_cookie_names(response)
        assert 'mfa_token' in cookies
        assert 'access_token' not in cookies
        assert client.get('/api/v1/auth/me').status_code == 401
        assert 'MFA_REQUIRED' in await attempt_reasons(factory)

        verify = client.post('/api/v1/auth/mfa/verify', json={
            'code': pyotp.TOTP(secret).now(),
        }, headers={'X-CSRF-Token': client.cookies.get('csrf_token')})
        assert verify.status_code == 200, verify.text
        assert verify.json()['user']['id'] == user_id
        assert client.get('/api/v1/auth/me').json()['id'] == user_id
        assert 'LOGIN_SUCCESS' in await audit_actions(factory, user_id)
        await engine.dispose()

    asyncio.run(run())


def test_google_login_updates_provider_email_when_google_email_changes(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        user_id = await seed_user(factory, email='old@example.test',
                                  role=Role.AICTE_OFFICIAL.value)
        await link_identity(factory, user_id, subject='google-sub-1', email='old@example.test')
        stub_verified_token(monkeypatch, google_info(email='new@example.test', sub='google-sub-1'))

        response = google_login(client, portal='official')
        assert response.status_code == 200
        async with factory() as session:
            identity = await session.scalar(select(UserIdentity).where(
                UserIdentity.user_id == user_id))
            assert identity.provider_email == 'new@example.test'
        assert 'GOOGLE_EMAIL_UPDATED' in await audit_actions(factory, user_id)
        await engine.dispose()

    asyncio.run(run())


def test_link_google_success_and_error_hardening_preserves_session(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        user_id = await seed_user(factory, email='link@example.test',
                                  role=Role.AICTE_OFFICIAL.value)
        other_id = await seed_user(factory, email='other@example.test',
                                   role=Role.AICTE_OFFICIAL.value)
        login = password_login(client, 'link@example.test', 'Google-Test-Password-2026')
        assert login.status_code == 200

        stub_verified_token(monkeypatch, google_info(email='wrong@example.test', sub='sub-link'))
        mismatch = client.post('/api/v1/auth/google/link', json={
            'id_token': 'valid-google-id-token',
        }, headers={'X-CSRF-Token': client.cookies.get('csrf_token')})
        assert mismatch.status_code == 400
        assert mismatch.json()['error']['code'] == 'EMAIL_MISMATCH'
        assert client.get('/api/v1/auth/me').status_code == 200

        stub_verified_token(monkeypatch, google_info(email='link@example.test', sub='sub-link'))
        linked = client.post('/api/v1/auth/google/link', json={
            'id_token': 'valid-google-id-token',
        }, headers={'X-CSRF-Token': client.cookies.get('csrf_token')})
        assert linked.status_code == 200, linked.text
        assert linked.json()['linked'] is True
        assert linked.json()['google_linked'] is True
        assert linked.json()['has_password'] is True
        assert client.get('/api/v1/auth/me').status_code == 200

        async with factory() as session:
            identity = await session.scalar(select(UserIdentity).where(
                UserIdentity.user_id == user_id))
            assert identity is not None and identity.provider_subject == 'sub-link'
        assert 'GOOGLE_LINKED' in await audit_actions(factory, user_id)

        # The same Google subject cannot be attached to a second user.
        other_login = password_login(client, 'other@example.test', 'Google-Test-Password-2026')
        assert other_login.status_code == 200
        duplicate = client.post('/api/v1/auth/google/link', json={
            'id_token': 'valid-google-id-token',
        }, headers={'X-CSRF-Token': client.cookies.get('csrf_token')})
        assert duplicate.status_code == 400  # token email does not match other@example.test
        stub_verified_token(monkeypatch, google_info(email='other@example.test', sub='sub-link'))
        duplicate = client.post('/api/v1/auth/google/link', json={
            'id_token': 'valid-google-id-token',
        }, headers={'X-CSRF-Token': client.cookies.get('csrf_token')})
        assert duplicate.status_code == 409
        assert duplicate.json()['error']['code'] == 'GOOGLE_ALREADY_LINKED'
        assert client.get('/api/v1/auth/me').status_code == 200
        await engine.dispose()

    asyncio.run(run())


def test_identities_and_unlink_when_password_exists(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        user_id = await seed_user(factory, email='unlink@example.test',
                                  role=Role.AICTE_OFFICIAL.value)
        await link_identity(factory, user_id, email='unlink@example.test')
        assert client.get('/api/v1/auth/identities').status_code == 401
        assert password_login(client, 'unlink@example.test',
                              'Google-Test-Password-2026').status_code == 200

        status = client.get('/api/v1/auth/identities')
        assert status.status_code == 200
        assert status.json() == {
            'google_linked': True, 'google_email': 'unlink@example.test',
            'has_password': True, 'provider': 'google',
        }

        no_csrf = client.delete('/api/v1/auth/google/link')
        assert no_csrf.status_code == 403
        assert client.get('/api/v1/auth/identities').json()['google_linked'] is True

        unlinked = client.delete('/api/v1/auth/google/link', headers={
            'X-CSRF-Token': client.cookies.get('csrf_token'),
        })
        assert unlinked.status_code == 200, unlinked.text
        assert unlinked.json()['unlinked'] is True
        assert unlinked.json()['google_linked'] is False
        assert client.get('/api/v1/auth/identities').json()['google_linked'] is False
        async with factory() as session:
            assert await session.scalar(select(UserIdentity).where(
                UserIdentity.user_id == user_id)) is None
        assert 'GOOGLE_UNLINKED' in await audit_actions(factory, user_id)
        await engine.dispose()

    asyncio.run(run())


def test_unlink_google_is_blocked_when_it_is_the_only_login_method(monkeypatch):
    async def run():
        engine, factory, client, _emails = await setup_env(monkeypatch)
        user_id = await seed_user(factory, email='google-only@example.test',
                                  role=Role.AICTE_OFFICIAL.value, password=None)
        await link_identity(factory, user_id, email='google-only@example.test')
        stub_verified_token(monkeypatch, google_info(email='google-only@example.test'))
        assert google_login(client, portal='official').status_code == 200

        identities = client.get('/api/v1/auth/identities')
        assert identities.json()['google_linked'] is True
        assert identities.json()['has_password'] is False

        rejected = client.delete('/api/v1/auth/google/link', headers={
            'X-CSRF-Token': client.cookies.get('csrf_token'),
        })
        assert rejected.status_code == 409
        assert rejected.json()['error']['code'] == 'LAST_LOGIN_METHOD'
        async with factory() as session:
            assert await session.scalar(select(UserIdentity).where(
                UserIdentity.user_id == user_id)) is not None
        await engine.dispose()

    asyncio.run(run())
