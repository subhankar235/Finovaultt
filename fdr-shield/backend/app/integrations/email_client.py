"""Backend email delivery via Gmail SMTP (smtplib, synchronous)."""

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

from app.core.config import get_settings

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, html: str) -> bool:
    """Send an email via Gmail SMTP over SSL.

    Synchronous because smtplib is blocking. Async call sites must use
    ``run_in_threadpool`` or ``asyncio.to_thread`` to avoid blocking the
    event loop.
    """
    settings = get_settings()
    if not settings.email_enabled:
        logger.info('Email delivery disabled; skipping send to %s', to)
        return False

    if not settings.smtp_host or not settings.smtp_port:
        logger.error('SMTP host or port not configured; cannot send email to %s', to)
        return False

    if not settings.smtp_user or not settings.smtp_pass:
        logger.error('SMTP credentials not configured; cannot send email to %s', to)
        return False

    if not settings.email_from:
        logger.error('EMAIL_FROM not configured; cannot send email to %s', to)
        return False

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = formataddr((settings.email_from_name, settings.email_from))
    msg['To'] = to

    msg.set_content(
        'Please open this email in an HTML-compatible email client.'
    )
    msg.add_alternative(html, subtype='html')

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(
            settings.smtp_host,
            int(settings.smtp_port),
            context=context,
            timeout=20,
        ) as server:
            server.login(settings.smtp_user, settings.smtp_pass)
            result = server.send_message(msg)

        if result:
            logger.error('SMTP rejected recipient(s): %s', result)
            return False

        logger.info('Email successfully sent to %s', to)
        return True

    except smtplib.SMTPAuthenticationError:
        logger.exception('Gmail SMTP authentication failed for %s', to)
        return False
    except (smtplib.SMTPException, OSError, ssl.SSLError):
        logger.exception('Gmail SMTP delivery failed for %s', to)
        return False


async def send_email_result(to: str, subject: str, html_body: str) -> dict:
    """Async wrapper around :func:`send_email` for use in async call sites.

    Returns a provider-style result dict for compatibility with the outbox
    and scheduled-email dispatchers.
    """
    from starlette.concurrency import run_in_threadpool

    accepted = await run_in_threadpool(send_email, to, subject, html_body)
    if accepted:
        return {'accepted': True, 'provider': 'smtp'}
    return {
        'accepted': False,
        'provider': 'smtp',
        'retryable': True,
        'error': 'SMTP delivery failed.',
    }


async def send_custom_email_verification(to: str, token: str) -> bool:
    from html import escape
    from urllib.parse import urlencode

    settings = get_settings()
    base_url = settings.app_base_url.rstrip('/')
    link = f'{base_url}/verify-notification-email?{urlencode({"token": token})}'
    return await send_email_result(
        to,
        'Verify your NidhiTrack notification email',
        '<p>Confirm this address to receive NidhiTrack notifications.</p>'
        f'<p><a href="{escape(link, quote=True)}">Verify email address</a></p>'
        f'<p>This link expires in {settings.notification_email_verification_minutes} minutes. '
        'If you did not request this, ignore this email.</p>',
    )
