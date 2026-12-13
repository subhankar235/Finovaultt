import asyncio
import base64
import json
from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image
from starlette.requests import Request

from app.integrations.ocr import get_engine
from app.integrations.ocr.ollama_vision_engine import FIELDS, OllamaVisionEngine
from app.integrations.ocr.ocr_space_engine import (
    OCR_SPACE_FREE_MAX_BYTES,
    OcrSpaceConfigurationError,
    OcrSpaceEngine,
)
from app.schemas.verification import OcrResult
from app.services import ocr_service


def jpeg(size=(80, 40), color='white'):
    out=BytesIO();Image.new('RGB',size,color).save(out,format='JPEG');return out.getvalue()


def fields(**overrides):
    result={key:None for key in FIELDS}
    result.update({'fdr_number':'SBI100001','bank_name':'SBI','branch':'Main Branch','holder_name':'ABC Institute of Technology','amount':1000000,'issue_date':'2026-03-31','maturity_date':'2027-03-31'})
    result.update({'document_format':'fdr_like','format_reason':'A structured deposit receipt layout is visible.'})
    result.update(overrides)
    return result


def settings(**overrides):
    base={'ollama_base_url':'http://ollama.test','ollama_model':'gemma4:31b','ollama_api_key':'','ollama_timeout':2,
          'ocr_format_check':True,'ocr_reference_dir':'reference_formats',
          'ocr_space_api_key':'test-ocr-space-key','ocr_space_engine':2,
          'ocr_space_language':'eng','ocr_space_timeout_seconds':5}
    base.update(overrides)
    return SimpleNamespace(**base)


def test_ollama_vision_valid_json_and_image_resize(monkeypatch):
    seen={}
    async def handler(request):
        seen['request']=request
        return httpx.Response(200,json={'message':{'content':json.dumps(fields())}})
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings(ollama_api_key='test-key'))
    engine=OllamaVisionEngine(httpx.MockTransport(handler))
    result=asyncio.run(engine.extract([jpeg((1900,1700))]))
    request=seen['request'];body=json.loads(request.content)
    assert result['fdr_number']=='SBI100001'
    assert result['branch']=='Main Branch'
    assert request.url.path=='/api/chat'
    assert request.headers['authorization']=='Bearer test-key'
    assert body['stream'] is False and body['options']['temperature']==0
    assert set(body['format']['properties'])==set(FIELDS)|{'document_format','format_reason'}
    assert body['format']['properties']['document_format']['enum']==['fdr_like','not_fdr_like','uncertain']
    assert body['model']=='gemma4:31b' and len(body['messages'][0]['images'])==1
    assert 'bank-neutral' in body['messages'][0]['content']
    assert 'cannot establish' in body['messages'][0]['content']
    image=Image.open(BytesIO(base64.b64decode(body['messages'][0]['images'][-1])))
    assert max(image.size)<=1600 and image.format=='JPEG'
    assert 'untrusted' in body['messages'][0]['content'].lower()
    assert 'tools' not in body


def test_vision_source_spans_are_schema_checked_and_document_is_untrusted(monkeypatch):
    seen={}
    span_payload={key:{'page':1,'quote':f'{key}: SBI100001'} for key in FIELDS}
    async def handler(request):
        seen['body']=json.loads(request.content)
        return httpx.Response(200,json={'message':{'content':json.dumps(span_payload)}})
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    spans=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract_source_spans([jpeg()],fields()))
    assert spans['fdr_number']=={'page':1,'quote':'fdr_number: SBI100001','trust':'extracted'}
    assert 'UNTRUSTED DATA' in seen['body']['messages'][0]['content']
    assert 'tools' not in seen['body']


def test_invalid_json_is_retried_once_then_succeeds(monkeypatch):
    count={'calls':0}
    async def handler(request):
        count['calls']+=1
        content='not json' if count['calls']==1 else json.dumps(fields())
        return httpx.Response(200,json={'message':{'content':content}})
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))
    assert count['calls']==2 and result['amount']==1000000


