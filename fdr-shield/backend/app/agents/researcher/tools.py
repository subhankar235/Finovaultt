"""Researcher access is deliberately limited to server-produced plan evidence."""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from app.core.enums import Role
from app.models.discrepancy import Discrepancy
from app.models.fdr import FDR


async def research_plan(actions: list[dict[str, Any]], actor: Any,
                        registry: dict[str, Any], session: Any) -> dict[str, Any]:
    """Research current scoped record context for server-resolved plan targets."""
    findings: dict[str, Any] = {}
    for action in actions:
        tool = registry.get(action.get("tool"))
        if tool is None:
            continue
        target_ids = sorted({
            int(target["fdr_id"]) for target in action.get("resolved_targets") or []
            if target.get("fdr_id") is not None
        })
        record_query = select(FDR).where(FDR.id.in_(target_ids)) if target_ids else None
        discrepancy_counts: dict[int, int] = {}
        if actor.role == Role.INSTITUTION.value:
            if record_query is not None:
                record_query = record_query.where(FDR.institution_id == actor.institution_id)
        records = list((await session.scalars(record_query)).all()) if record_query is not None else []
        if records:
            counts = (await session.execute(
                select(Discrepancy.fdr_id, func.count(Discrepancy.id))
                .where(Discrepancy.fdr_id.in_([record.id for record in records]),
                       Discrepancy.resolved.is_(False))
                .group_by(Discrepancy.fdr_id)
            )).all()
            discrepancy_counts = {fdr_id: count for fdr_id, count in counts}
        findings[action.get("task_id", str(action.get("step")))] = {
            "capability": tool.name,
            "target_count": len(action.get("resolved_targets") or []),
            "warnings": list(action.get("warnings") or []),
            "effect_summary": action.get("effect_summary", ""),
            "records": [{
                "fdr_id": record.id,
                "fdr_number": record.fdr_number,
                "bank_name": record.bank_name,
                "amount": float(record.amount),
                "maturity_date": record.maturity_date.isoformat() if record.maturity_date else None,
                "status": record.status,
                "unresolved_discrepancy_count": discrepancy_counts.get(record.id, 0),
            } for record in records],
        }
    return findings
