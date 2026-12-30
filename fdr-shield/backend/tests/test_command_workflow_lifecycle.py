import asyncio
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models import FDR, Institution, User
from app.models.document import Document
from app.models.workflow import (
    CommandExecution, CommandTaskExecution, CommandWorkflowReference,
    OutboxEvent, VerificationRun, WorkflowInstance,
)
from app.services.command_workflow_service import (
    finalize_waiting_command, mark_workflow_reference_finished,
)
from app.workers import tasks_workflow


def test_waiting_command_collects_saved_workflow_evidence_before_resume():
    async def run():
        engine = create_async_engine(
            'sqlite+aiosqlite:///:memory:',
            poolclass=StaticPool,
            connect_args={'check_same_thread': False},
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        async with factory() as session:
            institution = Institution(
                aicte_id='AICTE-CMD-WORKFLOW',
                name='Command Workflow Test College',
                state='Delhi',
                head_name='Principal',
                contact_email='workflow@example.test',
                contact_phone='9000000011',
                status='active',
            )
            session.add(institution)
            await session.flush()
            actor = User(
                email='workflow-official@example.test',
                full_name='Workflow Official',
                password_hash='test',
                role='aicte_official',
                status='active',
                is_active=True,
            )
            session.add(actor)
            await session.flush()
            fdr = FDR(
                institution_id=institution.id,
                fdr_number='FDR-WORKFLOW-1',
                bank_name='SBI',
                branch='Main',
                amount=1000,
                issue_date=date.today(),
                maturity_date=date.today(),
                status='mismatch',
                trust_badge='mismatch',
                declared_data={},
            )
            session.add(fdr)
            await session.flush()
            workflow = WorkflowInstance(
                fdr_id=fdr.id,
                institution_id=institution.id,
                workflow_version='fdr-case-v1',
                execution_version=1,
                lifecycle_state='ready_for_scrutiny',
                execution_state='waiting_human',
                authorization_state='pending',
            )
            session.add(workflow)
            await session.flush()
            command = CommandExecution(
                user_id=actor.id,
                raw_command='Recheck this FDR',
                idempotency_key='workflow-lifecycle-test',
                interpreted_plan={'actions': [
                    {'task_id': 'recheck', 'tool': 'recheck_document', 'args': {}},
                ]},
                status='running',
                execution_stage='waiting_workflows',
                steps=[{
                    'step': 1,
                    'task_id': 'recheck',
                    'tool': 'recheck_document',
                    'status': 'waiting',
                    'stage': 'waiting_workflows',
                    'result': {'rechecked_count': 1},
                    'execution_steps': [
                        {'step': 1, 'status': 'succeeded'},
                        {'step': 2, 'status': 'succeeded'},
                        {'step': 3, 'status': 'waiting'},
                    ],
                }],
            )
            session.add(command)
            await session.flush()
            reference = CommandWorkflowReference(
                command_id=command.id,
                task_id='recheck',
                workflow_instance_id=workflow.id,
                workflow_type='fdr_verification',
                current_status='not_started',
            )
            session.add(reference)
            session.add(VerificationRun(
                fdr_id=fdr.id,
                extraction_engine='test-engine',
                source='demo',
                verification_level='mock_verified',
                idempotency_key=f'workflow:{workflow.id}:node:validate_fields:attempt:1',
                declared_snapshot={},
                extracted_fields={'fdr_number': fdr.fdr_number},
                bank_result={'found': True, 'status': 'active'},
                discrepancies=[],
                created_by=actor.id,
            ))
            await session.flush()

            updated = await mark_workflow_reference_finished(session, workflow.id)
            assert updated == 1
            resume_event = await session.scalar(select(OutboxEvent).where(
                OutboxEvent.event_type == 'COMMAND_RESUME',
                OutboxEvent.aggregate_id == str(command.id),
            ))
            assert resume_event is not None
            assert reference.current_status == 'completed'

            resumed = await finalize_waiting_command(session, command)

            assert resumed is True
            assert command.execution_stage == 'resuming_after_workflow'
            assert command.status == 'running'
            assert command.steps[0]['status'] == 'succeeded'
            assert command.steps[0]['result']['workflow_results'][0]['verification']['bank_result'] == {
                'found': True,
                'status': 'active',
            }
            task = await session.scalar(select(CommandTaskExecution).where(
                CommandTaskExecution.command_id == command.id,
                CommandTaskExecution.task_id == 'recheck',
            ))
            assert task.status == 'succeeded'

        await engine.dispose()

    asyncio.run(run())


def test_recovery_reenqueues_running_waiting_workflow_command(monkeypatch):
    async def run():
        engine = create_async_engine(
            'sqlite+aiosqlite:///:memory:',
            poolclass=StaticPool,
            connect_args={'check_same_thread': False},
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        async with factory() as session:
            institution = Institution(
                aicte_id='AICTE-WAIT-RECOVERY',
                name='Waiting Recovery College',
                state='Delhi',
                head_name='Principal',
                contact_email='waiting-recovery@example.test',
                contact_phone='9000000099',
                status='active',
            )
            session.add(institution)
            await session.flush()
            actor = User(
                email='waiting-recovery-official@example.test',
                full_name='Waiting Recovery Official',
                password_hash='test',
                role='aicte_official',
                status='active',
                is_active=True,
            )
            session.add(actor)
            await session.flush()
            command = CommandExecution(
                user_id=actor.id,
                raw_command='Recheck recent FDR',
                idempotency_key='waiting-recovery-test',
                interpreted_plan={'actions': [
                    {'task_id': 'recheck', 'tool': 'recheck_document', 'args': {}},
                ]},
                status='running',
                execution_stage='waiting_workflows',
                steps=[{
                    'step': 1,
                    'task_id': 'recheck',
                    'tool': 'recheck_document',
                    'status': 'waiting',
                }],
                worker_lease_until=None,
            )
            session.add(command)
            await session.commit()

        monkeypatch.setattr(tasks_workflow, 'SessionLocal', factory)
        from app.workers import tasks_commands
        monkeypatch.setattr(tasks_commands, 'SessionLocal', factory)
        result = await tasks_commands._recover_expired_commands()
        assert result['expired_commands'] == 1

        async with factory() as session:
            wake = await session.scalar(select(OutboxEvent).where(
                OutboxEvent.event_type == 'COMMAND_EXECUTE',
                OutboxEvent.aggregate_id == str(command.id),
            ))
            assert wake is not None
            assert wake.payload == {'command_id': command.id, 'recovery': True}

        await engine.dispose()

    asyncio.run(run())


def test_recovery_requeues_stale_broker_accepted_wake_without_worker_start(monkeypatch):
    async def run():
        engine = create_async_engine(
            'sqlite+aiosqlite:///:memory:',
            poolclass=StaticPool,
            connect_args={'check_same_thread': False},
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        async with factory() as session:
            institution = Institution(
                aicte_id='AICTE-WAKE-RECOVERY',
                name='Wake Recovery College',
                state='Delhi',
                head_name='Principal',
                contact_email='wake@example.test',
                contact_phone='9000000012',
                status='active',
            )
            session.add(institution)
            await session.flush()
            fdr = FDR(
                institution_id=institution.id,
                fdr_number='FDR-WAKE-RECOVERY',
                bank_name='SBI',
                branch='Main',
                amount=1000,
                issue_date=date.today(),
                maturity_date=date.today(),
                status='submitted',
                trust_badge='self_declared',
                declared_data={},
            )
            session.add(fdr)
            await session.flush()
            uploader = User(
                email='wake-uploader@example.test',
                full_name='Wake Uploader',
                password_hash='unused',
                role='institution',
                institution_id=institution.id,
                status='active',
                is_active=True,
            )
            session.add(uploader)
            await session.flush()
            session.add(Document(
                fdr_id=fdr.id,
                doc_type='fdr_scan',
                s3_key='wake/test.pdf',
                content_type='application/pdf',
                uploaded_by=uploader.id,
                version_no=1,
            ))
            workflow = WorkflowInstance(
                fdr_id=fdr.id,
                institution_id=institution.id,
                workflow_version='fdr-case-v1',
                execution_version=1,
                lifecycle_state='submitted',
                execution_state='not_started',
                authorization_state='not_required',
            )
            session.add(workflow)
            await session.flush()
            wake = OutboxEvent(
                aggregate_id=str(workflow.id),
                event_type='WORKFLOW_WAKE',
                payload={'workflow_instance_id': workflow.id},
                idempotency_key=f'test:workflow:{workflow.id}',
                status='sent',
                attempts=1,
                next_attempt_at=datetime.now(timezone.utc) - timedelta(minutes=2),
                sent_at=datetime.now(timezone.utc) - timedelta(minutes=2),
            )
            session.add(wake)
            await session.commit()

        monkeypatch.setattr(tasks_workflow, 'SessionLocal', factory)
        recovered = await tasks_workflow._recover_expired_leases()
        assert recovered == 1

        async with factory() as session:
            wake = await session.scalar(select(OutboxEvent).where(
                OutboxEvent.event_type == 'WORKFLOW_WAKE',
            ))
            assert wake.status == 'pending'
            assert wake.sent_at is None
            assert 'remained not_started' in wake.last_error

        await engine.dispose()

    asyncio.run(run())
