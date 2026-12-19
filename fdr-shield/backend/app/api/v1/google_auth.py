"""Google Sign-In authentication endpoint.

Integrates Google ID-token verification with the existing custom JWT session
system. Both email/password and Google login lead into the same authenticated
application session (same cookies, same JWT, same RBAC).
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.deps import get_client_ip, get_current_user
from app.core.exceptions import AuthError
from app.core.cookies import set_session_cookies, clear_session_cookies
from app.schemas.auth import GoogleAuthRequest, GoogleAuthResponse
from app.services import google_auth_service

router = APIRouter()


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
    try:
        result = await google_auth_service.authenticate_google(
            session,
            body.id_token,
            body.portal,
            ip=get_client_ip(request),
            user_agent=request.headers.get('user-agent'),
        )
    except AuthError as exc:
        clear_session_cookies(response)
        raise
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception('google_login_unexpected_error')
        clear_session_cookies(response)
        raise AuthError('Google authentication failed. Please try again.') from exc

    # Set the same session cookies as manual login
    csrf = set_session_cookies(response, result)
    return {
        'mfa_required': False,
        'user': result['user'],
        'csrf_token': csrf,
        'provider': result.get('provider'),
    }


@router.post('/google/link')
async def google_link(
    body: GoogleAuthRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    current_user=Depends(get_current_user),
):
    """Link a verified Google account to the currently authenticated user.

    Requires an existing session (manual or Google). Verifies that the Google
    email matches the user's email before linking.
    """
    try:
        result = await google_auth_service.link_google_to_existing_user(
            session, current_user, body.id_token,
            ip=get_client_ip(request),
            user_agent=request.headers.get('user-agent'),
        )
    except AuthError as exc:
        clear_session_cookies(response)
        raise
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception('google_link_unexpected_error')
        clear_session_cookies(response)
        raise AuthError('Google account linking failed. Please try again.') from exc

    return result
