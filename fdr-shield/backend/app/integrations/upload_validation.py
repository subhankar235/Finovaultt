"""Shared upload size, MIME, and file-signature validation."""
from __future__ import annotations

from fastapi import HTTPException, UploadFile

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
UPLOAD_SIGNATURES = {
    'application/pdf': b'%PDF-',
    'image/jpeg': b'\xff\xd8\xff',
    'image/png': b'\x89PNG\r\n\x1a\n',
}


def validate_upload(data: bytes, content_type: str | None) -> None:
    """Reject unsupported, empty, oversized, or MIME/signature-mismatched files."""
    if content_type not in UPLOAD_SIGNATURES:
        raise HTTPException(415, 'Only PDF, JPEG, and PNG files are accepted')
    if not data:
        raise HTTPException(413, 'File must be between 1 byte and 10 MB')
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, 'File must be between 1 byte and 10 MB')
    if not data.startswith(UPLOAD_SIGNATURES[content_type]):
        raise HTTPException(415, 'File contents do not match the declared file type')


async def read_validated_upload(file: UploadFile) -> bytes:
    """Read at most the configured limit plus one byte, then validate the payload."""
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    validate_upload(data, file.content_type)
    return data
