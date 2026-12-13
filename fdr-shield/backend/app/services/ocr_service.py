"""OCR orchestration and validation. Extraction errors intentionally degrade to empty data."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from app.integrations.ocr import get_engine
from app.schemas.verification import OcrResult

logger = logging.getLogger(__name__)


async def extract_fdr_fields(file_bytes: bytes, content_type: str, *, raise_errors: bool = False) -> OcrResult:
    try:
        if content_type == "application/pdf":
            return await _extract_pdf_fields(file_bytes)
        pages = await _to_pages(file_bytes, content_type)
        values = await get_engine().extract(pages)
        result = OcrResult(
            fdr_number=_optional_text(values.get('fdr_number')),
            bank_name=_optional_text(values.get('bank_name')),
            branch=_optional_text(values.get('branch')),
            holder_name=_optional_text(values.get('holder_name')),
            amount=_amount(values.get('amount')),
            issue_date=_parse_date(values.get('issue_date')),
            maturity_date=_parse_date(values.get('maturity_date')),
            confidence=0,
            document_format=values.get('document_format') or 'not_checked',
            format_reason=_optional_text(values.get('format_reason')),
        )
        found = sum(getattr(result, field) is not None for field in (
            'fdr_number', 'bank_name', 'branch', 'holder_name', 'amount', 'issue_date', 'maturity_date'
        ))
        result.confidence = found / 7
        return result
    except Exception:
        logger.exception('FDR OCR extraction failed; leaving the record unverified')
        if raise_errors:
            raise
        return OcrResult(confidence=0)


async def extract_source_spans(file_bytes: bytes, content_type: str, fields: dict) -> dict:
    """Optional locator references from adapters that can return grounded page quotes."""
    try:
        pages=await _to_pages(file_bytes,content_type)
        engine=get_engine()
        method=getattr(engine,'extract_source_spans',None)
        if not method: return {}
        return await method(pages,fields)
    except Exception:
        logger.exception('OCR evidence-locator extraction failed; retaining field values without spans')
        return {}


async def _to_pages(file_bytes: bytes, content_type: str) -> list[bytes]:
    if content_type == 'application/pdf':
        from pdf2image import convert_from_bytes
        images = await asyncio.to_thread(convert_from_bytes, file_bytes, first_page=1, last_page=2)
        pages=[]
        for image in images[:2]:
            output=BytesIO(); image.convert('RGB').save(output,format='JPEG',quality=90); pages.append(output.getvalue())
        return pages
    with Image.open(BytesIO(file_bytes)) as image:
        output=BytesIO(); ImageOps.exif_transpose(image).convert('RGB').save(output,format='JPEG',quality=90)
        return [output.getvalue()]


def _extract_pdf_text(file_bytes: bytes) -> str:
    """Read embedded text from at most two pages without rasterizing the PDF."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(file_bytes), strict=False)
        return "\n".join((page.extract_text() or "") for page in reader.pages[:2]).strip()
    except Exception as exc:
        logger.info("Embedded PDF text unavailable (%s); falling back to visual OCR", type(exc).__name__)
        return ""


async def _extract_pdf_fields(file_bytes: bytes) -> OcrResult:
    """Prefer embedded PDF text; use configured visual OCR only if fields remain."""
    text = await asyncio.to_thread(_extract_pdf_text, file_bytes)
    text_result = await parse_fdr_text(text) if text else OcrResult()
    if text_result.confidence >= 1:
        return text_result

    pages = await _to_pages(file_bytes, "application/pdf")
    values = await get_engine().extract(pages)
    visual_result = OcrResult(
        fdr_number=_optional_text(values.get("fdr_number")),
        bank_name=_optional_text(values.get("bank_name")),
        branch=_optional_text(values.get("branch")),
        holder_name=_optional_text(values.get("holder_name")),
        amount=_amount(values.get("amount")),
        issue_date=_parse_date(values.get("issue_date")),
        maturity_date=_parse_date(values.get("maturity_date")),
        confidence=0,
        document_format=values.get("document_format") or "not_checked",
        format_reason=_optional_text(values.get("format_reason")),
    )
    # Prefer parsed embedded text field-by-field; use visual OCR only where
    # the text layer did not yield a value. Never use provider values as policy.
    merged = {}
    fields = (
        "fdr_number", "bank_name", "branch", "holder_name", "amount",
        "issue_date", "maturity_date",
    )
    for field in fields:
        merged[field] = getattr(text_result, field) or getattr(visual_result, field)
    merged["document_format"] = visual_result.document_format
    merged["format_reason"] = visual_result.format_reason
    merged["confidence"] = sum(merged[field] is not None for field in fields) / len(fields)
    return OcrResult(**merged)


