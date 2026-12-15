"""Backend email delivery via configured Resend or existing SMTP adapter."""


async def send_email_result(to: str, subject: str, html_body: str) -> dict:
    from app.core.config import get_settings

    settings = get_settings()
    if settings.email_provider.strip().lower() == 'resend':
        if not settings.email_enabled or not settings.resend_api_key.strip():
            return {'accepted': False, 'provider': 'resend', 'error': 'Email delivery is disabled or unconfigured.'}
        import httpx
        from email.utils import formataddr

        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.post(
                    'https://api.resend.com/emails',
                    headers={
                        'Authorization': f'Bearer {settings.resend_api_key}',
                        'Content-Type': 'application/json',
                    },
                    json={
                        'from': formataddr((settings.email_from_name, settings.email_from)),
                        'to': [to],
                        'subject': subject,
                        'html': html_body,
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
                }
            status = response.status_code
            return {
                'accepted': False,
                'provider': 'resend',
                'retryable': status == 429 or status >= 500,
                'error': f'Resend rejected email (HTTP {status}).',
            }
        except Exception:
            return {'accepted': False, 'provider': 'resend', 'retryable': True,
                    'error': 'Resend could not be reached.'}

    import aiosmtplib
    from email.message import EmailMessage

    message = EmailMessage()
    message['From'] = f'{settings.email_from_name} <{settings.email_from}>'
    message['To'] = to
    message['Subject'] = subject
    message.set_content('NidhiTrack notification')
    message.add_alternative(html_body, subtype='html')
    try:
        await aiosmtplib.send(
            message, hostname=settings.smtp_host, port=settings.smtp_port,
        )
        return {'accepted': True, 'provider': 'smtp'}
    except Exception:
        return {'accepted': False, 'provider': 'smtp', 'retryable': True,
                'error': 'SMTP delivery failed.'}


async def send_email(to: str, subject: str, html_body: str) -> bool:
    return bool((await send_email_result(to, subject, html_body)).get('accepted'))


async def send_custom_email_verification(to: str, token: str) -> bool:
    from html import escape
    from urllib.parse import urlencode
    from app.core.config import get_settings

    base_url = get_settings().app_base_url.rstrip('/')
    link = f'{base_url}/verify-notification-email?{urlencode({"token": token})}'
    return await send_email(
        to,
        'Verify your NidhiTrack notification email',
        '<p>Confirm this address to receive NidhiTrack notifications.</p>'
        f'<p><a href="{escape(link, quote=True)}">Verify email address</a></p>'
        f'<p>This link expires in {get_settings().notification_email_verification_minutes} minutes. '
        'If you did not request this, ignore this email.</p>',
    )
