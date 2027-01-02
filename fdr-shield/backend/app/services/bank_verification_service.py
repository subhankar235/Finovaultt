"""USP 3 - calls the DEMO bank gateway (mock_bank_api)."""

import httpx
import logging
import asyncio
from app.core.config import get_settings
from app.schemas.verification import BankVerifyResponse
from app.services.bank_names import bank_code_for_name

logger = logging.getLogger(__name__)

async def verify_with_bank(bank_name: str, fdr_number: str, holder: str) -> BankVerifyResponse:
    bank=bank_code_for_name(bank_name)
    if bank is None:
        return BankVerifyResponse(found=False,verification_status='unsupported_bank',
            verification_message=f'The demo gateway does not support {bank_name}; independent bank verification is not configured.')
    settings = get_settings()
    # Keep the demo-bank call inside the workflow node timeout. The configured
    # values are clamped so a slow/unavailable gateway cannot block the worker
    # (and every later FDR) for minutes before the local fallback is tried.
    timeout_seconds = min(max(1.0, float(settings.mock_bank_timeout_seconds)), 5.0)
    retry_count = min(max(1, int(settings.mock_bank_retries)), 2)
    retry_backoff = min(max(0.0, float(settings.mock_bank_retry_backoff_seconds)), 2.0)
    last_error = None
    for attempt in range(1, retry_count + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout_seconds) as client:
                response = await client.post(
                    f"{settings.mock_bank_url}/{bank}/v1/fdr/verify",
                    json={'fdr_number': fdr_number, 'holder_name': holder},
                )
                response.raise_for_status()
                data = response.json()
            if not isinstance(data, dict):
                raise ValueError('Demo bank response must be a JSON object')
            found = data.get('found') is True
            return BankVerifyResponse(
                found=found,
                status=data.get('status'),
                amount=data.get('amount'),
                maturity_date=data.get('maturity_date'),
                holder=data.get('holder_name'),
                verification_status='matched' if found else 'no_match',
                verification_message=(
                    'Demo bank fixture matched; this is not independent bank confirmation.'
                    if found
                    else f'This FDR number is not present in the configured {bank_name} demo fixtures. '
                         f'The gateway does not query real {bank_name} records, so this result does not '
                         'indicate whether the real bank has the FDR.'
                ),
            )
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            last_error = exc
            if attempt < retry_count:
                await asyncio.sleep(min(retry_backoff * (2 ** (attempt - 1)), 30))
    logger.warning(
        'Demo bank gateway unavailable after %s attempts (%s); using local fixture fallback.',
        retry_count,
        type(last_error).__name__,
    )
    try:
        from mock_bank_api.store import load_seed, lookup
        normalized_number = str(fdr_number or '').strip()
        row = lookup(bank, normalized_number)
        if row is None and normalized_number:
            # Tolerate casing/whitespace differences in the declared reference
            # without guessing a different number.
            target = normalized_number.casefold()
            row = next(
                (item for (seed_bank, seed_number), item in load_seed().items()
                 if seed_bank == bank.lower() and seed_number.strip().casefold() == target),
                None,
            )
        if row:
            return BankVerifyResponse(
                found=True,
                status=row.get('status'),
                amount=row.get('amount'),
                maturity_date=row.get('maturity_date'),
                holder=row.get('holder_name'),
                verification_status='matched',
                verification_message='Demo bank fixture matched; this is not independent bank confirmation.',
            )
    except Exception as fallback_exc:
        logger.warning('Local demo-bank fixture fallback failed (%s).', type(fallback_exc).__name__)
    return BankVerifyResponse(found=False,verification_status='gateway_unavailable',
        verification_message='The configured demo bank gateway did not respond successfully after retries and no local demo fixture matched. This is a service-availability issue, not a “no matching FDR” result; independent bank verification is not configured.')


async def list_supported_banks() -> list[str]:
    # GET {MOCK_BANK_URL}/banks
    async with httpx.AsyncClient(timeout=5) as client:
        try:r=await client.get(f"{get_settings().mock_bank_url}/banks");r.raise_for_status();return r.json()
        except Exception:return ['sbi','pnb','hdfc','icici']