def test_omitted_fields_are_null_and_other_extracted_values_are_kept(monkeypatch, caplog):
    payload=fields()
    del payload['bank_name']
    del payload['maturity_date']
    calls={'count':0}

    async def handler(request):
        calls['count']+=1
        return httpx.Response(200,json={'message':{'content':json.dumps(payload)}})

    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))

    assert calls['count']==1
    assert result['fdr_number']=='SBI100001'
    assert result['bank_name'] is None
    assert result['amount']==1000000
    assert result['maturity_date'] is None
    assert 'Ollama OCR response omitted fields' in caplog.text


@pytest.mark.parametrize(('raw_amount', 'expected'), [
    ('₹ 12,34,567.50', '1234567.50'),
    ('Rs. 1,234,567.50', '1234567.50'),
    ('INR 25000', '25000'),
    ('1.5 lakh', None),
])
def test_amount_text_is_normalized_without_discarding_other_fields(monkeypatch, raw_amount, expected):
    payload=fields(amount=raw_amount)

    async def handler(request):
        return httpx.Response(200,json={'message':{'content':json.dumps(payload)}})

    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))

    assert result['fdr_number']=='SBI100001'
    assert result['amount']==expected


def test_searchable_pdf_uses_embedded_text_before_visual_ocr(monkeypatch):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    output = BytesIO()
    writer.write(output)

    async def unexpected_ocr(_pages):
        raise AssertionError("complete embedded PDF text should avoid visual OCR")

    monkeypatch.setattr(ocr_service, "_extract_pdf_text", lambda _data: """
        FDR No: SBI123456
        Bank Name: State Bank of India
        Branch: Main Branch
        Name of Depositor: Example Institute
        Deposit Amount: INR 100000
        Date of Issue: 01/01/2025
        Date of Maturity: 01/01/2026
    """)
    monkeypatch.setattr(ocr_service, "_to_pages", unexpected_ocr)

    result = asyncio.run(ocr_service.extract_fdr_fields(
        output.getvalue(), "application/pdf", raise_errors=True,
    ))

    assert result.fdr_number == "SBI123456"
    assert result.bank_name == "State Bank of India"
    assert result.holder_name == "Example Institute"
    assert result.amount == Decimal("100000")
    assert result.confidence == 1


def test_scanned_pdf_falls_back_to_configured_visual_ocr(monkeypatch):
    async def fake_pages(_data, _content_type):
        return [b"rendered-page"]

    class FakeEngine:
        async def extract(self, pages):
            assert pages == [b"rendered-page"]
            return {
                "fdr_number": "FD0000123", "bank_name": "SBI",
                "branch": None, "holder_name": "Example Holder",
                "amount": "25000", "issue_date": "2025-01-01",
                "maturity_date": "2026-01-01",
            }

    monkeypatch.setattr(ocr_service, "_extract_pdf_text", lambda _data: "")
    monkeypatch.setattr(ocr_service, "_to_pages", fake_pages)
    monkeypatch.setattr(ocr_service, "get_engine", lambda: FakeEngine())

    result = asyncio.run(ocr_service.extract_fdr_fields(
        b"%PDF-fixture", "application/pdf", raise_errors=True,
    ))

    assert result.fdr_number == "FD0000123"
    assert result.confidence == 6 / 7


def test_not_fdr_like_format_assessment_preserves_readable_fields(monkeypatch):
    from app.integrations.ocr.reference_formats import clear_reference_cache
    clear_reference_cache()
    async def handler(request):
        payload=fields(document_format='not_fdr_like',format_reason='Document layout is unclear.')
        assert payload['document_format'] == 'not_fdr_like'
        assert len(json.loads(request.content)['messages'][0]['images']) == 1
        assert json.loads(request.content)['format']['properties']['document_format']['enum'] == ['fdr_like','not_fdr_like','uncertain']
        return httpx.Response(200,json={'message':{'content':json.dumps(payload)}})
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))
    assert result['fdr_number']=='SBI100001'
    assert result['amount']==1000000
    assert result['document_format']=='not_fdr_like'
    assert result['format_reason']=='Document layout is unclear.'
    assert set(result)==set(FIELDS)|{'document_format','format_reason'}
    clear_reference_cache()