def _optional_text(value: object) -> str | None:
    if value is None: return None
    text=str(value).strip()
    return text or None


def _amount(value: object) -> Decimal | None:
    if value is None or value == '': return None
    try:
        cleaned=re.sub(r'[^0-9.]','',str(value).replace(',',''))
        return Decimal(cleaned) if cleaned else None
    except (InvalidOperation,ValueError):
        return None


def _parse_date(value: object) -> date | None:
    if value is None or value == '': return None
    if isinstance(value,date): return value
    text=str(value).strip()
    for pattern in (
        '%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d',
        '%d-%b-%Y', '%d %b %Y', '%d %B %Y', '%d.%m.%Y',
    ):
        try: return datetime.strptime(text,pattern).date()
        except ValueError: continue
    return None


_DATE_TOKEN = re.compile(
    r'(?<!\d)(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|'
    r'\d{1,2}[-/.]\d{1,2}[-/.]\d{4}|'
    r'\d{1,2}[\s-][A-Za-z]{3,9}[\s-]\d{4})(?!\d)'
)
_FIELD_LABELS = re.compile(
    r'\b(?:fdr|fixed\s+deposit|deposit|receipt|account|customer|holder|depositor|'
    r'principal|maturity|issue|opening|start\s+date|branch|bank|amount|name)\b',
    re.I,
)


def _labeled_values(lines: list[str], patterns: tuple[str, ...]):
    """Yield text after an explicit field label, plus an adjacent value-only line."""
    for index, line in enumerate(lines):
        if '|' in line:
            continue
        for pattern in patterns:
            match = re.search(pattern, line, re.I)
            if not match:
                continue
            remainder = line[match.end():].strip(' \t:：#=-|`*')
            if remainder:
                yield remainder
            else:
                for following in lines[index + 1:index + 3]:
                    candidate = following.strip(' \t:：#=-|`*')
                    if not candidate:
                        continue
                    # OCR engines sometimes put table headers on one line and
                    # values on the next; don't consume another labeled row.
                    if _FIELD_LABELS.search(candidate):
                        break
                    yield candidate
                    break
            break


def _first_date(values) -> date | None:
    for value in values:
        for match in _DATE_TOKEN.finditer(value):
            parsed = _parse_date(match.group(0))
            if parsed:
                return parsed
    return None


def _identifier_from_text(value: str) -> str | None:
    """Read an identifier after its label, tolerating OCR-inserted spaces."""
    ignored={'ACCOUNT','CERTIFICATE','DEPOSIT','FD','FDR','NO','NUMBER','RECEIPT','TDR'}
    tokens=re.findall(r'[A-Z0-9]+(?:[-/][A-Z0-9]+)*',value.upper())
    identifier_tokens=[]
    for index,token in enumerate(tokens):
        if token in ignored:
            break
        if (token.isdigit()
                or (any(char.isdigit() for char in token) and len(token)>=4)
                or (not identifier_tokens and token.isalpha() and index+1<len(tokens)
                    and tokens[index+1].isdigit())):
            identifier_tokens.append(token)
        elif identifier_tokens:
            # Permit OCR-split alphanumeric IDs, but don't absorb a following
            # word such as "Customer" or "Name" into the account number.
            break
    candidate=''.join(identifier_tokens)
    if len(candidate)>=6 and any(char.isdigit() for char in candidate):
        return candidate
    return None


def _amount_from_text(value: str) -> Decimal | None:
    # Do not confuse a principal with a maturity value, rate, interest or tax.
    if re.search(r'\b(?:maturity|interest|rate|tax|tds|penalty|balance)\b', value, re.I):
        return None
    match = re.search(
        r'(?<![A-Za-z])(?:INR|Rs\.?|₹)?\s*'
        r'((?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})?)',
        value, re.I,
    )
    return _amount(match.group(1)) if match else None


