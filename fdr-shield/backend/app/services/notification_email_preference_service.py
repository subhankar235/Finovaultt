"""User-isolated email destination settings and custom-address verification."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidStateTransition
from app.models.notification_preference import NotificationEmailPreference
from app.models.user import User
from app.services import audit_service


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _as_utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def get_settings(session: AsyncSession, user: User) -> dict:
    preference = await session.scalar(select(NotificationEmailPreference).where(
        NotificationEmailPreference.user_id == user.id,
    ))
    mode = preference.recipient_mode if preference else 'account'
    is_verified = bool(preference and preference.custom_email_verified_at)
    return {
        'account_email': user.email,
        'recipient_mode': mode,
        'custom_email': preference.custom_email if preference else None,
        'custom_email_verified': is_verified,
        'selected_recipient': (
            preference.custom_email if mode == 'custom' and is_verified else user.email
        ),
    }


async def set_preference(
    session: AsyncSession, user: User, mode: str, custom_email: str | None, ip: str,
) -> tuple[dict, str | None]:
    custom = custom_email.strip().casefold() if custom_email else None
    if mode == 'custom' and not custom:
        raise InvalidStateTransition('Enter the custom email address to continue.')
    if mode == 'account':
        custom = None

    row = await session.scalar(select(NotificationEmailPreference).where(
        NotificationEmailPreference.user_id == user.id,
    ).with_for_update())
    before = {
        'mode': row.recipient_mode if row else 'account',
        'custom_email': row.custom_email if row else None,
        'verified': bool(row and row.custom_email_verified_at),
    }
    if row is None:
        row = NotificationEmailPreference(user_id=user.id, recipient_mode='account')
        session.add(row)
        await session.flush()

    token = None
    if mode == 'custom' and (row.custom_email != custom or not row.custom_email_verified_at):
        token = secrets.token_urlsafe(32)
        row.custom_email = custom
        row.custom_email_verified_at = None
        row.verification_token_hash = _hash_token(token)
        row.verification_expires_at = datetime.now(timezone.utc) + timedelta(minutes=20)
    row.recipient_mode = mode
    if mode == 'account':
        row.custom_email = None
        row.custom_email_verified_at = None
        row.verification_token_hash = None
        row.verification_expires_at = None
    await session.flush()
    await audit_service.record(
        session, user.id, 'notification_email_preference', row.id,
        'NOTIFICATION_EMAIL_PREFERENCE_UPDATED', ip,
        {'recipient': [before, {'mode': mode, 'custom_email': custom,
                                'verification_required': bool(token)}]},
    )
    await session.commit()
    return await get_settings(session, user), token


async def verify_custom_email(
    session: AsyncSession, user: User, token: str, ip: str,
) -> dict:
    row = await session.scalar(select(NotificationEmailPreference).where(
        NotificationEmailPreference.user_id == user.id,
    ).with_for_update())
    now = datetime.now(timezone.utc)
    expires_at = _as_utc(row.verification_expires_at) if row else None
    if (
        row is None or not row.verification_token_hash
        or not secrets.compare_digest(row.verification_token_hash, _hash_token(token))
        or not expires_at
        or expires_at <= now
    ):
        raise InvalidStateTransition('The email verification link is invalid or expired.')
    row.custom_email_verified_at = now
    row.verification_token_hash = None
    row.verification_expires_at = None
    await audit_service.record(
        session, user.id, 'notification_email_preference', row.id,
        'CUSTOM_NOTIFICATION_EMAIL_VERIFIED', ip,
        {'custom_email_verified': [False, True]},
    )
    await session.commit()
    return await get_settings(session, user)


async def verify_token(session: AsyncSession, token: str) -> dict:
    """Verify an email link using its high-entropy bearer token, without a login session."""
    row = await session.scalar(select(NotificationEmailPreference).where(
        NotificationEmailPreference.verification_token_hash == _hash_token(token),
    ).with_for_update())
    now = datetime.now(timezone.utc)
    expires_at = _as_utc(row.verification_expires_at) if row else None
    if row is None or not expires_at or expires_at <= now:
        raise InvalidStateTransition('The email verification link is invalid or expired.')
    row.custom_email_verified_at = now
    row.verification_token_hash = None
    row.verification_expires_at = None
    await audit_service.record(
        session, row.user_id, 'notification_email_preference', row.id,
        'CUSTOM_NOTIFICATION_EMAIL_VERIFIED', '',
        {'custom_email_verified': [False, True]},
    )
    await session.commit()
    return {'verified': True}


async def resolve_recipient(session: AsyncSession, user_id: int) -> str | None:
    """Resolve an email only from the owning user and that user's saved preference."""
    user = await session.get(User, user_id)
    if user is None:
        return None
    preference = await session.scalar(select(NotificationEmailPreference).where(
        NotificationEmailPreference.user_id == user_id,
    ))
    if (
        preference and preference.recipient_mode == 'custom'
        and preference.custom_email and preference.custom_email_verified_at
    ):
        return preference.custom_email
    return user.email
