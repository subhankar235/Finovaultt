"""User-isolated email destination settings and custom-address verification."""
import hashlib
import secrets
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import InvalidStateTransition, VerificationTokenError
from app.core.config import get_settings as get_app_settings
from app.models.notification_preference import NotificationEmailPreference
from app.models.user import User
from app.services import audit_service

logger = logging.getLogger(__name__)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _as_utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _request_id() -> str | None:
    try:
        from app.core.request_context import request_id_context
        return request_id_context.get()
    except LookupError:
        return None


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
        if row.verification_token_hash:
            row.verification_replaced_token_hash = row.verification_token_hash
        token = secrets.token_urlsafe(32)
        row.custom_email = custom
        row.custom_email_verified_at = None
        row.verification_token_hash = _hash_token(token)
        created_at = datetime.now(timezone.utc)
        row.verification_created_at = created_at
        row.verification_expires_at = (
            created_at
            + timedelta(minutes=get_app_settings().notification_email_verification_minutes)
        )
        logger.info(
            'notification_email_verification_created',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': row.verification_token_hash[:12],
                'token_created_at': created_at.isoformat(),
                'token_expiry_at': row.verification_expires_at.isoformat(),
            },
        )
    row.recipient_mode = mode
    if mode == 'account':
        row.custom_email = None
        row.custom_email_verified_at = None
        row.verification_token_hash = None
        row.verification_replaced_token_hash = None
        row.verification_created_at = None
        row.verification_expires_at = None
    await session.flush()
    await audit_service.record(
        session, user.id, 'notification_email_preference', row.id,
        'NOTIFICATION_EMAIL_PREFERENCE_UPDATED', ip,
        {'recipient': [before, {'mode': mode, 'custom_email': custom,
                                'verification_required': bool(token)}]},
    )
    try:
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        logger.exception(
            'notification_email_verification_database_error',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': row.verification_token_hash[:12] if row.verification_token_hash else None,
                'database_lookup_result': 'commit_failed',
            },
        )
        raise VerificationTokenError(
            'DATABASE_ERROR',
            'Verification could not be saved. Please retry.',
        ) from exc
    return await get_settings(session, user), token


async def verify_custom_email(
    session: AsyncSession, user: User, token: str, ip: str,
) -> dict:
    row = await session.scalar(select(NotificationEmailPreference).where(
        NotificationEmailPreference.user_id == user.id,
    ).with_for_update())
    now = datetime.now(timezone.utc)
    expires_at = _as_utc(row.verification_expires_at) if row else None
    token_hash = _hash_token(token)
    token_fingerprint = token_hash[:12]
    if row and secrets.compare_digest(row.verification_token_hash or '', token_hash):
        if row.custom_email_verified_at:
            logger.info(
                'notification_email_verification_already_verified',
                extra={'user_id': row.user_id, 'token_fingerprint': token_fingerprint},
            )
            return await get_settings(session, user)
    if (
        row is None or not row.verification_token_hash
        or not secrets.compare_digest(row.verification_token_hash, token_hash)
        or not expires_at
        or expires_at <= now
    ):
        logger.warning(
            'notification_email_verification_rejected',
            extra={
                'user_id': user.id,
                'token_fingerprint': token_fingerprint,
                'row_present': row is not None,
                'expired': bool(expires_at and expires_at <= now),
            },
        )
        raise InvalidStateTransition('The email verification link is invalid or expired.')
    row.custom_email_verified_at = now
    row.verification_expires_at = None
    await audit_service.record(
        session, user.id, 'notification_email_preference', row.id,
        'CUSTOM_NOTIFICATION_EMAIL_VERIFIED', ip,
        {'custom_email_verified': [False, True]},
    )
    await session.commit()
    return await get_settings(session, user)