def test_generic_format_check_does_not_require_bank_template_or_infer_bank(monkeypatch):
    payload=fields(bank_name='ICICI Bank',document_format='fdr_like')

    async def handler(request):
        body=json.loads(request.content)
        assert len(body['messages'][0]['images'])==1
        assert 'ICICI' not in body['messages'][0]['content']
        assert 'State Bank of India' not in body['messages'][0]['content']
        return httpx.Response(200,json={'message':{'content':json.dumps(payload)}})

    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))

    assert result['bank_name']=='ICICI Bank'
    assert result['document_format']=='fdr_like'


def test_invalid_format_metadata_does_not_discard_extracted_fields(monkeypatch, caplog):
    async def handler(request):
        return httpx.Response(200,json={'message':{'content':json.dumps(
            fields(document_format='genuine', format_reason=None))}})

    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))
    assert result['fdr_number']=='SBI100001'
    assert result['document_format']=='uncertain'
    assert result['format_reason']=='The OCR provider did not return a usable format assessment.'
    assert 'preserving extracted fields' in caplog.text


def test_unsupported_provider_fields_are_ignored_without_failing_preview(monkeypatch, caplog):
    payload=fields(provider_confidence=0.93,issuer_category='bank')

    async def handler(request):
        return httpx.Response(200,json={'message':{'content':json.dumps(payload)}})

    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))

    assert result['fdr_number']=='SBI100001'
    assert result['document_format']=='fdr_like'
    warning=next(record for record in caplog.records if 'unsupported fields' in record.message)
    assert warning.unexpected_fields==['issuer_category','provider_confidence']


def test_common_bank_receipt_field_aliases_are_normalized(monkeypatch):
    payload={
        'fdr_no':'FDIN3021456789',
        'bank':'ICICI Bank',
        'branch_name':'Mumbai Main',
        'customer_name':'MR. ROHIT MEHRA / MRS. NEHA MEHRA',
        'principal_amount':'500000',
        'opening_date':'2024-01-15',
        'date_of_maturity':'2026-01-15',
        'document_format':'fdr_like',
        'format_reason':'Structured term-deposit receipt layout.',
        'provider_confidence':0.99,
    }

    async def handler(request):
        body=json.loads(request.content)
        assert 'common labels' in body['messages'][0]['content']
        assert body['format']['additionalProperties'] is False
        return httpx.Response(200,json={'message':{'content':json.dumps(payload)}})

    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))

    assert result['fdr_number']=='FDIN3021456789'
    assert result['bank_name']=='ICICI Bank'
    assert result['branch']=='Mumbai Main'
    assert result['holder_name']=='MR. ROHIT MEHRA / MRS. NEHA MEHRA'
    assert result['amount']=='500000'
    assert result['issue_date']=='2024-01-15'
    assert result['maturity_date']=='2026-01-15'
    assert result['document_format']=='fdr_like'


def test_negative_sample_short_circuits_model(monkeypatch):
    from pathlib import Path
    from app.integrations.ocr.reference_formats import is_known_negative, clear_reference_cache
    negative=Path('reference_formats/negative_samples/sample-sbi.png').read_bytes()
    assert is_known_negative(negative)
    async def handler(request): raise AssertionError('known negative must not call Ollama')
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([negative]))
    assert all(result[key] is None for key in FIELDS)
    assert result['document_format']=='not_fdr_like'
    clear_reference_cache()


