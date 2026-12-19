"""Google Sign-In authentication using official Google ID-token verification.

This service integrates with the existing custom JWT authentication system.
After a Google ID token is verified, the user's existing application session
(JWT cookies) is created exactly as for manual email/password login.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional

from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.enums import AccountStatus, Role
from app.core.exceptions import AuthError, RateLimitError
from app.core.security import create_access_token, hash_token
from app.models.user import User
from app.models.user_identity import UserIdentity
from app.models.auth_records import RefreshToken, LoginAttempt
from app.services.audit_service import record
from starlette.concurrency import run_in_threadpool

from app.integrations.email_client import send_email
from app.services.auth_service import user_public

logger = logging.getLogger(__name__)

GOOGLE_PROVIDER = 'google'

# Token types returned by Google's tokeninfo endpoint
GOOGLE_ISSUERS = {'https://accounts.google.com', 'accounts.google.com'}

GENERIC_INVALID = 'Invalid Google authentication.'


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class GoogleAuthError(AuthError):
    """Google authentication error with optional structured details for the frontend."""

    def __init__(self, message: str, *, code: str = 'GOOGLE_AUTH_FAILED',
                 details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


async def _log_google_attempt(session: AsyncSession, email: str, portal: str,
                              success: bool, reason: str | None,
                              ip: str | None, user_agent: str | None) -> None:
    session.add(LoginAttempt(email_attempted=email or '', portal=portal,
                             success=success, failure_reason=reason,
                             ip_address=ip, user_agent=(user_agent or '')[:500],
                             created_at=utcnow()))


async def _check_rate(session: AsyncSession, email: str, ip: str | None) -> None:
    since = utcnow() - timedelta(minutes=10)
    email_count = await session.scalar(select(func.count(LoginAttempt.id)).where(
        LoginAttempt.email_attempted == email, LoginAttempt.success.is_(False),
        LoginAttempt.created_at >= since))
    ip_count = await session.scalar(select(func.count(LoginAttempt.id)).where(
        LoginAttempt.ip_address == ip, LoginAttempt.success.is_(False),
        LoginAttempt.created_at >= since))
    if (email_count or 0) >= 10 or (ip_count or 0) >= 20:
        raise RateLimitError('Too many attempts. Try again later.')


async def verify_google_id_token(id_token_value: str) -> dict:
    """Verify a Google ID token using the official Google auth library.

    Returns the verified ID info dict on success, or raises GoogleAuthError.
    """
    settings = get_settings()
    client_id = settings.google_client_id
    if not client_id:
        raise GoogleAuthError(
            'Google authentication is not configured on the server.',
            code='GOOGLE_NOT_CONFIGURED',
        )

    try:
        # google_requests.Request() is the official transport for verification
        request = google_requests.Request()
        id_info = google_id_token.verify_oauth2_token(
            id_token_value, request, audience=client_id)
    except ValueError as exc:
        logger.info('google_id_token_invalid', extra={
            'failure_category': 'invalid_token',
            'error': str(exc)[:200],
        })
        raise GoogleAuthError('Invalid Google ID token.',
                              code='INVALID_TOKEN') from exc
    except Exception as exc:
        logger.exception('google_id_token_verification_failed')
        raise GoogleAuthError('Google token verification failed.',
                              code='VERIFICATION_FAILED') from exc

    # Validate issuer
    issuer = id_info.get('iss')
    if issuer not in GOOGLE_ISSUERS:
        raise GoogleAuthError('Invalid Google token issuer.',
                              code='INVALID_ISSUER')

    # Validate expiration (the library already checks exp, but be explicit)
    exp = id_info.get('exp')
    if exp and datetime.fromtimestamp(exp, tz=timezone.utc) <= utcnow():
        raise GoogleAuthError('Google ID token has expired.',
                              code='TOKEN_EXPIRED')

    # Validate verified email
    if not id_info.get('email_verified'):
        raise GoogleAuthError('Google email is not verified.',
                              code='EMAIL_NOT_VERIFIED')

    return id_info


async def _complete_google_login(
    session: AsyncSession,
    user: User,
    portal: str,
    ip: str | None,
    user_agent: str | None,
) -> dict:
    """Complete a Google login by issuing the existing JWT session cookies.

    This mirrors auth_service._complete_login but without password rehashing
    (Google-only accounts have no password hash).
    """
    now = utcnow()
    user.failed_login_count = 0
    user.locked_until = None
    user.status = AccountStatus.ACTIVE.value
    user.is_active = True
    user.last_login_at = now
    family = str(uuid.uuid4())
    raw_refresh = secrets.token_urlsafe(48)
    cfg = get_settings()
    session.add(RefreshToken(user_id=user.id, token_hash=hash_token(raw_refresh),
        family_id=family, issued_at=now,
        expires_at=now + timedelta(days=cfg.refresh_token_days),
        ip_address=ip, user_agent=(user_agent or '')[:500]))
    await _log_google_attempt(session, user.email.lower(), portal, True, None, ip, user_agent)
    await record(session, user.id, 'user', user.id, 'LOGIN_SUCCESS', ip or '',
                 {'portal': [None, portal], 'provider': [None, GOOGLE_PROVIDER]})
    access = create_access_token(str(user.id), user.role,
                                 institution_id=user.institution_id,
                                 ver=user.session_version, sid=family)
    return {'access_token': access, 'refresh_token': raw_refresh,
            'user': user_public(user), 'mfa_required': False,
            'provider': GOOGLE_PROVIDER}


async def authenticate_google(
    session: AsyncSession,
    id_token_value: str,
    portal: str,
    ip: str | None = None,
    user_agent: str | None = None,
) -> dict:
    """Main entry point: verify Google ID token and create/return a session.

    Returns the same dict shape as a manual login so the frontend can reuse it.
    """
    # Normalize portal
    portal = (portal or '').strip()
    valid_portals = {'institution', 'official', 'admin'}
    if portal not in valid_portals:
        raise GoogleAuthError('Invalid portal.', code='INVALID_PORTAL')

    await _check_rate(session, '', ip)

    id_info = await verify_google_id_token(id_token_value)

    google_sub = id_info.get('sub')
    email = (id_info.get('email') or '').lower().strip()
    full_name = id_info.get('name') or ''

    if not google_sub or not email:
        raise GoogleAuthError('Google token missing required claims.',
                              code='MISSING_CLAIMS')

    # --- Scenario B: Existing Google-linked user ---
    identity = await session.scalar(select(UserIdentity).where(
        UserIdentity.provider == GOOGLE_PROVIDER,
        UserIdentity.provider_subject == google_sub,
    ))
    if identity:
        user = await session.get(User, identity.user_id)
        if not user:
            raise GoogleAuthError('Google identity is linked to a missing account.',
                                  code='IDENTITY_ORPHANED')
        return await _complete_google_login(session, user, portal, ip, user_agent)

    # --- Scenario C: Existing email/password user with matching email ---
    user = await session.scalar(select(User).where(
        func.lower(User.email) == email))
    if user:
        # Do not auto-link solely by email. Require secure linking via manual login.
        raise GoogleAuthError(
            'An account with this email already exists. Sign in with your password '
            'first, then link your Google account from account settings.',
            code='LINK_REQUIRED',
            details={'email': email, 'requires_password_link': True},
        )

    # --- Scenario A: New Google user ---
    # Apply the relevant portal's existing registration policy.
    # Never grant privileged roles automatically.
    portal_roles = {
        'institution': Role.INSTITUTION.value,
        'official': Role.AICTE_OFFICIAL.value,
        'admin': Role.ADMIN.value,
    }
    expected_role = portal_roles.get(portal)
    if expected_role is None:
        raise GoogleAuthError('Invalid portal for Google registration.',
                              code='INVALID_PORTAL')

    # Check for duplicate email (already handled above, but double-check race)
    if await session.scalar(select(User.id).where(func.lower(User.email) == email)):
        raise GoogleAuthError('An account with this email already exists.',
                              code='EMAIL_EXISTS')

    now = utcnow()

    # Institution users require institution details that Google doesn't provide
    if expected_role == Role.INSTITUTION.value:
        raise GoogleAuthError(
            'Institution accounts require institution details. Please register '
            'through the institution registration page first.',
            code='INSTITUTION_REQUIRED',
            details={'email': email},
        )

    # AICTE Official and Super Admin applications require approval
    status = AccountStatus.PENDING_APPROVAL.value
    is_active = False
    institution_id = None

    user = User(
        email=email,
        full_name=full_name,
        password_hash=None,  # No password for Google-only accounts
        role=expected_role,
        institution_id=institution_id,
        status=status,
        is_active=is_active,
        email_verified_at=now,  # Google email is pre-verified
        created_at=now,
        updated_at=now,
    )
    session.add(user)
    await session.flush()

    # Link the Google identity
    session.add(UserIdentity(
        user_id=user.id,
        provider=GOOGLE_PROVIDER,
        provider_subject=google_sub,
        provider_email=email,
        created_at=now,
        updated_at=now,
    ))
    await session.flush()

    await record(session, user.id, 'user', user.id,
                 'GOOGLE_REGISTERED', ip or '',
                 {'role': [None, user.role], 'status': [None, user.status],
                  'provider': [None, GOOGLE_PROVIDER]})
    await run_in_threadpool(
        send_email, user.email,
        'NidhiTrack Google account registered',
        f'<p>Your NidhiTrack account has been registered using Google Sign-In '
        f'({email}). It is awaiting administrator approval.</p>',
    )

    # Pending approval - cannot log in yet
    raise GoogleAuthError(
        'Your Google account has been registered and is awaiting administrator '
        'approval. You will be notified when you can sign in.',
        code='ACCOUNT_PENDING',
        details={'email': email},
    )


async def link_google_to_existing_user(
    session: AsyncSession,
    user: User,
    id_token_value: str,
    ip: str | None = None,
    user_agent: str | None = None,
) -> dict:
    """Link a verified Google account to an already-authenticated user.

    Used when a Google email matches an existing manual account and the user
    wants to add Google as a login method.
    """
    id_info = await verify_google_id_token(id_token_value)
    google_sub = id_info.get('sub')
    email = (id_info.get('email') or '').lower().strip()

    if not google_sub or not email:
        raise GoogleAuthError('Google token missing required claims.',
                              code='MISSING_CLAIMS')

    # Confirm the Google email matches the user's email
    if user.email.lower() != email:
        raise GoogleAuthError('Google account email does not match your account email.',
                              code='EMAIL_MISMATCH')

    # Check if this Google sub is already linked to another user
    existing_identity = await session.scalar(select(UserIdentity).where(
        UserIdentity.provider == GOOGLE_PROVIDER,
        UserIdentity.provider_subject == google_sub,
    ))
    if existing_identity and existing_identity.user_id != user.id:
        raise GoogleAuthError('This Google account is already linked to another user.',
                              code='GOOGLE_ALREADY_LINKED')

    # Check if this user already has a Google identity
    user_identity = await session.scalar(select(UserIdentity).where(
        UserIdentity.user_id == user.id,
        UserIdentity.provider == GOOGLE_PROVIDER,
    ))
    if user_identity:
        # Already linked - just update
        user_identity.provider_subject = google_sub
        user_identity.provider_email = email
        user_identity.updated_at = utcnow()
    else:
        session.add(UserIdentity(
            user_id=user.id,
            provider=GOOGLE_PROVIDER,
            provider_subject=google_sub,
            provider_email=email,
            created_at=utcnow(),
            updated_at=utcnow(),
        ))
    await session.flush()
    await record(session, user.id, 'user', user.id, 'GOOGLE_LINKED', ip or '',
                 {'provider': [None, GOOGLE_PROVIDER], 'email': [None, email]})
    return {'linked': True, 'email': email, 'provider': GOOGLE_PROVIDER}
