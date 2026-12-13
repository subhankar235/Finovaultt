"""OCR.space free-tier adapter. API credentials are sent only in the HTTPS header."""
from __future__ import annotations

import logging
from io import BytesIO

import httpx
from PIL import Image, ImageOps

from app.core.config import get_settings
from app.integrations.ocr.base import FdrFields

logger = logging.getLogger(__name__)
OCR_SPACE_ENDPOINT = 'https://api.ocr.space/parse/image'
OCR_SPACE_FREE_MAX_BYTES = 1024 * 1024


class OcrSpaceConfigurationError(RuntimeError):
    """Raised when OCR.space is selected without its backend-only API key."""


class OcrSpaceProviderError(RuntimeError):
    """Raised when OCR.space rejects a request or returns an unusable response."""


class OcrSpaceEngine:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    @staticmethod
    def _fit_free_tier_size(page: bytes) -> bytes:
        """Re-encode rendered pages so free-tier uploads stay within its 1 MB limit."""
        if len(page) <= OCR_SPACE_FREE_MAX_BYTES:
            return page
        with Image.open(BytesIO(page)) as source:
            image = ImageOps.exif_transpose(source).convert('RGB')
            for dimension in (2000, 1600, 1200, 1000):
                image.thumbnail((dimension, dimension), Image.Resampling.LANCZOS)
                for quality in (82, 74, 66, 58):
                    output = BytesIO()
                    image.save(output, format='JPEG', quality=quality, optimize=True)
                    candidate = output.getvalue()
                    if len(candidate) <= OCR_SPACE_FREE_MAX_BYTES:
                        return candidate
        raise OcrSpaceProviderError(
            'This scan page is too large for the OCR.space free API limit after safe compression.'
        )

    @staticmethod
    def _empty_fields() -> FdrFields:
        return {
            'fdr_number': None,
            'bank_name': None,
            'branch': None,
            'holder_name': None,
            'amount': None,
            'issue_date': None,
            'maturity_date': None,
            'document_format': 'not_checked',
            'format_reason': 'OCR.space performs text extraction only; no document-format assessment was run.',
        }

    async def _extract_page(self, client: httpx.AsyncClient, page: bytes, page_number: int,
                           api_key: str, settings) -> str:
        response = await client.post(
            OCR_SPACE_ENDPOINT,
            headers={'apikey': api_key},
            data={
                'language': settings.ocr_space_language,
                'OCREngine': str(settings.ocr_space_engine),
                'isTable': 'true',
                'scale': 'true',
                'isOverlayRequired': 'false',
            },
            files={'file': (f'fdr-page-{page_number}.jpg', page, 'image/jpeg')},
        )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise OcrSpaceProviderError('OCR.space returned an invalid JSON response.') from exc
        if not isinstance(payload, dict):
            raise OcrSpaceProviderError('OCR.space returned an invalid response.')
        if payload.get('IsErroredOnProcessing') is True or str(payload.get('IsErroredOnProcessing', '')).lower() == 'true':
            # Do not include provider text in exceptions/logs; it may contain document data.
            raise OcrSpaceProviderError('OCR.space could not process this scan.')
        results = payload.get('ParsedResults') or []
        if not isinstance(results, list):
            raise OcrSpaceProviderError('OCR.space returned an invalid results list.')
        text = []
        for result in results:
            if not isinstance(result, dict):
                continue
            parsed = result.get('ParsedText')
            if isinstance(parsed, str) and parsed.strip():
                text.append(parsed.strip())
        return '\n'.join(text)

    async def extract(self, pages: list[bytes]) -> FdrFields:
        if not pages:
            return self._empty_fields()
        settings = get_settings()
        api_key = settings.ocr_space_api_key.strip()
        if not api_key:
            raise OcrSpaceConfigurationError(
                'OCR.space is selected but OCR_SPACE_API_KEY is not configured.'
            )

        page_text = []
        async with httpx.AsyncClient(
            timeout=settings.ocr_space_timeout_seconds,
            transport=self.transport,
        ) as client:
            # OCR only the first two pages, matching the existing FDR extraction contract.
            for index, page in enumerate(pages[:2], start=1):
                if page:
                    page_text.append(await self._extract_page(
                        client, self._fit_free_tier_size(page), index, api_key, settings
                    ))

        from app.services.ocr_service import parse_fdr_text
        parsed = await parse_fdr_text('\n'.join(page_text))
        return {
            'fdr_number': parsed.fdr_number,
            'bank_name': parsed.bank_name,
            'branch': parsed.branch,
            'holder_name': parsed.holder_name,
            'amount': float(parsed.amount) if parsed.amount is not None else None,
            'issue_date': parsed.issue_date.isoformat() if parsed.issue_date else None,
            'maturity_date': parsed.maturity_date.isoformat() if parsed.maturity_date else None,
            'document_format': 'not_checked',
            'format_reason': 'OCR.space performs text extraction only; no document-format assessment was run.',
        }
