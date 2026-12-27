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

from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.enums import AccountStatus, Role
from app.core.exceptions import AuthError, RateLimitError
from app.core.security import create_access_token, hash_token
from app.models.institution import Institution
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

PORTAL_ROLES = {
    'institution': Role.INSTITUTION.value,
    'official': Role.AICTE_OFFICIAL.value,
    'admin': Role.ADMIN.value,
}

STATUS_MESSAGES = {
    AccountStatus.PENDING_EMAIL_VERIFY.value: 'Your registration is awaiting administrator approval.',
    AccountStatus.PENDING_APPROVAL.value: 'Your registration is awaiting administrator approval.',
    AccountStatus.REJECTED.value: 'This application was not approved. Contact a Super Admin for assistance.',
    AccountStatus.SUSPENDED.value: 'This account is temporarily suspended. Contact a Super Admin for assistance.',
    AccountStatus.DISABLED.value: 'This account is disabled. Contact a Super Admin for assistance.',
    AccountStatus.LOCKED.value: 'This account is temporarily locked. Try again later or contact a Super Admin.',
    AccountStatus.INVITED.value: 'This account has not been activated. Contact a Super Admin for assistance.',
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class GoogleAuthError(AuthError):
    """Google authentication error with optional structured details for the frontend."""

    def __init__(self, message: str, *, code: str = 'GOOGLE_AUTH_FAILED',
                 details: dict | None = None, status_code: int = 401):
        super().__init__(message)
        self.code = code
        self.details = details or {}
        self.status_code = status_code


def _allowed_signup_domains() -> set[str]:
    raw = getattr(get_settings(), 'google_official_signup_domains', '') or ''
    return {part.strip().lower().lstrip('@') for part in raw.split(',') if part.strip()}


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


def _log_rejected(email: str, portal: str, ip: str | None, reason: str) -> None:
    # Never include tokens, authorization headers, or full ID-token claims.
    logger.info('google_auth_rejected', extra={
        'email': email or '',
        'portal': portal or '',
        'ip': ip or '',
        'failure_category': reason,
    })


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


async def _validate_google_account(
    session: AsyncSession,
    user: User,
    expected_role: str,
    portal: str,
    ip: str | None,
    user_agent: str | None,
) -> None:
    """Apply the same account-state checks as password login before issuing a session."""
    now = utcnow()
    email = (user.email or '').lower()

    if user.role != expected_role:
        await _log_google_attempt(session, email, portal, False, 'WRONG_PORTAL', ip, user_agent)
        await record(session, user.id, 'auth', user.id, 'LOGIN_FAILURE', ip or '', {
            'portal': [None, portal],
            'reason': [None, 'WRONG_PORTAL'],
            'provider': [None, GOOGLE_PROVIDER],
        })
        _log_rejected(email, portal, ip, 'WRONG_PORTAL')
        raise GoogleAuthError(
            'This account is not registered for the selected portal.',
            code='WRONG_PORTAL',
            details={'portal': portal},
        )

    locked_until_future = bool(user.locked_until and _aware(user.locked_until) > now)
    if user.status != AccountStatus.ACTIVE.value or not user.is_active or locked_until_future:
        reason = 'ACCOUNT_LOCKED' if locked_until_future and user.status == AccountStatus.ACTIVE.value else user.status
        await _log_google_attempt(session, email, portal, False, reason, ip, user_agent)
        await record(session, user.id, 'auth', user.id, 'LOGIN_BLOCKED_BY_ACCOUNT_STATUS', ip or '', {
            'status': [None, user.status],
            'role': [None, user.role],
            'provider': [None, GOOGLE_PROVIDER],
        })
        _log_rejected(email, portal, ip, reason)
        message = STATUS_MESSAGES.get(
            user.status,
            'This account is temporarily locked. Try again later or contact a Super Admin.'
            if locked_until_future else
            'This account is inactive. Contact a Super Admin.',
        )
        raise GoogleAuthError(message, code='ACCOUNT_STATUS', status_code=403,
                              details={'status': user.status})

    if user.role == Role.INSTITUTION.value:
        institution_status = await session.scalar(
            select(Institution.status).where(Institution.id == user.institution_id))
        if institution_status != 'active':
            await _log_google_attempt(session, email, portal, False, 'INACTIVE_INSTITUTION', ip, user_agent)
            await record(session, user.id, 'auth', user.id, 'LOGIN_BLOCKED_BY_ACCOUNT_STATUS', ip or '', {
                'institution_status': [None, institution_status],
                'role': [None, user.role],
                'provider': [None, GOOGLE_PROVIDER],
            })
            _log_rejected(email, portal, ip, 'INACTIVE_INSTITUTION')
            raise GoogleAuthError(
                'Your institution account is not active. Contact an administrator for assistance.',
                code='INSTITUTION_INACTIVE',
                status_code=403,
                details={'institution_status': institution_status},
            )


async def _complete_google_login(
    session: AsyncSession,
    user: User,
    portal: str,
    ip: str | None,
    user_agent: str | None,
) -> dict:
    """Complete a Google login by issuing the existing JWT session cookies.

    Account eligibility is validated before this function is called. This helper
    never reactivates a suspended, disabled, pending, or locked account.
    """
    now = utcnow()
    user.failed_login_count = 0
    user.locked_until = None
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
    logger.info('google_auth_succeeded', extra={
        'user_id': user.id, 'email': user.email.lower(),
        'portal': portal, 'ip': ip or '',
    })
    return {'access_token': access, 'refresh_token': raw_refresh,
            'user': user_public(user), 'mfa_required': False,
            'provider': GOOGLE_PROVIDER}


def _mfa_challenge(user: User, email: str, portal: str, ip: str | None,
                   user_agent: str | None) -> dict:
    return {
        'mfa_required': True,
        'mfa_token': create_access_token(str(user.id), user.role, 5,
                                         token_type='mfa', mfa_pending=True,
                                         portal=user.role),
        'provider': GOOGLE_PROVIDER,
        'email': email,
    }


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
    if portal not in PORTAL_ROLES:
        raise GoogleAuthError('Invalid portal.', code='INVALID_PORTAL')

    await _check_rate(session, '', ip)

    id_info = await verify_google_id_token(id_token_value)

    google_sub = id_info.get('sub')
    email = (id_info.get('email') or '').lower().strip()
    full_name = id_info.get('name') or ''

    if not google_sub or not email:
        raise GoogleAuthError('Google token missing required claims.',
                              code='MISSING_CLAIMS')

    await _check_rate(session, email, ip)

    expected_role = PORTAL_ROLES[portal]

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

        await _validate_google_account(session, user, expected_role, portal, ip, user_agent)

        if identity.provider_email != email:
            previous_email = identity.provider_email
            identity.provider_email = email
            identity.updated_at = utcnow()
            await session.flush()
            await record(session, user.id, 'user', user.id, 'GOOGLE_EMAIL_UPDATED', ip or '', {
                'provider_email': [previous_email, email],
                'provider': [None, GOOGLE_PROVIDER],
            })

        if user.totp_secret or user.mfa_secret_enc:
            await _log_google_attempt(session, email, portal, False, 'MFA_REQUIRED', ip, user_agent)
            logger.info('google_auth_mfa_required', extra={
                'user_id': user.id, 'email': email, 'portal': portal, 'ip': ip or '',
            })
            return _mfa_challenge(user, email, portal, ip, user_agent)

        return await _complete_google_login(session, user, portal, ip, user_agent)

    # --- Scenario C: Existing email/password user with matching email ---
    user = await session.scalar(select(User).where(
        func.lower(User.email) == email))
    if user:
        # Do not auto-link solely by email. Require secure linking via manual login.
        await _log_google_attempt(session, email, portal, False, 'LINK_REQUIRED', ip, user_agent)
        await record(session, user.id, 'auth', user.id, 'LOGIN_FAILURE', ip or '', {
            'portal': [None, portal], 'reason': [None, 'LINK_REQUIRED'],
            'provider': [None, GOOGLE_PROVIDER],
        })
        _log_rejected(email, portal, ip, 'LINK_REQUIRED')
        raise GoogleAuthError(
            'An account with this email already exists. Sign in with your password '
            'first, then link your Google account from account settings.',
            code='LINK_REQUIRED',
            details={'email': email, 'requires_password_link': True},
        )

    # --- Scenario A: New Google user ---
    # Institution users require institution details that Google doesn't provide
    if expected_role == Role.INSTITUTION.value:
        await _log_google_attempt(session, email, portal, False, 'INSTITUTION_REQUIRED', ip, user_agent)
        _log_rejected(email, portal, ip, 'INSTITUTION_REQUIRED')
        raise GoogleAuthError(
            'Institution accounts require institution details. Please register '
            'through the institution registration page first.',
            code='INSTITUTION_REQUIRED',
            details={'email': email},
        )

    allowed_domains = _allowed_signup_domains()
    if allowed_domains:
        domain = email.rsplit('@', 1)[-1]
        if domain not in allowed_domains:
            await _log_google_attempt(session, email, portal, False, 'EMAIL_DOMAIN_NOT_ALLOWED', ip, user_agent)
            await record(session, None, 'auth', 0, 'LOGIN_FAILURE', ip or '', {
                'portal': [None, portal],
                'reason': [None, 'EMAIL_DOMAIN_NOT_ALLOWED'],
                'provider': [None, GOOGLE_PROVIDER],
            })
            _log_rejected(email, portal, ip, 'EMAIL_DOMAIN_NOT_ALLOWED')
            raise GoogleAuthError(
                'Google sign-up for this portal is restricted to approved email domains.',
                code='EMAIL_DOMAIN_NOT_ALLOWED',
                status_code=403,
                details={'email': email},
            )

    now = utcnow()
    # AICTE Official and Super Admin applications require approval
    status = AccountStatus.PENDING_APPROVAL.value
    is_active = False
    institution_id = None

    user = User(
        email=email,
        full_name=full_name or email.split('@', 1)[0],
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

    await _log_google_attempt(session, email, portal, False, 'ACCOUNT_PENDING', ip, user_agent)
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
    logger.info('google_auth_registered_pending', extra={
        'user_id': user.id, 'email': email, 'portal': portal, 'ip': ip or '',
    })

    # Pending approval - cannot log in yet
    raise GoogleAuthError(
        'Your Google account has been registered and is awaiting administrator '
        'approval. You will be notified when you can sign in.',
        code='ACCOUNT_PENDING',
        details={'email': email},
    )


async def get_identity_status(session: AsyncSession, user: User) -> dict:
    """Return the user's linked sign-in methods for the Account Security page."""
    identity = await session.scalar(select(UserIdentity).where(
        UserIdentity.user_id == user.id,
        UserIdentity.provider == GOOGLE_PROVIDER,
    ))
    return {
        'google_linked': identity is not None,
        'google_email': identity.provider_email if identity else None,
        'has_password': bool(user.password_hash),
        'provider': GOOGLE_PROVIDER,
    }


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
    now = utcnow()
    if user.status != AccountStatus.ACTIVE.value or not user.is_active or (
            user.locked_until and _aware(user.locked_until) > now):
        raise GoogleAuthError('Your account must be active to link Google.',
                              code='ACCOUNT_STATUS', status_code=403,
                              details={'status': user.status})
    if user.role == Role.INSTITUTION.value:
        institution_status = await session.scalar(
            select(Institution.status).where(Institution.id == user.institution_id))
        if institution_status != 'active':
            raise GoogleAuthError('Your institution account must be active to link Google.',
                                  code='INSTITUTION_INACTIVE', status_code=403)

    id_info = await verify_google_id_token(id_token_value)
    google_sub = id_info.get('sub')
    email = (id_info.get('email') or '').lower().strip()

    if not google_sub or not email:
        raise GoogleAuthError('Google token missing required claims.',
                              code='MISSING_CLAIMS', status_code=400)

    # Confirm the Google email matches the user's email
    if (user.email or '').lower() != email:
        raise GoogleAuthError('Google account email does not match your account email.',
                              code='EMAIL_MISMATCH', details={'email': email},
                              status_code=400)

    # Check if this Google sub is already linked to another user
    existing_identity = await session.scalar(select(UserIdentity).where(
        UserIdentity.provider == GOOGLE_PROVIDER,
        UserIdentity.provider_subject == google_sub,
    ))
    if existing_identity and existing_identity.user_id != user.id:
        raise GoogleAuthError('This Google account is already linked to another user.',
                              code='GOOGLE_ALREADY_LINKED', status_code=409)

    # Check if this user already has a Google identity
    user_identity = await session.scalar(select(UserIdentity).where(
        UserIdentity.user_id == user.id,
        UserIdentity.provider == GOOGLE_PROVIDER,
    ))
    if user_identity:
        # Already linked - keep provider claims fresh and return idempotently.
        user_identity.provider_subject = google_sub
        user_identity.provider_email = email
        user_identity.updated_at = now
    else:
        session.add(UserIdentity(
            user_id=user.id,
            provider=GOOGLE_PROVIDER,
            provider_subject=google_sub,
            provider_email=email,
            created_at=now,
            updated_at=now,
        ))
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise GoogleAuthError('This Google account is already linked to another user.',
                              code='GOOGLE_ALREADY_LINKED', status_code=409) from exc
    await record(session, user.id, 'user', user.id, 'GOOGLE_LINKED', ip or '',
                 {'provider': [None, GOOGLE_PROVIDER], 'email': [None, email]})
    logger.info('google_auth_linked', extra={
        'user_id': user.id, 'email': email, 'ip': ip or '',
    })
    return {
        'linked': True,
        'google_linked': True,
        'google_email': email,
        'email': email,
        'provider': GOOGLE_PROVIDER,
        'has_password': bool(user.password_hash),
    }


async def unlink_google_from_user(
    session: AsyncSession,
    user: User,
    ip: str | None = None,
) -> dict:
    """Remove Google as a sign-in method when a password remains available."""
    if not user.password_hash:
        raise GoogleAuthError(
            'Google is your only sign-in method. Set a password before unlinking Google.',
            code='LAST_LOGIN_METHOD',
            status_code=409,
            details={'has_password': False},
        )

    identity = await session.scalar(select(UserIdentity).where(
        UserIdentity.user_id == user.id,
        UserIdentity.provider == GOOGLE_PROVIDER,
    ))
    unlinked = False
    if identity:
        await session.delete(identity)
        await session.flush()
        await record(session, user.id, 'user', user.id, 'GOOGLE_UNLINKED', ip or '',
                     {'provider': [GOOGLE_PROVIDER, None]})
        logger.info('google_auth_unlinked', extra={
            'user_id': user.id, 'email': (user.email or '').lower(), 'ip': ip or '',
        })
        unlinked = True

    return {
        'unlinked': unlinked,
        'google_linked': False,
        'google_email': None,
        'has_password': True,
        'provider': GOOGLE_PROVIDER,
    }