async def inspect_token(session: AsyncSession, token: str) -> dict:
    """Read-only status lookup for the verification confirmation page."""
    token_hash = _hash_token(token)
    token_fingerprint = token_hash[:12]
    try:
        row = await session.scalar(select(NotificationEmailPreference).where(
            NotificationEmailPreference.verification_token_hash == token_hash,
        ))
    except SQLAlchemyError as exc:
        logger.exception(
            'notification_email_verification_database_error',
            extra={
                'request_id': _request_id(),
                'token_fingerprint': token_fingerprint,
                'database_lookup_result': 'error',
            },
        )
        raise VerificationTokenError(
            'DATABASE_ERROR',
            'Verification is temporarily unavailable. Please retry shortly.',
        ) from exc
    if row is None:
        try:
            replaced = await session.scalar(select(NotificationEmailPreference).where(
                NotificationEmailPreference.verification_replaced_token_hash == token_hash,
            ))
        except SQLAlchemyError as exc:
            raise VerificationTokenError(
                'DATABASE_ERROR',
                'Verification is temporarily unavailable. Please retry shortly.',
            ) from exc
        if replaced is not None:
            logger.warning(
                'notification_email_verification_status_replaced',
                extra={
                    'request_id': _request_id(),
                    'verification_record_id': replaced.id,
                    'user_id': replaced.user_id,
                    'token_fingerprint': token_fingerprint,
                    'database_lookup_result': 'replaced',
                },
            )
            return {'status': 'replaced', 'code': 'TOKEN_REPLACED'}
        logger.warning(
            'notification_email_verification_status_not_found',
            extra={
                'request_id': _request_id(),
                'token_fingerprint': token_fingerprint,
                'database_lookup_result': 'not_found',
            },
        )
        return {'status': 'invalid', 'code': 'TOKEN_NOT_FOUND'}
    if not secrets.compare_digest(row.verification_token_hash or '', token_hash):
        logger.warning(
            'notification_email_verification_hash_mismatch',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': token_fingerprint,
                'hash_comparison_result': 'mismatch',
            },
        )
        return {'status': 'invalid', 'code': 'TOKEN_HASH_MISMATCH'}
    if row.recipient_mode != 'custom' or not row.custom_email:
        logger.warning(
            'notification_email_verification_email_mismatch',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': token_fingerprint,
                'pending_email_match': False,
            },
        )
        return {'status': 'invalid', 'code': 'EMAIL_MISMATCH'}
    if row.custom_email_verified_at:
        return {'status': 'already_used', 'code': 'TOKEN_ALREADY_USED'}
    expires_at = _as_utc(row.verification_expires_at)
    if not expires_at:
        return {'status': 'invalid', 'code': 'TOKEN_HASH_MISMATCH'}
    if expires_at <= datetime.now(timezone.utc):
        return {'status': 'expired', 'code': 'TOKEN_EXPIRED'}
    logger.info(
        'notification_email_verification_status',
        extra={
            'request_id': _request_id(),
            'verification_record_id': row.id,
            'user_id': row.user_id,
            'token_fingerprint': token_fingerprint,
            'validation_result': 'active',
        },
    )
    return {'status': 'active', 'code': 'TOKEN_ACTIVE'}