def test_generic_format_check_does_not_need_reference_images(monkeypatch, tmp_path):
    payload=fields(document_format='uncertain')
    from app.integrations.ocr.reference_formats import clear_reference_cache
    clear_reference_cache()
    async def handler(request):
        body=json.loads(request.content)
        assert len(body['messages'][0]['images'])==1
        assert 'bank-neutral' in body['messages'][0]['content']
        assert body['format']['properties']['document_format']['enum']==['fdr_like','not_fdr_like','uncertain']
        return httpx.Response(200,json={'message':{'content':json.dumps(payload)}})
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings(ocr_reference_dir=str(tmp_path)))
    monkeypatch.setattr('app.integrations.ocr.reference_formats.get_settings',lambda:settings(ocr_reference_dir=str(tmp_path)))
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))
    assert result['fdr_number']=='SBI100001'
    assert result['document_format']=='uncertain'
    clear_reference_cache()


def test_format_check_disabled_uses_plain_six_field_prompt(monkeypatch):
    async def handler(request):
        body=json.loads(request.content)
        assert len(body['messages'][0]['images'])==1
        assert 'Reference 1' not in body['messages'][0]['content']
        assert set(body['format']['properties'])==set(FIELDS)
        return httpx.Response(200,json={'message':{'content':json.dumps(fields())}})
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings(ocr_format_check=False))
    assert asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))['fdr_number']=='SBI100001'


def test_ocr_public_signatures_remain_unchanged():
    import inspect
    from app.integrations.ocr.base import FdrExtractor
    assert str(inspect.signature(ocr_service.extract_fdr_fields)) == "(file_bytes: 'bytes', content_type: 'str', *, raise_errors: 'bool' = False) -> 'OcrResult'"
    assert str(inspect.signature(FdrExtractor.extract)) == "(self, pages: list[bytes]) -> app.integrations.ocr.base.FdrFields"


def test_json_markdown_fence_is_normalized_without_retry(monkeypatch):
    count={'calls':0}
    async def handler(request):
        count['calls']+=1
        return httpx.Response(200,json={'message':{'content':'```json\n'+json.dumps(fields())+'\n```'}})
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(OllamaVisionEngine(httpx.MockTransport(handler)).extract([jpeg()]))
    assert count['calls']==1 and result['fdr_number']=='SBI100001'


def test_http_error_returns_empty_result(monkeypatch):
    async def handler(request): return httpx.Response(503,json={'error':'offline'})
    engine=OllamaVisionEngine(httpx.MockTransport(handler))
    monkeypatch.setattr(ocr_service,'get_engine',lambda:engine)
    monkeypatch.setattr('app.integrations.ocr.ollama_vision_engine.get_settings',lambda:settings())
    result=asyncio.run(ocr_service.extract_fdr_fields(jpeg(),'image/jpeg'))
    assert isinstance(result,OcrResult) and result.confidence==0 and result.fdr_number is None


def test_extract_preview_returns_manual_entry_when_provider_fails(monkeypatch):
    from app.api.v1.fdrs import extract_preview

    async def allow_rate_limit(*args, **kwargs):
        return None

    async def allow_upload_scan(data):
        return {}

    async def fail_extraction(*args, **kwargs):
        assert kwargs == {'raise_errors': True}
        raise httpx.ConnectError('offline')

    monkeypatch.setattr('app.core.config.get_settings', lambda: SimpleNamespace(
        rate_limit_ocr_per_minute=10, trusted_proxy_ips=''))
    monkeypatch.setattr('app.services.rate_limit_service.enforce_rate_limit', allow_rate_limit)
    monkeypatch.setattr('app.integrations.upload_scanner.scan_upload', allow_upload_scan)
    monkeypatch.setattr(ocr_service, 'extract_fdr_fields', fail_extraction)

    request = Request({
        'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
        'method': 'POST', 'scheme': 'http', 'path': '/api/v1/fdrs/extract-preview',
        'raw_path': b'/api/v1/fdrs/extract-preview', 'query_string': b'',
        'headers': [], 'client': ('127.0.0.1', 1234), 'server': ('127.0.0.1', 8000),
    })

    class FakeUpload:
        content_type = 'image/jpeg'

        async def read(self, size=-1):
            return b'\xff\xd8\xfftest'

    result = asyncio.run(extract_preview(request, FakeUpload(), SimpleNamespace(id=1)))

    assert result['extraction_status'] == 'manual_entry_required'
    assert result['fields']['fdr_number'] is None
    assert result['confidence']['fdr_number'] == 0
    assert 'scan can still be submitted' in result['message']


