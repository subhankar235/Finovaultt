"""Shared, tenant-scoped FDR reference resolution helpers.

Only an exact normalized FDR number match within the caller's institution is
accepted. Partial or ambiguous references are never resolved to an arbitrary
candidate.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fdr import FDR


def normalize_fdr_ref(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    return value.replace('-', '').replace('_', '').strip().casefold()


async def scoped_fdr_lookup(
    session: AsyncSession,
    institution_id: int | None,
    fdr_ref: Any,
) -> FDR | None:
    """Return the FDR whose normalized number exactly matches ``fdr_ref``."""
    if not institution_id or not isinstance(fdr_ref, str) or not fdr_ref.strip():
        return None
    norm = normalize_fdr_ref(fdr_ref)
    if not norm:
        return None
    candidates = list((await session.scalars(
        select(FDR).where(
            FDR.institution_id == institution_id,
            FDR.fdr_number.ilike(f"%{fdr_ref.strip()}%"),
        ).limit(10)
    )).all())
    for candidate in candidates:
        if normalize_fdr_ref(candidate.fdr_number) == norm:
            return candidate
    return None