async def parse_fdr_text(raw_text: str) -> OcrResult:
    """Extract only values supported by recognized text and explicit field labels."""
    lines=[re.sub(r'\s+',' ',line).strip() for line in raw_text.splitlines() if line.strip()]
    # OCR.space Engine 3 may render tables as Markdown. Pair adjacent header/value
    # rows into label/value lines so the same conservative parser handles them.
    table_pairs=[]
    for index,line in enumerate(lines[:-1]):
        if '|' not in line or '|' not in lines[index+1]:
            continue
        headers=[cell.strip(' `*') for cell in line.strip().strip('|').split('|')]
        value_line=lines[index+1]
        separator_cells=[cell.strip() for cell in value_line.strip().strip('|').split('|')]
        if (index+2<len(lines) and '|' in lines[index+2]
                and all(not cell or re.fullmatch(r'[-: ]+',cell) for cell in separator_cells)):
            value_line=lines[index+2]
        values=[cell.strip(' `*') for cell in value_line.strip().strip('|').split('|')]
        if len(headers)!=len(values) or not any(re.search(r'\b(?:amount|date|name|account|branch|maturity)\b',h,re.I) for h in headers):
            continue
        if all(not cell or re.fullmatch(r'[-: ]+',cell) for cell in values):
            continue
        table_pairs.extend(f'{header}: {value}' for header,value in zip(headers,values) if header and value)
    lines.extend(table_pairs)

    number_patterns=(
        r'\b(?:fdr|fd|tdr|receipt)\s*(?:no\.?|number|#)(?=\s|[:#-]|$)',
        r'\b(?:e[- ]?tdr|e[- ]?stdr)\s*/?\s*(?:e[- ]?stdr|e[- ]?tdr)?\s*account\s*(?:no\.?|number)(?=\s|[:#-]|$)',
        r'\b(?:certificate|term\s+deposit|fixed\s+deposit|deposit)\s+(?:receipt|account|certificate)?\s*(?:no\.?|number|#)(?=\s|[:#-]|$)',
        r'\bdeposit\s+account\b',
        r'\b(?:fixed\s+deposit|deposit)\s+account\s*(?:no\.?|number)(?=\s|[:#-]|$)',
        r'\baccount\s*(?:no\.?|number)(?=\s|[:#-]|$)',
    )
    fdr_number=None
    for value in _labeled_values(lines,number_patterns):
        fdr_number=_identifier_from_text(value)
        if fdr_number:
            break

    bank_name=None
    for value in _labeled_values(lines,(
        r'^\s*(?:issuing\s+)?bank(?:\s+name)?\s*[:#-]\s*',
    )):
        candidate=re.split(
            r'\s+(?=(?:account|fdr|receipt|ifsc|micr|deposit\s+amount)\b)',
            value,maxsplit=1,flags=re.I,
        )[0].strip(' .,:;|-`*')
        if candidate and not re.match(r'^(?:branch|account|deposit|name)\b',candidate,re.I):
            bank_name=candidate[:120]
            break
    if not bank_name:
        known_banks=(
            (r'\bstate\s+bank\s+of\s+india\b','State Bank of India'),
            (r'\bpunjab\s+national\s+bank\b','Punjab National Bank'),
            (r'\bhdfc\s+bank\b','HDFC Bank'),
            (r'\bicici\s+bank\b','ICICI Bank'),
            (r'\bcanara\s+bank\b','Canara Bank'),
            (r'\bbank\s+of\s+baroda\b','Bank of Baroda'),
            (r'\bunion\s+bank(?:\s+of\s+india)?\b','Union Bank of India'),
            (r'\bindian\s+bank\b','Indian Bank'),
            (r'\bstate\s+bank\s+of\s+india|\bsbi\b','SBI'),
            (r'\bpunjab\s+national\s+bank|\bpnb\b','PNB'),
            (r'\bhdfc\b','HDFC'),
            (r'\bicici\b','ICICI'),
        )
        for pattern,name in known_banks:
            if re.search(pattern,raw_text,re.I):
                bank_name=name
                break

    branch=None
    for value in _labeled_values(lines,(
        r'\b(?:deposit\s+|home\s+|issuing\s+|local\s+)?branch(?:\s*/\s*office|\s+name)?\b',
    )):
        candidate=re.split(r'\s{2,}|\b(?:deposit\s+account|account\s+no\.?|ifsc|micr)\b',
                           value, maxsplit=1, flags=re.I)[0].strip(' .,:;-')
        if candidate and not re.fullmatch(r'[\W\d_]+',candidate):
            branch=candidate[:120]
            break

    holder_name=None
    for value in _labeled_values(lines,(
        r'\bname(?:s|\s*\(s\))?\s+of\s+(?:the\s+)?(?:first|primary|joint)?\s*'
        r'(?:depositor|customer|account\s+holder|holder|applicant)(?:s|\s*\(s\))?(?=\s|[:#-]|$)',
        r'\b(?:name\s+of\s+)?(?:first|primary|principal)\s+applicant\b',
        r'\b(?:name\s+of\s+)?(?:first|primary|principal)\s+holder\b',
        r'\b(?:customer|account\s+holder|deposit(?:or)?|joint\s+holder|applicant)\s+'
        r'names?(?:\s*\(?s\)?)?\b',
        r'\bname\s+of\s+(?:the\s+)?(?:first\s+)?(?:depositor|customer|account\s+holder|holder|applicant)s?\b',
        r'\b(?:holder|customer|deposit(?:or)?|applicant)\s+names?(?:\s*\(?s\)?)?\b',
        r'\bin\s+the\s+name\s+of\b',
        r'\bin\s+favou?r\s+of\b',
        r'^\s*(?:holder|depositor|applicant)\s*[:#-]\s*',
        r'(?<!bank )(?<!branch )\bname(?:s|\s*\(s\))?\b',
    )):
        candidate=re.split(
            r'\s{2,}|\b(?:customer\s+(?:number|id|no\.?)|customer\s+since|'
            r'account\s+no\.?|deposit\s+account|cif\s+(?:no\.?|number)|'
            r'address|branch|ifsc|micr|date\s+of|maturity)\b',
                           value, maxsplit=1, flags=re.I)[0].strip(' .,:;|-`*')
        if (candidate and not re.fullmatch(r'[\W\d_]+',candidate)
                and not re.match(r'^(?:no\.?|number|id|address|date)\b',candidate,re.I)):
            holder_name=candidate[:200]
            break
    if not holder_name:
        name_match=re.search(
            r'\b(?:in\s+the\s+name\s+of|name\s+of\s+depositor)\s*[:#-]?\s*'
            r'([A-Z][A-Z .,&/-]{2,100})',
            raw_text,re.I,
        )
        if name_match:
            holder_name=name_match.group(1).strip(' .,:;|-`*')

    amount=None
    amount_patterns=(
        r'\b(?:deposit\s+amount|amount\s+deposited|principal\s+(?:amount|amt)|'
        r'fixed\s+deposit\s+amount|fd\s+amount)\b',
    )
    for value in _labeled_values(lines,amount_patterns):
        amount=_amount_from_text(value)
        if amount is not None:
            break
    if amount is None:
        for line in lines:
            if not re.search(r'\bamount\b',line,re.I) or re.search(
                r'\b(?:maturity|interest|rate|tax|tds|penalty|balance)\b',line,re.I
            ):
                continue
            match=re.search(r'\bamount\b(?:\s*\([^)]*\))?\s*[:#-]?\s*(.+)',line,re.I)
            if match:
                amount=_amount_from_text(match.group(1))
                if amount is not None:
                    break
    if amount is None:
        # Currency-marked amount fallback, excluding maturity/interest amounts.
        for line in lines:
            if re.search(r'\b(?:maturity|interest|rate|tax|tds|penalty|balance)\b',line,re.I):
                continue
            currency=re.search(r'(?:INR|Rs\.?|₹)\s*([\d,]+(?:\.\d{1,2})?)',line,re.I)
            if currency:
                amount=_amount(currency.group(1))
                if amount is not None:
                    break

    issue_patterns=(
        r'\bdate\s+of\s+(?:issue|deposit|opening)\b',
        r'\b(?:issue|issued|deposit\s+start|start|opening)\s+date\b',
        r'\bvalue\s+date\b',
    )
    maturity_patterns=(
        r'\bdate\s+of\s+maturity\b',
        r'\bmaturity\s+date\b',
        r'\bdue\s+date\b',
    )
    issue_date=_first_date(_labeled_values(lines,issue_patterns))
    maturity_date=_first_date(_labeled_values(lines,maturity_patterns))
    result=OcrResult(
        fdr_number=fdr_number,
        bank_name=bank_name,
        branch=branch,
        holder_name=holder_name,
        amount=amount,
        issue_date=issue_date,
        maturity_date=maturity_date,
        confidence=0,
        document_format='not_checked',
    )
    result.confidence=sum(getattr(result,key) is not None for key in ('fdr_number','bank_name','branch','holder_name','amount','issue_date','maturity_date'))/7
    return result


async def preprocess_image(image: bytes) -> bytes:
    with Image.open(BytesIO(image)) as original:
        image=ImageOps.autocontrast(ImageOps.exif_transpose(original).convert('L')).filter(ImageFilter.MedianFilter(3))
        image=ImageEnhance.Contrast(image).enhance(1.5)
        output=BytesIO(); image.save(output,format='PNG'); return output.getvalue()