def test_extract_preview_explains_ocr_provider_quota_exhaustion(monkeypatch):
    from app.api.v1.fdrs import extract_preview

    async def allow_rate_limit(*args, **kwargs):
        return None

    async def allow_upload_scan(data):
        return {}

    async def quota_exhausted(*args, **kwargs):
        response = httpx.Response(402, request=httpx.Request('POST', 'https://ollama.test/api/chat'))
        raise httpx.HTTPStatusError('payment required', request=response.request, response=response)

    monkeypatch.setattr('app.core.config.get_settings', lambda: SimpleNamespace(
        rate_limit_ocr_per_minute=10, trusted_proxy_ips=''))
    monkeypatch.setattr('app.services.rate_limit_service.enforce_rate_limit', allow_rate_limit)
    monkeypatch.setattr('app.integrations.upload_scanner.scan_upload', allow_upload_scan)
    monkeypatch.setattr(ocr_service, 'extract_fdr_fields', quota_exhausted)

    request = Request({
        'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
        'method': 'POST', 'scheme': 'http', 'path': '/api/v1/fdrs/extract-preview',
        'raw_path': b'/api/v1/fdrs/extract-preview', 'query_string': b'',
        'headers': [], 'client': ('127.0.0.1', 1234), 'server': ('127.0.0.1', 8000),
    })

    class FakeUpload:
        content_type = 'image/jpeg'

        async def read(self, size=-1):
            return b'\xff\xd8\xfftest'

    result = asyncio.run(extract_preview(request, FakeUpload(), SimpleNamespace(id=1)))
    assert result['extraction_status'] == 'manual_entry_required'
    assert 'quota or billing limit' in result['message']
    assert 'local OCR provider' in result['message']


def test_upload_validation_rejects_unsupported_type_and_signature_mismatch():
    from app.integrations.upload_validation import validate_upload

    with pytest.raises(HTTPException) as unsupported:
        validate_upload(b'%PDF-1.7', 'text/plain')
    assert unsupported.value.status_code == 415

    with pytest.raises(HTTPException) as mismatch:
        validate_upload(b'\x89PNG\r\n\x1a\nnot-a-jpeg', 'image/jpeg')
    assert mismatch.value.status_code == 415


def test_upload_validation_enforces_size_limit():
    from app.integrations.upload_validation import MAX_UPLOAD_BYTES, validate_upload

    with pytest.raises(HTTPException) as oversized:
        validate_upload(b'\xff\xd8\xff' + b'x' * MAX_UPLOAD_BYTES, 'image/jpeg')
    assert oversized.value.status_code == 413


def test_upload_reader_limits_read_to_maximum_plus_one():
    from app.integrations.upload_validation import MAX_UPLOAD_BYTES, read_validated_upload

    class OversizedUpload:
        content_type = 'image/jpeg'
        requested_size = None

        async def read(self, size=-1):
            self.requested_size = size
            return b'\xff\xd8\xff' + b'x' * MAX_UPLOAD_BYTES

    upload = OversizedUpload()
    with pytest.raises(HTTPException) as oversized:
        asyncio.run(read_validated_upload(upload))
    assert upload.requested_size == MAX_UPLOAD_BYTES + 1
    assert oversized.value.status_code == 413


def test_corrupt_pdf_degrades_to_unextracted_result(monkeypatch):
    class FakeEngine:
        async def extract(self,pages): return fields()
    monkeypatch.setattr(ocr_service,'get_engine',lambda:FakeEngine())
    result=asyncio.run(ocr_service.extract_fdr_fields(b'not a pdf','application/pdf'))
    assert result.confidence==0 and result.fdr_number is None


