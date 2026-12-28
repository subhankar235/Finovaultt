"""Backend email delivery via Resend (primary) or SMTP fallback."""

import inspect
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)


def _settings():
    return get_settings()


def _msg(to: str, subject: str, html: str) -> EmailMessage:
    settings = _settings()
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = formataddr((settings.email_from_name, settings.email_from))
    msg['To'] = to
    msg.set_content('Please open this email in an HTML-compatible email client.')
    msg.add_alternative(html, subtype='html')
    return msg


def _send_via_resend(to: str, subject: str, html: str) -> dict:
    """Send via Resend HTTP API. Returns a provider-style result dict."""
    settings = _settings()
    if not settings.resend_api_key or not settings.resend_api_key.strip():
        return {
            'accepted': False,
            'provider': 'resend',
            'retryable': False,
            'error': 'Resend API key not configured.',
        }

    try:
        with httpx.Client(timeout=30) as client:
            response = client.post(
                'https://api.resend.com/emails',
                headers={
                    'Authorization': f'Bearer {settings.resend_api_key}',
                    'Content-Type': 'application/json',
                    'Idempotency-Key': f'resend-{settings.email_from}-{to}-{subject[:40]}',
                },
                json={
                    'from': formataddr((settings.email_from_name, settings.email_from)),
                    'to': [to],
                    'subject': subject,
                    'html': html,
                },
            )
        try:
            response_data = response.json()
        except ValueError:
            response_data = {}

        if response.is_success:
            return {
                'accepted': True,
                'provider': 'resend',
                'message_id': response_data.get('id'),
                'retryable': False,
                'error': None,
            }
        status = response.status_code
        # 4xx errors are permanent (bad key, bad sender, bad recipient)
        # 429 and 5xx are temporary
        retryable = status == 429 or status >= 500
        return {
            'accepted': False,
            'provider': 'resend',
            'retryable': retryable,
            'error': f'Resend rejected email (HTTP {status}): {response_data.get("message", "")}',
            'response_data': response_data,
        }
    except httpx.TimeoutException:
        return {
            'accepted': False,
            'provider': 'resend',
            'retryable': True,
            'error': 'Resend request timed out.',
        }
    except Exception:
        logger.exception('Resend request failed')
        return {
            'accepted': False,
            'provider': 'resend',
            'retryable': True,
            'error': 'Resend could not be reached.',
        }


def _send_via_smtp(to: str, subject: str, html: str) -> dict:
    """Send via SMTP. Returns a provider-style result dict."""
    settings = _settings()
    if not settings.smtp_host or not settings.smtp_port:
        return {
            'accepted': False,
            'provider': 'smtp',
            'retryable': True,
            'error': 'SMTP host or port not configured.',
        }
    if not settings.smtp_user or not settings.smtp_pass:
        return {
            'accepted': False,
            'provider': 'smtp',
            'retryable': False,
            'error': 'SMTP credentials not configured.',
        }
    if not settings.email_from:
        return {
            'accepted': False,
            'provider': 'smtp',
            'retryable': False,
            'error': 'EMAIL_FROM not configured.',
        }

    msg = _msg(to, subject, html)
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
            return {
                'accepted': False,
                'provider': 'smtp',
                'retryable': True,
                'error': f'SMTP rejected recipient(s): {result}',
            }
        logger.info('Email successfully sent via SMTP to %s', to)
        return {
            'accepted': True,
            'provider': 'smtp',
            'message_id': None,
            'retryable': False,
            'error': None,
        }
    except smtplib.SMTPAuthenticationError:
        logger.exception('SMTP authentication failed for %s', to)
        return {
            'accepted': False,
            'provider': 'smtp',
            'retryable': False,
            'error': 'SMTP authentication failed.',
        }
    except (smtplib.SMTPException, OSError, ssl.SSLError):
        logger.exception('SMTP delivery failed for %s', to)
        return {
            'accepted': False,
            'provider': 'smtp',
            'retryable': True,
            'error': 'SMTP delivery failed.',
        }


def _send_email(to: str, subject: str, html: str) -> dict:
    """Send an email via the configured provider.

    Resend is the primary provider when configured; SMTP is the fallback.
    Returns a provider-style result dict with accepted, provider, message_id,
    retryable, and error fields.
    """
    settings = _settings()
    if not settings.email_enabled:
        logger.info('Email delivery disabled; skipping send to %s', to)
        return {
            'accepted': False,
            'provider': settings.email_provider,
            'retryable': False,
            'error': 'Email delivery is disabled.',
        }

    provider = settings.email_provider.strip().lower()

    if provider == 'resend':
        result = _send_via_resend(to, subject, html)
        # Fallback to SMTP if Resend fails with a temporary error
        if not result.get('accepted') and result.get('retryable', True):
            logger.warning(
                'Resend failed, falling back to SMTP for %s: %s',
                to,
                result.get('error'),
            )
            smtp_result = _send_via_smtp(to, subject, html)
            if smtp_result.get('accepted'):
                smtp_result['provider'] = 'smtp-fallback'
                return smtp_result
        return result
    else:
        return _send_via_smtp(to, subject, html)


async def send_email_result(to: str, subject: str, html_body: str) -> dict:
    """Async wrapper around :func:`_send_email` for use in async call sites."""
    from starlette.concurrency import run_in_threadpool

    return await run_in_threadpool(_send_email, to, subject, html_body)


async def send_email(to: str, subject: str, html_body: str) -> bool:
    """Backward-compatible async wrapper returning bool."""
    result = await send_email_result(to, subject, html_body)
    return bool(result.get('accepted'))


async def deliver_email(send_email_fn, to: str, subject: str, html_body: str) -> bool:
    """Invoke an injected sync or async sender and await async results.

    Service modules import ``send_email`` directly so tests can replace it with
    a synchronous collector. Production uses the async implementation above,
    which already offloads blocking provider I/O to a threadpool; passing that
    async function to ``run_in_threadpool`` would return an unawaited coroutine.
    """
    result = send_email_fn(to, subject, html_body)
    if inspect.isawaitable(result):
        result = await result
    return bool(result)


async def send_custom_email_verification(to: str, token: str) -> bool:
    from html import escape
    from urllib.parse import urlencode

    settings = _settings()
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