async def verify_token(session: AsyncSession, token: str) -> dict:
    """Atomically inspect and consume an email-link bearer token."""
    token_hash = _hash_token(token)
    token_fingerprint = token_hash[:12]
    try:
        row = await session.scalar(
            select(NotificationEmailPreference)
            .where(NotificationEmailPreference.verification_token_hash == token_hash)
            .with_for_update()
        )
    except SQLAlchemyError as exc:
        logger.exception(
            'notification_email_verification_database_error',
            extra={
                'request_id': _request_id(),
                'token_fingerprint': token_fingerprint,
                'database_lookup_result': 'error',
            },
        )
        raise VerificationTokenError(
            'DATABASE_ERROR',
            'Verification is temporarily unavailable. Please retry shortly.',
        ) from exc
    if row is None:
        try:
            replaced_row = await session.scalar(
                select(NotificationEmailPreference).where(
                    NotificationEmailPreference.verification_replaced_token_hash == token_hash,
                ).with_for_update()
            )
        except SQLAlchemyError as exc:
            raise VerificationTokenError(
                'DATABASE_ERROR',
                'Verification is temporarily unavailable. Please retry shortly.',
            ) from exc
        if replaced_row is not None:
            logger.warning(
                'notification_email_verification_replaced',
                extra={
                    'request_id': _request_id(),
                    'verification_record_id': replaced_row.id,
                    'user_id': replaced_row.user_id,
                    'token_fingerprint': token_fingerprint,
                },
            )
            raise VerificationTokenError(
                'TOKEN_REPLACED',
                'This verification link was replaced by a newer request.',
            )
        logger.warning(
            'notification_email_verification_not_found',
            extra={
                'request_id': _request_id(),
                'token_fingerprint': token_fingerprint,
                'database_lookup_result': 'not_found',
            },
        )
        raise VerificationTokenError(
            'TOKEN_NOT_FOUND',
            'This verification link is invalid. Request a new one from email settings.',
        )

    if not secrets.compare_digest(row.verification_token_hash or '', token_hash):
        logger.warning(
            'notification_email_verification_hash_mismatch',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': token_fingerprint,
                'hash_comparison_result': 'mismatch',
            },
        )
        raise VerificationTokenError(
            'TOKEN_HASH_MISMATCH',
            'This verification link could not be matched. Request a new one.',
        )
    if row.recipient_mode != 'custom' or not row.custom_email:
        logger.warning(
            'notification_email_verification_email_mismatch',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': token_fingerprint,
                'pending_email_match': False,
            },
        )
        raise VerificationTokenError(
            'EMAIL_MISMATCH',
            'The verification link no longer matches the pending email.',
        )
    if row.custom_email_verified_at:
        logger.info(
            'notification_email_verification_already_used',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': token_fingerprint,
                'validation_result': 'already_used',
            },
        )
        raise VerificationTokenError(
            'TOKEN_ALREADY_USED',
            'This verification link has already been used.',
        )
    now = datetime.now(timezone.utc)
    expires_at = _as_utc(row.verification_expires_at) if row else None
    if not expires_at:
        logger.warning(
            'notification_email_verification_hash_mismatch',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': token_fingerprint,
                'validation_result': 'missing_expiry',
            },
        )
        raise VerificationTokenError(
            'TOKEN_HASH_MISMATCH',
            'This verification link is not active. Request a new one from email settings.',
        )
    if expires_at <= now:
        logger.warning(
            'notification_email_verification_expired',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': token_fingerprint,
                'token_created_at': (
                    _as_utc(row.verification_created_at).isoformat()
                    if row.verification_created_at else None
                ),
                'token_expiry_at': expires_at.isoformat(),
                'validation_result': 'expired',
            },
        )
        raise VerificationTokenError(
            'TOKEN_EXPIRED',
            'This verification link has expired. Request a new one from email settings.',
        )
    row.custom_email_verified_at = now
    row.verification_expires_at = None
    await audit_service.record(
        session, row.user_id, 'notification_email_preference', row.id,
        'CUSTOM_NOTIFICATION_EMAIL_VERIFIED', '',
        {'custom_email_verified': [False, True]},
    )
    try:
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        logger.exception(
            'notification_email_verification_database_error',
            extra={
                'request_id': _request_id(),
                'verification_record_id': row.id,
                'user_id': row.user_id,
                'token_fingerprint': token_fingerprint,
                'database_lookup_result': 'commit_failed',
            },
        )
        raise VerificationTokenError(
            'DATABASE_ERROR',
            'Verification could not be saved. Please retry.',
        ) from exc
    logger.info(
        'notification_email_verification_succeeded',
        extra={
            'request_id': _request_id(),
            'verification_record_id': row.id,
            'user_id': row.user_id,
            'token_fingerprint': token_fingerprint,
            'token_expiry_at': expires_at.isoformat(),
            'validation_result': 'verified',
        },
    )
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