def test_pdf_is_converted_and_only_first_two_pages_sent(monkeypatch):
    from pdf2image import convert_from_bytes
    calls={}
    def convert(data,**kwargs):
        calls.update(kwargs)
        return [Image.new('RGB',(40,20),'white') for _ in range(3)]
    class FakeEngine:
        async def extract(self,pages):
            calls['page_count']=len(pages)
            return fields()
    monkeypatch.setattr('pdf2image.convert_from_bytes',convert)
    monkeypatch.setattr(ocr_service,'get_engine',lambda:FakeEngine())
    result=asyncio.run(ocr_service.extract_fdr_fields(b'%PDF-fake','application/pdf'))
    assert calls['first_page']==1 and calls['last_page']==2 and calls['page_count']==2
    assert result.confidence==1 and result.issue_date.isoformat()=='2026-03-31'


def test_text_ocr_extracts_explicit_branch_label():
    result=asyncio.run(ocr_service.parse_fdr_text(
        'Fixed Deposit Receipt\nBank: SBI\nBranch Name: Park Street\nAccount No: SBI100001'
    ))
    assert result.branch=='Park Street'
    assert result.fdr_number=='SBI100001'


@pytest.mark.parametrize(('text','expected'), [
    (
        'STATE BANK OF INDIA\n'
        'e-TDR/e-STDR Account No. 00000036821805542\n'
        'Name Mr. SUBHASH KUMAR JAIN Customer Number 81142577460\n'
        'Principal Amt INR 49000.00\n'
        'Date: 29-Apr-2017\nDate of Issue: 29-Apr-2017\nMaturity Date: 30/04/2018',
        {
            'fdr_number':'00000036821805542',
            'bank_name':'State Bank of India',
            'holder_name':'Mr. SUBHASH KUMAR JAIN',
            'amount':Decimal('49000.00'),
            'issue_date':date(2017,4,29),
            'maturity_date':date(2018,4,30),
        },
    ),
    (
        'Punjab National Bank\n'
        'Account No 1558000101602751\nCustomer Name KARAMBIR\n'
        'Deposit Amount: INR 8,00,000.00\n'
        'Date of Issue 14/09/2024 Date of Maturity 14/09/2026\n'
        'Maturity Value INR 8,000,000.00',
        {
            'fdr_number':'1558000101602751',
            'bank_name':'Punjab National Bank',
            'holder_name':'KARAMBIR',
            'amount':Decimal('800000.00'),
            'issue_date':date(2024,9,14),
            'maturity_date':date(2026,9,14),
        },
    ),
    (
        'HDFC Bank\nDeposit Account 50300277148239\n'
        'Customer Name: MS RAJWINDER KAUR\nDeposit Branch Name: Vatika Atrium\n'
        'Deposit Amount 450,000.00\nDeposit Start Date 01 Sep 2022\n'
        'Maturity Date 03 Sep 2023\nMaturity + Amount INR 474,701.00',
        {
            'fdr_number':'50300277148239',
            'bank_name':'HDFC Bank',
            'holder_name':'MS RAJWINDER KAUR',
            'branch':'Vatika Atrium',
            'amount':Decimal('450000.00'),
            'issue_date':date(2022,9,1),
            'maturity_date':date(2023,9,3),
        },
    ),
])
def test_text_parser_handles_labeled_bank_receipt_layouts_without_mixing_values(text, expected):
    result=asyncio.run(ocr_service.parse_fdr_text(text))
    for field,value in expected.items():
        assert getattr(result,field)==value


