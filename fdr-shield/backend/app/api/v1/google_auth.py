"""Google Sign-In authentication endpoints.

Integrates Google ID-token verification with the existing custom JWT session
system. Both email/password and Google login lead into the same authenticated
application session (same cookies, same JWT, same RBAC).
"""

import logging

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cookies import (COOKIE_ACCESS, COOKIE_REFRESH, clear_session_cookies,
                              set_mfa_cookie, set_session_cookies)
from app.core.database import get_session
from app.core.deps import get_client_ip, get_current_user
from app.core.exceptions import AuthError, RateLimitError
from app.schemas.auth import GoogleAuthRequest, GoogleAuthResponse, GoogleLinkRequest
from app.services import auth_service, google_auth_service
from app.services.google_auth_service import GoogleAuthError

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post('/google', response_model=GoogleAuthResponse)
async def google_login(
    body: GoogleAuthRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
):
    """Verify a Google ID token and issue the existing application JWT session.

    The ID token is verified using Google's official library. On success, the
    same access/refresh JWT cookies are set as for manual email/password login.
    """
    ip = get_client_ip(request)
    try:
        # Mirror password login: a new shared session replaces any previous one.
        await auth_service.logout(
            session,
            request.cookies.get(COOKIE_REFRESH),
            request.cookies.get(COOKIE_ACCESS),
            ip,
        )
        result = await google_auth_service.authenticate_google(
            session,
            body.id_token,
            body.portal,
            ip=ip,
            user_agent=request.headers.get('user-agent'),
        )
    except (GoogleAuthError, RateLimitError, AuthError):
        # Persist failed-attempt logs, audit events, and pending registrations.
        await session.commit()
        clear_session_cookies(response)
        raise
    except Exception as exc:
        logger.exception('google_login_unexpected_error')
        clear_session_cookies(response)
        raise AuthError('Google authentication failed. Please try again.') from exc

    if result.get('mfa_required'):
        # Do not leave a previous account's access cookie alongside the MFA challenge.
        clear_session_cookies(response)
        csrf = set_mfa_cookie(response, result['mfa_token'])
        return {
            'mfa_required': True,
            'user': None,
            'csrf_token': csrf,
            'provider': result.get('provider'),
        }

    csrf = set_session_cookies(response, result)
    return {
        'mfa_required': False,
        'user': result['user'],
        'csrf_token': csrf,
        'provider': result.get('provider'),
    }


@router.post('/google/link')
async def google_link(
    body: GoogleLinkRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    current_user=Depends(get_current_user),
):
    """Link a verified Google account to the currently authenticated user.

    Requires an existing session (manual or Google). Verifies that the Google
    email matches the user's email before linking. A failed link never clears
    the user's existing application session.
    """
    try:
        return await google_auth_service.link_google_to_existing_user(
            session, current_user, body.id_token,
            ip=get_client_ip(request),
            user_agent=request.headers.get('user-agent'),
        )
    except (GoogleAuthError, RateLimitError, AuthError):
        raise
    except Exception as exc:
        logger.exception('google_link_unexpected_error')
        raise GoogleAuthError(
            'Google account linking failed. Please try again.',
            code='GOOGLE_LINK_FAILED',
            status_code=500,
        ) from exc


async def _unlink_google(request: Request, session: AsyncSession, current_user) -> dict:
    return await google_auth_service.unlink_google_from_user(
        session, current_user, ip=get_client_ip(request),
    )


@router.delete('/google/link')
async def google_unlink(
    request: Request,
    session: AsyncSession = Depends(get_session),
    current_user=Depends(get_current_user),
):
    """Unlink Google from the current account when another login method exists."""
    return await _unlink_google(request, session, current_user)


@router.post('/google/unlink')
async def google_unlink_compat(
    request: Request,
    session: AsyncSession = Depends(get_session),
    current_user=Depends(get_current_user),
):
    """Compatibility alias for clients that cannot send DELETE with CSRF."""
    return await _unlink_google(request, session, current_user)


@router.get('/identities')
async def google_identities(
    session: AsyncSession = Depends(get_session),
    current_user=Depends(get_current_user),
):
    """Return linked sign-in methods for the account security screen."""
    return await google_auth_service.get_identity_status(session, current_user)
