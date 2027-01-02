import asyncio
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401 - register all tables for create_all
from app.core.database import Base
from app.core.enums import FDRStatus, LifecycleState, TrustBadge
from app.models.audit_log import AuditLog
from app.models.discrepancy import Discrepancy
from app.models.fdr import FDR
from app.models.institution import Institution
from app.schemas.verification import DiscrepancyOut
from app.schemas.workflow import ValidationDiscrepancy
from app.services.fraud_service import persist_discrepancies
from app.services.verification_service import resolve_discrepancy


async def _memory_session():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
        connect_args={'check_same_thread': False})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def test_persist_discrepancies_collapses_cross_layer_mismatch_but_keeps_registry_warning():
    async def run():
        engine, factory = await _memory_session()
        async with factory() as session:
            inst = Institution(aicte_id='AICTE-DEDUP-1', name='Dedup College', state='Delhi',
                head_name='P', contact_email='dedup@example.test', contact_phone='9000000011',
                status='active')
            session.add(inst); await session.flush()
            fdr = FDR(institution_id=inst.id, fdr_number='SBIFD1', bank_name='SBI', branch='',
                amount=100, issue_date=date.today(), maturity_date=date.today() + timedelta(days=30),
                status='submitted', trust_badge='self_declared', declared_data={})
            session.add(fdr); await session.flush()
            comparison = [DiscrepancyOut(field='fdr_number', declared_value='SBIFD1',
                extracted_value='2024FD1', source='ocr', severity='high')]
            validation = [
                ValidationDiscrepancy(field='fdr_number', declared_value='SBIFD1',
                    extracted_value='2024FD1', severity='high',
                    rule_id='declared_extracted_fdr_number_match', message='differs'),
                ValidationDiscrepancy(field='fdr_number', declared_value='SBIFD1',
                    extracted_value=None, severity='high',
                    rule_id='duplicate_instrument_reference', message='duplicate in registry'),
            ]
            await persist_discrepancies(session, fdr.id, comparison, validation)
            await session.flush()
            rows = list((await session.scalars(select(Discrepancy).where(
                Discrepancy.fdr_id == fdr.id))).all())
            assert len(rows) == 2
            mismatch = next(r for r in rows if r.rule_id == 'declared_extracted_fdr_number_match')
            assert mismatch.source == 'validation_rule'
            assert mismatch.declared_value == 'SBIFD1' and mismatch.extracted_value == '2024FD1'
            duplicate = next(r for r in rows if r.rule_id == 'duplicate_instrument_reference')
            assert duplicate.extracted_value == ''
        await engine.dispose()
    asyncio.run(run())


def test_resolve_recomputes_badge_and_only_clears_mismatch_after_last_high_finding():
    async def run():
        engine, factory = await _memory_session()
        async with factory() as session:
            inst = Institution(aicte_id='AICTE-RESOLVE-1', name='Resolve College', state='Delhi',
                head_name='P', contact_email='resolve@example.test', contact_phone='9000000012',
                status='active')
            session.add(inst); await session.flush()
            fdr = FDR(institution_id=inst.id, fdr_number='SBIFD2', bank_name='SBI', branch='',
                amount=100, issue_date=date.today(), maturity_date=date.today() + timedelta(days=30),
                status=FDRStatus.MISMATCH.value, lifecycle_state=LifecycleState.UNDER_REVIEW.value,
                trust_badge=TrustBadge.MISMATCH.value, declared_data={})
            session.add(fdr); await session.flush()
            first = Discrepancy(fdr_id=fdr.id, field='fdr_number', declared_value='SBIFD2',
                extracted_value='2024FD2', source='validation_rule', severity='high', resolved=False,
                rule_id='declared_extracted_fdr_number_match', rule_version='fdr-validation-v1')
            second = Discrepancy(fdr_id=fdr.id, field='holder', declared_value='Holder',
                extracted_value='', source='validation_rule', severity='high', resolved=False,
                rule_id='extraction_missing_field', rule_version='fdr-validation-v1')
            session.add_all([first, second]); await session.flush()

            await resolve_discrepancy(session, first.id, 'Scan checked manually', 9, 'official@example.test')
            await session.flush()
            await session.refresh(fdr)
            assert first.resolved is True
            assert fdr.trust_badge == TrustBadge.MISMATCH.value
            assert fdr.status == FDRStatus.MISMATCH.value

            await resolve_discrepancy(session, second.id, 'Holder confirmed from original', 9, 'official@example.test')
            await session.flush()
            await session.refresh(fdr)
            assert second.resolved is True
            assert fdr.trust_badge == TrustBadge.SELF_DECLARED.value
            assert fdr.status == FDRStatus.UNDER_SCRUTINY.value
            assert await session.scalar(select(func.count(AuditLog.id))) >= 2
        await engine.dispose()
    asyncio.run(run())