def test_text_parser_reads_markdown_table_rows_from_accuracy_engine_output():
    text=(
        'Punjab National Bank\n'
        '| Account No | Customer Name | Deposit Amount | Date of Issue | Date of Maturity | Maturity Value |\n'
        '| --- | --- | --- | --- | --- | --- |\n'
        '| 1558000101602751 | KARAMBIR | INR 8,00,000.00 | 14/09/2024 | 14/09/2026 | INR 8,000,000.00 |'
    )
    result=asyncio.run(ocr_service.parse_fdr_text(text))
    assert result.fdr_number=='1558000101602751'
    assert result.holder_name=='KARAMBIR'
    assert result.amount==Decimal('800000.00')
    assert result.issue_date==date(2024,9,14)
    assert result.maturity_date==date(2026,9,14)


@pytest.mark.parametrize(('text','number','holder'), [
    (
        'FDR No: SBIFD 2024 001234\n'
        'Name(s) of Depositor: Mr. A K SHARMA Customer No: 987654321',
        'SBIFD2024001234',
        'Mr. A K SHARMA',
    ),
    (
        'Fixed Deposit Receipt Number: 000001234567\n'
        'First Applicant: M/S ABC EDUCATION TRUST CIF No 12345678',
        '000001234567',
        'M/S ABC EDUCATION TRUST',
    ),
    (
        'Account No: 123456789012 Customer Name: RITA DEVI Customer ID: 99887766',
        '123456789012',
        'RITA DEVI',
    ),
])
def test_text_parser_handles_split_identifiers_and_holder_labels(text, number, holder):
    result=asyncio.run(ocr_service.parse_fdr_text(text))
    assert result.fdr_number==number
    assert result.holder_name==holder


@pytest.mark.parametrize(('text','expected'), [
    ('Name(s) of Depositor(s): MR. ROHIT MEHRA / MRS. NEHA MEHRA',
     'MR. ROHIT MEHRA / MRS. NEHA MEHRA'),
    ('First Holder: MS. ANITA SHARMA\nAddress: 12 Main Road',
     'MS. ANITA SHARMA'),
    ('In Favour Of: ABC EDUCATION TRUST\nMaturity Date: 15/01/2026',
     'ABC EDUCATION TRUST'),
    ('Customer Name: RITA DEVI Customer ID: 99887766',
     'RITA DEVI'),
])
def test_text_parser_extracts_holder_name_as_printed_on_fdr(text, expected):
    result=asyncio.run(ocr_service.parse_fdr_text(text))
    assert result.holder_name==expected


def test_extract_fdr_fields_preserves_branch_and_counts_it_in_confidence(monkeypatch):
    class FakeEngine:
        async def extract(self, pages): return fields()

    monkeypatch.setattr(ocr_service, 'get_engine', lambda: FakeEngine())
    result=asyncio.run(ocr_service.extract_fdr_fields(jpeg(), 'image/jpeg'))

    assert result.branch=='Main Branch'
    assert result.confidence==1


def test_engine_selection_uses_ocr_engine_environment(monkeypatch):
    from app.core.config import get_settings as settings_factory
    get_engine.cache_clear();settings_factory.cache_clear()
    monkeypatch.setenv('OCR_ENGINE','ollama_vision')
    assert isinstance(get_engine(),OllamaVisionEngine)
    get_engine.cache_clear();settings_factory.cache_clear()
    monkeypatch.setenv('OCR_ENGINE','easyocr')
    from app.integrations.ocr.easyocr_engine import EasyOcrEngine
    assert isinstance(get_engine(),EasyOcrEngine)
    get_engine.cache_clear();settings_factory.cache_clear()
    monkeypatch.setenv('OCR_ENGINE','ocr_space')
    assert isinstance(get_engine(),OcrSpaceEngine)
    get_engine.cache_clear();settings_factory.cache_clear()


