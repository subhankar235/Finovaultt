import asyncio
import hashlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.enums import ExecutionState, LifecycleState, Role
from app.core.exceptions import InvalidStateTransition
from app.integrations import storage_client
from app.models import FDR, Institution, User
from app.models.document import Document
from app.models.workflow import (
    OutboxEvent,
    VerificationRun,
    WorkflowEvent,
    WorkflowInstance,
    WorkflowNodeExecution,
)
from app.schemas.verification import BankVerifyResponse, OcrResult
from app.services import (
    bank_verification_service,
    ocr_service,
    outbox_service,
    workflow_recovery_service,
)
from app.services.workflow_state_service import resume_or_start_execution
from app.workers import tasks_commands, tasks_workflow


def _engine_and_factory():
    engine = create_async_engine(
        'sqlite+aiosqlite:///:memory:',
        poolclass=StaticPool,
        connect_args={'check_same_thread': False},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


async def _seed_workflow(session, *, number, state='not_started', current_node=None, old_wake=False):
    institution = Institution(
        aicte_id=f'AICTE-{number}', name=f'{number} College', state='Delhi',
        head_name='Principal', contact_email=f'{number.lower()}@example.test',
        contact_phone='9000000100', status='active',
    )
    session.add(institution)
    await session.flush()
    user = User(
        email=f'{number.lower()}-user@example.test', full_name='Institution User',
        password_hash='unused', role=Role.INSTITUTION.value,
        institution_id=institution.id, status='active', is_active=True,
    )
    session.add(user)
    await session.flush()
    declared = {
        'fdr_number': number, 'bank_name': 'SBI', 'amount': 100000.0,
        'issue_date': (date.today() - timedelta(days=100)).isoformat(),
        'maturity_date': (date.today() + timedelta(days=100)).isoformat(),
        'holder': f'{number} College',
    }
    fdr = FDR(
        institution_id=institution.id, fdr_number=number, bank_name='SBI',
        branch='Main', amount=100000,
        issue_date=date.today() - timedelta(days=100),
        maturity_date=date.today() + timedelta(days=100),
        status='submitted', trust_badge='self_declared', declared_data=declared,
        lifecycle_state='submitted', execution_state=state,
        authorization_state='not_required', verification_level='declared',
    )
    session.add(fdr)
    await session.flush()
    document = Document(
        fdr_id=fdr.id, doc_type='fdr_scan', s3_key=f'workflow/{number}.pdf',
        content_type='application/pdf', uploaded_by=user.id, version_no=1,
        sha256=hashlib.sha256(b'%PDF-test').hexdigest(),
    )
    session.add(document)
    await session.flush()
    old = datetime.now(timezone.utc) - timedelta(minutes=2)
    workflow = WorkflowInstance(
        fdr_id=fdr.id, institution_id=institution.id, workflow_version='fdr-case-v2',
        execution_version=1, lifecycle_state='submitted', execution_state=state,
        authorization_state='not_required', current_node=current_node,
        created_at=old, updated_at=old,
    )
    session.add(workflow)
    await session.flush()
    if old_wake:
        session.add(OutboxEvent(
            aggregate_id=str(workflow.id), event_type='WORKFLOW_WAKE',
            payload={'workflow_instance_id': workflow.id},
            idempotency_key=f'old-wake:{workflow.id}', status='sent', attempts=1,
            sent_at=old, next_attempt_at=old,
        ))
    await session.commit()
    return institution, user, fdr, document, workflow


def _patch_workflow_dependencies(monkeypatch, factory):
    monkeypatch.setattr(tasks_workflow, 'SessionLocal', factory)
    monkeypatch.setattr(workflow_recovery_service, 'SessionLocal', factory)
    monkeypatch.setattr(storage_client, 'get', lambda key: b'%PDF-test')

    async def fake_ocr(file_bytes, content_type, **kwargs):
        return OcrResult(
            fdr_number='RECOVER-1', bank_name='SBI', holder_name='Recover College',
            amount=Decimal('100000'),
            issue_date=date.today() - timedelta(days=100),
            maturity_date=date.today() + timedelta(days=100), confidence=1.0,
        )

    async def fake_bank(*args, **kwargs):
        return BankVerifyResponse(found=False)

    monkeypatch.setattr(ocr_service, 'extract_fdr_fields', fake_ocr)
    monkeypatch.setattr(bank_verification_service, 'verify_with_bank', fake_bank)


@pytest.mark.parametrize(
    ('state', 'current_node'),
    [
        (ExecutionState.NOT_STARTED.value, None),
        (ExecutionState.RUNNING.value, 'get_fdr_context'),
    ],
)
def test_sweeper_completes_workflow_without_any_celery_worker(monkeypatch, state, current_node):
    async def run():
        engine, factory = _engine_and_factory()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            _, _, fdr, _, workflow = await _seed_workflow(
                session, number='RECOVER-1', state=state, current_node=current_node,
            )
            workflow_id = workflow.id
            # The outbox wake is pending and no worker/Beat consumes it.
            session.add(OutboxEvent(
                aggregate_id=str(workflow_id), event_type='WORKFLOW_WAKE',
                payload={'workflow_instance_id': workflow_id},
                idempotency_key=f'pending-wake:{workflow_id}', status='pending',
                attempts=0, next_attempt_at=datetime.now(timezone.utc),
            ))
            await session.commit()

        _patch_workflow_dependencies(monkeypatch, factory)
        recovered = await workflow_recovery_service.run_due_workflows_once(
            grace_seconds=0, concurrency=1,
        )
        assert recovered == 1

        async with factory() as session:
            wf = await session.get(WorkflowInstance, workflow_id)
            assert wf.execution_state == ExecutionState.WAITING_HUMAN.value
            assert wf.lifecycle_state == LifecycleState.READY_FOR_SCRUTINY.value
            nodes = list((await session.scalars(select(WorkflowNodeExecution).where(
                WorkflowNodeExecution.workflow_instance_id == workflow_id,
            ).order_by(WorkflowNodeExecution.id))).all())
            assert [node.node_key for node in nodes] == [
                'get_fdr_context', 'retrieve_document', 'extract_document', 'validate_fields',
                'detect_discrepancies', 'verify_bank', 'evaluate_policy', 'persist_result',
                'route_case',
            ]
            assert all(node.status == 'succeeded' for node in nodes)
            assert await session.scalar(select(VerificationRun.id).where(
                VerificationRun.fdr_id == fdr.id,
            ).limit(1))
        await engine.dispose()

    asyncio.run(run())


def test_sweeper_skips_workflow_held_by_live_worker_lease(monkeypatch):
    async def run():
        engine, factory = _engine_and_factory()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            _, _, _, _, workflow = await _seed_workflow(
                session, number='LIVELEASE-1', state='running', current_node='extract_document',
            )
            workflow.worker_lease_until = datetime.now(timezone.utc) + timedelta(minutes=2)
            await session.commit()
            workflow_id = workflow.id
        monkeypatch.setattr(workflow_recovery_service, 'SessionLocal', factory)
        called = []

        async def fake_process(workflow_id):
            called.append(workflow_id)

        monkeypatch.setattr(tasks_workflow, '_process_workflow', fake_process)
        recovered = await workflow_recovery_service.run_due_workflows_once(
            grace_seconds=0, concurrency=1,
        )
        assert recovered == 0 and called == []
        assert workflow_id
        await engine.dispose()

    asyncio.run(run())


def test_sweeper_recovers_idle_between_node_commit_without_grace_delay(monkeypatch):
    async def run():
        engine, factory = _engine_and_factory()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            _, _, _, _, workflow = await _seed_workflow(
                session, number='BETWEEN-1', state='running', current_node=None,
            )
            # Model a recent node completion commit; no worker has yet claimed
            # the following node, so immediate continuation is safe.
            workflow.updated_at = datetime.now(timezone.utc)
            workflow.worker_lease_until = None
            await session.commit()
            workflow_id = workflow.id
        monkeypatch.setattr(workflow_recovery_service, 'SessionLocal', factory)
        calls = []

        async def fake_process(candidate_id):
            calls.append(candidate_id)

        monkeypatch.setattr(tasks_workflow, '_process_workflow', fake_process)
        recovered = await workflow_recovery_service.run_due_workflows_once(
            grace_seconds=30, concurrency=1,
        )
        assert recovered == 1
        assert calls == [workflow_id]
        await engine.dispose()

    asyncio.run(run())


def test_stale_sent_wake_is_requeued_for_active_running_workflow(monkeypatch):
    async def run():
        engine, factory = _engine_and_factory()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            _, _, _, _, workflow = await _seed_workflow(
                session, number='RUNWAKE-1', state='running',
                current_node='retrieve_document', old_wake=True,
            )
            workflow_id = workflow.id
        monkeypatch.setattr(tasks_workflow, 'SessionLocal', factory)
        recovered = await tasks_workflow._recover_expired_leases()
        assert recovered == 1
        async with factory() as session:
            wake = await session.scalar(select(OutboxEvent).where(
                OutboxEvent.aggregate_id == str(workflow_id),
                OutboxEvent.event_type == 'WORKFLOW_WAKE',
            ))
            assert wake.status == 'pending'
            assert wake.sent_at is None
            assert 'no progress' in wake.last_error
        await engine.dispose()

    asyncio.run(run())


def test_resume_or_start_execution_resumes_idle_workflow_and_protects_live_lease():
    async def run():
        engine, factory = _engine_and_factory()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            _, _, fdr, _, workflow = await _seed_workflow(
                session, number='RESUME-1', state='running', current_node='extract_document',
            )
            official = User(
                email='resume-official@example.test', full_name='Official',
                password_hash='unused', role=Role.AICTE_OFFICIAL.value,
                status='active', is_active=True,
            )
            session.add(official)
            await session.commit()
            workflow_id, fdr_id, official_id = workflow.id, fdr.id, official.id

            resumed_wf, resumed = await resume_or_start_execution(
                session, await session.get(FDR, fdr_id), official_id,
                'Official requested OCR retry.', 'resume-key-123',
            )
            assert resumed is True
            assert resumed_wf.id == workflow_id
            assert resumed_wf.execution_state == ExecutionState.RETRYING.value
            assert resumed_wf.worker_lease_until is None
            await session.commit()

            events = list((await session.scalars(select(WorkflowEvent).where(
                WorkflowEvent.workflow_instance_id == workflow_id,
                WorkflowEvent.event_type == 'MANUAL_REPROCESS_REQUESTED',
            ))).all())
            assert any((event.payload or {}).get('resumed') is True for event in events)
            wake = await session.scalar(select(OutboxEvent).where(
                OutboxEvent.aggregate_id == str(workflow_id),
                OutboxEvent.event_type == 'WORKFLOW_WAKE',
            ))
            assert wake is not None and wake.status == 'pending'

            again, resumed_again = await resume_or_start_execution(
                session, await session.get(FDR, fdr_id), official_id,
                'Official requested OCR retry.', 'resume-key-123',
            )
            assert again.id == workflow_id and resumed_again is True

            again.worker_lease_until = datetime.now(timezone.utc) + timedelta(minutes=1)
            await session.flush()
            with pytest.raises(InvalidStateTransition):
                await resume_or_start_execution(
                    session, await session.get(FDR, fdr_id), official_id,
                    'Another retry while worker is active.', 'resume-key-456',
                )
        await engine.dispose()

    asyncio.run(run())


def test_outbox_publishes_workflow_and_command_to_dedicated_queues(monkeypatch):
    async def run():
        engine, factory = _engine_and_factory()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        published = []

        def fake_workflow_apply(*args, **kwargs):
            published.append(('workflow', args, kwargs))

        def fake_command_apply(*args, **kwargs):
            published.append(('command', args, kwargs))

        monkeypatch.setattr(tasks_workflow.process_workflow, 'apply_async', fake_workflow_apply)
        monkeypatch.setattr(tasks_commands.process_command, 'apply_async', fake_command_apply)
        async with factory() as session:
            now = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.add_all([
                OutboxEvent(
                    aggregate_id='9', event_type='WORKFLOW_WAKE',
                    payload={'workflow_instance_id': 9}, idempotency_key='route-wake:9',
                    status='pending', attempts=0, next_attempt_at=now,
                ),
                OutboxEvent(
                    aggregate_id='7', event_type='COMMAND_EXECUTE',
                    payload={'command_id': 7}, idempotency_key='route-command:7',
                    status='pending', attempts=0, next_attempt_at=now,
                ),
            ])
            await session.commit()
            result = await outbox_service.dispatch_batch(session)
            await session.commit()
            assert result['queued'] == 2
            by_kind = {kind: kwargs for kind, _, kwargs in published}
            assert by_kind['workflow']['queue'] == 'workflows'
            assert by_kind['command']['queue'] == 'commands'
        await engine.dispose()

    asyncio.run(run())