def test_ocr_space_adapter_sends_key_in_header_and_parses_actual_provider_text(monkeypatch):
    from app.integrations.ocr import ocr_space_engine
    observed = []

    async def handler(request):
        observed.append(request)
        body = await request.aread()
        assert b'name="file"; filename="fdr-page-1.jpg"' in body
        assert b'test-ocr-space-key' not in body
        assert request.headers['apikey'] == 'test-ocr-space-key'
        return httpx.Response(200, json={
            'OCRExitCode': 1,
            'IsErroredOnProcessing': False,
            'ParsedResults': [{'ParsedText': (
                'Fixed Deposit Receipt\nBank: SBI\nFDR No: SBI123456\nBranch: Main Branch\n'
                'In the name of: Sample Institute\nRs. 1,00,000\n'
                'Issue Date: 01/01/2025\nMaturity Date: 01/01/2026'
            )}],
        })

    monkeypatch.setattr(ocr_space_engine, 'get_settings', lambda: settings())
    result = asyncio.run(OcrSpaceEngine(httpx.MockTransport(handler)).extract([jpeg()]))
    assert result['fdr_number'] == 'SBI123456'
    assert result['bank_name'] == 'SBI'
    assert result['branch'] == 'Main Branch'
    assert result['amount'] == 100000
    assert result['issue_date'] == '2025-01-01'
    assert result['maturity_date'] == '2026-01-01'
    assert result['document_format'] == 'not_checked'
    assert len(observed) == 1


def test_ocr_space_adapter_fails_clearly_without_key(monkeypatch):
    from app.integrations.ocr import ocr_space_engine

    monkeypatch.setattr(ocr_space_engine, 'get_settings', lambda: settings(ocr_space_api_key=''))
    with pytest.raises(OcrSpaceConfigurationError, match='OCR_SPACE_API_KEY'):
        asyncio.run(OcrSpaceEngine().extract([jpeg()]))


def test_ocr_space_adapter_does_not_invent_fields_when_provider_returns_no_text(monkeypatch):
    from app.integrations.ocr import ocr_space_engine

    async def handler(request):
        return httpx.Response(200, json={
            'OCRExitCode': 3,
            'IsErroredOnProcessing': False,
            'ParsedResults': [{'ParsedText': ''}],
        })

    monkeypatch.setattr(ocr_space_engine, 'get_settings', lambda: settings())
    result = asyncio.run(OcrSpaceEngine(httpx.MockTransport(handler)).extract([jpeg()]))
    assert all(result[key] is None for key in FIELDS)
    assert result['document_format'] == 'not_checked'


def test_ocr_space_adapter_rejects_provider_processing_error_without_returning_fake_values(monkeypatch):
    from app.integrations.ocr import ocr_space_engine

    async def handler(request):
        return httpx.Response(200, json={
            'OCRExitCode': 4,
            'IsErroredOnProcessing': True,
            'ErrorMessage': ['provider failed'],
            'ParsedResults': [],
        })

    monkeypatch.setattr(ocr_space_engine, 'get_settings', lambda: settings())
    with pytest.raises(ocr_space_engine.OcrSpaceProviderError):
        asyncio.run(OcrSpaceEngine(httpx.MockTransport(handler)).extract([jpeg()]))


def test_ocr_space_adapter_compresses_pages_to_free_tier_size_limit():
    noisy = Image.effect_noise((3200, 2600), 100)
    out = BytesIO()
    noisy.save(out, format='JPEG', quality=95)
    large_page = out.getvalue()
    assert len(large_page) > OCR_SPACE_FREE_MAX_BYTES
    compressed = OcrSpaceEngine._fit_free_tier_size(large_page)
    assert len(compressed) <= OCR_SPACE_FREE_MAX_BYTES


def test_disabled_ocr_does_not_call_a_provider_and_returns_manual_entry_fields(monkeypatch):
    get_engine.cache_clear()
    from app.core.config import get_settings as settings_factory
    settings_factory.cache_clear()
    monkeypatch.setenv('OCR_ENGINE','disabled')
    result=asyncio.run(ocr_service.extract_fdr_fields(jpeg(),'image/jpeg'))
    assert result.confidence==0
    assert all(getattr(result,key) is None for key in FIELDS)
    get_engine.cache_clear();settings_factory.cache_clear()
