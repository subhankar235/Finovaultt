"""Durable workflow worker and transactional-outbox dispatcher."""
from __future__ import annotations
import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
import httpx
from sqlalchemy import select, func, or_
from app.core.database import SessionLocal
from .celery_app import celery_app, run_async_task
from app.core.enums import (AuthorizationState, ExecutionState, FDRStatus, TrustBadge,
    LifecycleState, VerificationLevel)
from app.models.discrepancy import Discrepancy
from app.models.document import Document
from app.models.fdr import FDR
from app.models.institution import Institution
from app.models.notification import Notification
from app.models.user import User
from app.models.workflow import (CorrectionRequest, ExceptionItem,
    OutboxEvent, VerificationRun, WorkflowCheckpoint, WorkflowEvent,
    WorkflowInstance, WorkflowNodeExecution)
from app.services import bank_verification_service, fraud_service, ocr_service, trust_score_service
from app.services.validation_service import make_extraction_result, validate_fdr
from app.services.audit_service import record
from app.services.outbox_service import dispatch_batch as dispatch_outbox_batch
from app.services.outbox_service import enqueue as enqueue_outbox
from app.services.workflow_events import publish
from app.workflows.definition import (
    LEGACY_START_NODE, LEGACY_WORKFLOW_VERSION, NODES, START_NODE,
    WORKFLOW_VERSION, next_node,
)
from app.workflows.transitions import transition as workflow_transition
from app.integrations import storage_client

logger = logging.getLogger(__name__)
MAX_NODE_FAILURES = 8
LEASE_SECONDS = 240
STALE_WAKE_SECONDS = 30
MAX_NODE_STEPS = len(NODES) + 2


class InputFailure(Exception): pass
class TransientFailure(Exception): pass


def _utcnow(): return datetime.now(timezone.utc)
def _aware(dt): return dt.replace(tzinfo=timezone.utc) if dt and dt.tzinfo is None else dt


@celery_app.task(name='app.workers.tasks_workflow.dispatch_outbox')
def dispatch_outbox_task() -> dict:
    return run_async_task(_dispatch_outbox())


async def _dispatch_outbox():
    async with SessionLocal() as session:
        result = await dispatch_outbox_batch(session)
        await session.commit()
        return result


@celery_app.task(name='app.workers.tasks_workflow.process_workflow', acks_late=True)
def process_workflow(workflow_instance_id: int) -> None:
    run_async_task(_process_workflow(workflow_instance_id))


@celery_app.task(name='app.workers.tasks_workflow.recover_expired_leases')
def recover_expired_leases() -> int:
    return run_async_task(_recover_expired_leases())


async def _recover_expired_leases() -> int:
    """Requeue lost workflow deliveries and executions whose worker lease expired."""
    now = _utcnow()
    stale_delivery_before = now - timedelta(seconds=STALE_WAKE_SECONDS)
    async with SessionLocal() as session:
        rows = list((await session.scalars(select(WorkflowInstance).where(
            WorkflowInstance.execution_state.in_([ExecutionState.RUNNING.value, ExecutionState.RETRYING.value]),
            WorkflowInstance.worker_lease_until.is_not(None),
            WorkflowInstance.worker_lease_until <= now).with_for_update(skip_locked=True).limit(100))).all())
        for instance in rows:
            running_nodes = list((await session.scalars(select(WorkflowNodeExecution).where(
                WorkflowNodeExecution.workflow_instance_id == instance.id,
                WorkflowNodeExecution.status == 'running'))).all())
            for node in running_nodes:
                node.status = 'failed'; node.finished_at = now
                node.error_class = 'WORKER_LOST'; node.error_code = 'LEASE_EXPIRED'
                node.error_message = 'Worker lease expired; operation will be retried.'
                await record(session, None, 'workflow_node_execution', node.id, 'WORKER_LOST', 'scheduler',
                    {'status': ['running','failed'], 'error_code': [None,'LEASE_EXPIRED']},
                    actor_type='system', institution_id=instance.institution_id)
            previous_state = instance.execution_state
            instance.execution_state = ExecutionState.RETRYING.value
            instance.worker_lease_until = None
            await enqueue_outbox(session, str(instance.id), 'WORKFLOW_WAKE',
                {'workflow_instance_id': instance.id, 'recovered_lease': True},
                f'workflow:{instance.id}:version:{instance.version}:lease-recovery:{int(now.timestamp())}')
            await record(session, None, 'workflow', instance.id, 'WORKER_LEASE_EXPIRED', 'scheduler',
                {'execution_state': [previous_state, ExecutionState.RETRYING.value]},
                actor_type='system', institution_id=instance.institution_id)
        # The outbox can confirm that Redis accepted a task, but not that a worker
        # actually began it. Re-arm stale sent/dead wakes and create fresh wakes
        # for orphaned active workflows so a missing consumer or lost broker
        # message cannot leave verification waiting forever.
        active = list((await session.scalars(select(WorkflowInstance).where(
            WorkflowInstance.execution_state.in_([
                ExecutionState.NOT_STARTED.value,
                ExecutionState.RUNNING.value,
                ExecutionState.RETRYING.value,
            ]),
            or_(WorkflowInstance.worker_lease_until.is_(None),
                WorkflowInstance.worker_lease_until <= now),
        ).order_by(WorkflowInstance.updated_at, WorkflowInstance.id)
          .with_for_update(skip_locked=True).limit(200))).all())
        requeued = 0
        for instance in active:
            if instance.next_wake_at and _aware(instance.next_wake_at) > now:
                continue
            has_node_execution = await session.scalar(select(WorkflowNodeExecution.id).where(
                WorkflowNodeExecution.workflow_instance_id == instance.id,
            ).limit(1))
            if instance.execution_state == ExecutionState.NOT_STARTED.value and has_node_execution:
                continue
            wakes = list((await session.scalars(select(OutboxEvent).where(
                OutboxEvent.aggregate_id == str(instance.id),
                OutboxEvent.event_type == 'WORKFLOW_WAKE',
            ).order_by(OutboxEvent.id.desc()).limit(5))).all())
            latest = wakes[0] if wakes else None
            if latest and latest.status in {'pending', 'failed', 'processing'}:
                continue
            if instance.execution_state == ExecutionState.NOT_STARTED.value and not has_node_execution:
                has_scan = await session.scalar(select(Document.id).where(
                    Document.fdr_id == instance.fdr_id,
                    Document.doc_type == 'fdr_scan',
                ).limit(1))
                if not has_scan:
                    continue
            stale_wake = bool(latest) and (
                latest.status == 'dead'
                or (latest.status == 'sent' and (
                    latest.sent_at is None
                    or _aware(latest.sent_at) <= stale_delivery_before
                ))
            )
            if stale_wake and latest:
                previous_status = latest.status
                if latest.status == 'dead':
                    latest.attempts = 0
                latest.status = 'pending'
                latest.next_attempt_at = now
                latest.sent_at = None
                latest.last_error = (
                    'Requeued: workflow remained not_started after broker publish.'
                    if instance.execution_state == ExecutionState.NOT_STARTED.value
                    else 'Requeued: workflow made no progress after broker publish.'
                )
                await record(
                    session, None, 'outbox_event', latest.id, 'WORKFLOW_WAKE_REQUEUED',
                    'scheduler', {'status': [previous_status, 'pending']},
                    actor_type='system', institution_id=instance.institution_id,
                )
                requeued += 1
            elif latest is None:
                updated = _aware(instance.updated_at) if instance.updated_at else None
                if updated is not None and updated > stale_delivery_before:
                    continue
                await enqueue_outbox(
                    session, str(instance.id), 'WORKFLOW_WAKE',
                    {'workflow_instance_id': instance.id, 'recovery': True},
                    f'workflow:{instance.id}:version:{instance.version}:recovery:{int(now.timestamp() // STALE_WAKE_SECONDS)}',
                )
                await record(
                    session, None, 'workflow', instance.id, 'WORKFLOW_WAKE_RECOVERED',
                    'scheduler', {'execution_state': [instance.execution_state, instance.execution_state]},
                    actor_type='system', institution_id=instance.institution_id,
                )
                requeued += 1
        timers = list((await session.scalars(select(WorkflowInstance).where(
            WorkflowInstance.execution_state == ExecutionState.WAITING_EVENT.value,
            WorkflowInstance.next_wake_at.is_not(None), WorkflowInstance.next_wake_at <= now)
            .with_for_update(skip_locked=True).limit(100))).all())
        for instance in timers:
            correction = await session.scalar(select(CorrectionRequest).where(
                CorrectionRequest.workflow_instance_id == instance.id,
                CorrectionRequest.status == 'open').order_by(CorrectionRequest.id.desc()).limit(1))
            if not correction: continue
            lifecycle, execution = workflow_transition(instance, 'TIMER_FIRED')
            correction.status = 'expired'; correction.responded_at = now
            instance.lifecycle_state = lifecycle; instance.execution_state = execution
            instance.next_wake_at = None; instance.worker_lease_until = None
            instance.version += 1
            fdr = await session.get(FDR, instance.fdr_id)
            if fdr:
                fdr.lifecycle_state = lifecycle; fdr.execution_state = execution
                await record(session, None, 'fdr', fdr.id, 'CORRECTION_SLA_ESCALATED', 'scheduler',
                    {'lifecycle_state': [LifecycleState.AWAITING_INSTITUTION.value, lifecycle]},
                    actor_type='system', institution_id=instance.institution_id)
                officials = list((await session.scalars(select(User.email).where(
                    User.role == 'aicte_official', User.is_active.is_(True)))).all())
                stage = f'CORRECTION-SLA-{correction.id}'
                if officials and not await session.scalar(select(Notification.id).where(
                    Notification.fdr_id == fdr.id, Notification.stage == stage, Notification.channel == 'email')):
                    recipients = ', '.join(officials)
                    notification = Notification(fdr_id=fdr.id, stage=stage, channel='email',
                        recipient=recipients, status='queued')
                    session.add(notification); await session.flush()
                    await enqueue_outbox(session, str(fdr.id), 'DELIVER_NOTIFICATION',
            {'notification_id':notification.id,'channel':'email','recipient':recipients,
                         'subject':f'FDR correction overdue: {fdr.fdr_number}',
                         'body':f'<p>Correction request {correction.id} is overdue for FDR {fdr.fdr_number}.</p>',
                         'template_version':'correction-sla-v1'},
                        f'correction-sla:{correction.id}:official-alert')
            await publish(session, instance.id, 'CORRECTION_SLA_EXPIRED',
                {'correction_request_id': correction.id}, f'correction:{correction.id}:sla-expired')
            await record(session, None, 'workflow', instance.id, 'CORRECTION_SLA_EXPIRED', 'scheduler',
                {'execution_state': [ExecutionState.WAITING_EVENT.value, execution]},
                actor_type='system', institution_id=instance.institution_id)
        await session.commit()
        return len(rows) + requeued + len(timers)


async def _claim_next_node(workflow_id: int):
    now = _utcnow()
    async with SessionLocal() as session:
        instance = await session.scalar(select(WorkflowInstance).where(
            WorkflowInstance.id == workflow_id).with_for_update())
        if not instance or instance.execution_state in {
            ExecutionState.PAUSED.value, ExecutionState.WAITING_EVENT.value,
            ExecutionState.WAITING_TIMER.value, ExecutionState.WAITING_HUMAN.value,
            ExecutionState.BLOCKED.value, ExecutionState.CANCELLED.value,
            ExecutionState.COMPLETED.value, ExecutionState.FAILED.value}:
            await session.commit(); return None
        if instance.worker_lease_until and _aware(instance.worker_lease_until) > now:
            await session.commit(); return None
        if instance.next_wake_at and _aware(instance.next_wake_at) > now:
            await session.commit(); return None
        stale_node = await session.scalar(select(WorkflowNodeExecution).where(
            WorkflowNodeExecution.workflow_instance_id == instance.id,
            WorkflowNodeExecution.node_key == instance.current_node,
            WorkflowNodeExecution.status == 'running').order_by(WorkflowNodeExecution.attempt.desc()).limit(1))
        if stale_node:
            previous_code = stale_node.error_code
            stale_node.status = 'failed'; stale_node.finished_at = now
            stale_node.error_class = 'WORKER_LOST'
            stale_node.error_code = 'LEASE_EXPIRED' if instance.worker_lease_until else 'WORKER_LOST'
            stale_node.error_message = (
                'Workflow task was redelivered after its lease expired.'
                if instance.worker_lease_until
                else 'Workflow task was recovered after its worker stopped before completion.'
            )
            await record(session, None, 'workflow_node_execution', stale_node.id, 'WORKER_LOST', 'worker',
                {'status': ['running', 'failed'], 'error_code': [previous_code, stale_node.error_code]},
                actor_type='system', institution_id=instance.institution_id)
        previous_execution_state = instance.execution_state
        previous_current_node = instance.current_node
        previous_worker_lease = instance.worker_lease_until
        if instance.execution_state == ExecutionState.NOT_STARTED.value:
            lifecycle, execution = workflow_transition(instance, 'START')
            if lifecycle: instance.lifecycle_state = lifecycle
            instance.execution_state = execution
            instance.current_node = (
                LEGACY_START_NODE if instance.workflow_version == LEGACY_WORKFLOW_VERSION
                else START_NODE
            )
        elif instance.execution_state == ExecutionState.RETRYING.value:
            _, instance.execution_state = workflow_transition(instance, 'RETRY')
        if instance.execution_state == ExecutionState.RUNNING.value:
            _, instance.execution_state = workflow_transition(instance, 'NODE_STARTED')
        node = instance.current_node or START_NODE
        if node not in NODES:
            instance.execution_state = ExecutionState.BLOCKED.value
            instance.worker_lease_until = None
            await record(session, None, 'workflow', instance.id, 'UNKNOWN_WORKFLOW_NODE', 'worker',
                {'node': [None, node]}, actor_type='system', institution_id=instance.institution_id)
            await session.commit(); return None
        prior = list((await session.scalars(select(WorkflowNodeExecution).where(
            WorkflowNodeExecution.workflow_instance_id == instance.id,
            WorkflowNodeExecution.node_key == node).order_by(WorkflowNodeExecution.attempt))).all())
        attempt = len(prior) + 1
        latest_document = await session.get(Document, instance.replay_document_id) if instance.replay_document_id else None
        if latest_document is None:
            latest_document = await session.scalar(select(Document).where(
                Document.fdr_id == instance.fdr_id, Document.doc_type == 'fdr_scan')
                .order_by(Document.version_no.desc(), Document.id.desc()))
        input_ref = instance.retry_input_ref or {'fdr_id': instance.fdr_id,
            'document_id': latest_document.id if latest_document else None,
            'document_version': latest_document.version_no if latest_document else None,
            'document_sha256': latest_document.sha256 if latest_document else None}
        input_hash = hashlib.sha256(json.dumps(input_ref, sort_keys=True).encode()).hexdigest()
        run = WorkflowNodeExecution(workflow_instance_id=instance.id, node_key=node, attempt=attempt,
            status='running', started_at=now, workflow_version=instance.workflow_version,
            triggered_by='user' if instance.replay_requested_by else 'system', input_ref=input_ref, input_hash=input_hash,
            idempotency_key=f'workflow:{instance.id}:execution:{instance.execution_version}:node:{node}:attempt:{attempt}',
            parent_execution_id=instance.retry_parent_execution_id or (prior[-1].id if prior else None),
            replay_of_id=instance.replay_from_execution_id,
            actor_user_id=instance.replay_requested_by, reason=instance.replay_reason)
        instance.current_node = node
        instance.next_wake_at = None
        instance.replay_from_execution_id = None
        instance.replay_requested_by = None
        instance.replay_reason = None
        instance.retry_input_ref = None
        instance.retry_parent_execution_id = None
        instance.worker_lease_until = now + timedelta(seconds=LEASE_SECONDS)
        instance.updated_at = now
        instance.version += 1
        session.add(run)
        await session.flush()
        await record(
            session, None, 'workflow', instance.id, 'WORKFLOW_NODE_CLAIMED', 'worker',
            {
                'execution_state': [previous_execution_state, instance.execution_state],
                'current_node': [previous_current_node, node],
                'worker_lease_until': [
                    previous_worker_lease.isoformat() if previous_worker_lease else None,
                    instance.worker_lease_until.isoformat(),
                ],
            },
            actor_type='system', institution_id=instance.institution_id,
        )
        await record(session, None, 'workflow_node_execution', run.id, 'NODE_STARTED', 'worker',
            {'node_key': [None, node], 'attempt': [None, attempt]}, actor_type='system',
            institution_id=instance.institution_id)
        await publish(session,instance.id,'node.started',{'node_execution_id':run.id,
            'node_key':node,'attempt':attempt},f'workflow-node:{run.id}:started')
        from app.services.command_workflow_service import update_workflow_reference_progress
        await update_workflow_reference_progress(session, instance.id)
        await session.commit()
        return {'run_id': run.id, 'workflow_id': instance.id, 'fdr_id': instance.fdr_id,
            'institution_id': instance.institution_id, 'node': node, 'attempt': attempt,
            'workflow_version': instance.workflow_version,
            'replay_document_id': input_ref.get('document_id'),
            'replay_of_id': run.replay_of_id}


async def _execute_node(claim: dict) -> tuple[dict, str | None]:
    async with SessionLocal() as session:
        fdr = await session.get(FDR, claim['fdr_id'])
        if not fdr: raise InputFailure('FDR record no longer exists')
        from app.services import fdr_verification_engine as engine

        async def prior_output(node_key: str) -> dict:
            result = await session.scalar(select(WorkflowNodeExecution).where(
                WorkflowNodeExecution.workflow_instance_id == claim['workflow_id'],
                WorkflowNodeExecution.node_key == node_key,
                WorkflowNodeExecution.status == 'succeeded',
            ).order_by(WorkflowNodeExecution.attempt.desc()).limit(1))
            if not result or not isinstance(result.output_ref, dict):
                raise InputFailure(f'Required workflow evidence from {node_key} is unavailable.')
            return result.output_ref

        if claim['node'] == 'get_fdr_context':
            context = await engine.get_fdr_context(
                session, fdr.id, claim.get('replay_document_id'),
            )
            document = context['latest_document']
            if not document:
                raise InputFailure('No FDR scan is available for verification.')
            return {
                'fdr_id': fdr.id, 'institution_id': fdr.institution_id,
                'document_id': document.id, 'document_version': document.version_no,
                'verification_history_count': len(context['verification_history']),
                'unresolved_discrepancy_count': len(context['discrepancies']),
            }, None

        if claim['node'] == 'retrieve_document':
            context = await prior_output('get_fdr_context')
            document = await session.get(Document, context['document_id'])
            if not document:
                raise InputFailure('The selected FDR document version no longer exists.')
            try:
                evidence = await engine.retrieve_fdr_document(document)
            except ConnectionError as exc:
                raise TransientFailure(f'Document storage temporarily unavailable: {exc}') from exc
            except ValueError as exc:
                raise InputFailure(str(exc)) from exc
            return {key: evidence[key] for key in (
                'document_id', 'version', 'storage_reference', 'sha256', 'integrity_status',
            )}, None

        if claim['node'] == 'extract_document':
            context = await engine.get_fdr_context(
                session, fdr.id, claim.get('replay_document_id'),
            )
            doc = context['latest_document']
            if not doc: raise InputFailure('No FDR scan is available for extraction')
            try:
                document = await engine.retrieve_fdr_document(doc)
            except ConnectionError as exc:
                raise TransientFailure(f'Document storage temporarily unavailable: {exc}') from exc
            except ValueError as exc:
                raise InputFailure(str(exc)) from exc
            data = document['data']
            document_sha256 = document['sha256']
            try:
                extraction_data = await engine.extract_fdr_document_data(
                    fdr, doc, data,
                )
                extracted = extraction_data['extracted']
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                raise TransientFailure(f'OCR service temporarily unavailable: {exc}') from exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 429 or exc.response.status_code >= 500:
                    raise TransientFailure(f'OCR provider HTTP {exc.response.status_code}') from exc
                raise
            except (ValueError, OSError, ImportError) as exc:
                raise InputFailure(f'Document could not be extracted: {exc}') from exc
            fdr.ocr_data = extracted.model_dump(mode='json')
            extraction_result = extraction_data['extraction']
            settings=__import__('app.core.config', fromlist=['get_settings']).get_settings()
            session.add(VerificationRun(fdr_id=fdr.id,document_id=doc.id,
                extraction_engine=settings.ocr_engine,
                engine_version=settings.ollama_model if settings.ocr_engine=='ollama_vision' else settings.ocr_engine,
                source='ocr_extraction',verification_level=VerificationLevel.EXTRACTED.value,
                idempotency_key=f"workflow:{claim['workflow_id']}:node:extract_document:attempt:{claim['attempt']}",
                declared_snapshot=fdr.declared_data or {},
                extracted_fields=extraction_result.model_dump(mode='json'),bank_result=None,
                discrepancies=[],confidence=float(extracted.confidence)))
            output = {'document_id': doc.id, 'document_sha256': document_sha256,
                      'confidence': float(extracted.confidence),
                      'extraction_result': extraction_result.model_dump(mode='json')}
            await record(session, None, 'fdr', fdr.id, 'DOCUMENT_EXTRACTED', 'workflow-worker',
                {'document_id': [None, doc.id], 'confidence': [None, float(extracted.confidence)]},
                actor_type='system', institution_id=fdr.institution_id)
            async def _index_ocr_text() -> None:
                """Best-effort: copy OCR text into RAG; never fail the node."""
                try:
                    from app.services.rag_service import ingest_fdr_ocr_data
                    await ingest_fdr_ocr_data(
                        session,
                        fdr_id=fdr.id,
                        institution_id=fdr.institution_id,
                        ocr_data=fdr.ocr_data,
                    )
                except Exception:
                    logger.warning(
                        'RAG ingest of FDR %s OCR data failed.', fdr.id, exc_info=True,
                    )
                    await session.rollback()

            if extracted.confidence <= 0:
                await session.commit()
                await _index_ocr_text()
                return output, 'correction'
            fdr.verification_level = VerificationLevel.EXTRACTED.value
            await session.commit()
            await _index_ocr_text()
            return output, None

        if claim['node'] == 'validate_fields':
            from app.schemas.verification import OcrResult
            context = await engine.get_fdr_context(
                session, fdr.id, claim.get('replay_document_id'),
            )
            doc = context['latest_document']
            if not doc: raise InputFailure('No FDR document version is available to validate')
            if claim.get('replay_of_id'):
                extraction_run = await session.scalar(select(VerificationRun).where(
                    VerificationRun.fdr_id == fdr.id, VerificationRun.document_id == doc.id,
                    VerificationRun.source == 'ocr_extraction').order_by(VerificationRun.created_at.desc()).limit(1))
                if not extraction_run:
                    raise InputFailure('Replay checkpoint has no preserved OCR extraction result for its document version')
                from app.schemas.workflow import ExtractionResult
                preserved = ExtractionResult.model_validate(extraction_run.extracted_fields)
                values = {key: field.value for key,field in preserved.fields.items()}
                values['holder_name'] = values.pop('holder', None)
                values['confidence'] = preserved.overall_confidence
                extracted = OcrResult.model_validate(values)
            else:
                extracted = OcrResult.model_validate(fdr.ocr_data or {})
            settings=__import__('app.core.config', fromlist=['get_settings']).get_settings()
            extraction_result=make_extraction_result(fdr,doc,extracted,
                settings.ollama_model if settings.ocr_engine=='ollama_vision' else settings.ocr_engine)
            if extracted.confidence <= 0:
                if claim.get('workflow_version') == LEGACY_WORKFLOW_VERSION:
                    previous_badge = fdr.trust_badge
                    fdr.trust_badge = TrustBadge.SELF_DECLARED.value
                    if previous_badge != fdr.trust_badge:
                        await record(session, None, 'fdr', fdr.id, 'VERIFICATION_UNREADABLE',
                            'workflow-worker', {'trust_badge': [previous_badge, fdr.trust_badge]},
                            actor_type='system', institution_id=fdr.institution_id)
                    await session.commit()
                return {'confidence': 0, 'extraction_result': extraction_result.model_dump(mode='json')}, 'correction'
            if claim.get('workflow_version') == LEGACY_WORKFLOW_VERSION:
                validation = await engine.validate_fdr_data(session, fdr, extraction_result)
                bank = await engine.verify_fdr_with_bank(fdr)
                discrepancies = await engine.detect_fdr_discrepancies(fdr, extracted, bank)
                decision = engine.evaluate_fdr_verification(
                    validation, [*discrepancies, *validation.discrepancies], bank,
                )
                await engine.save_fdr_verification_result(
                    session, fdr=fdr, document=doc, extracted=extracted, bank=bank,
                    discrepancies=discrepancies, validation=validation,
                    workflow_id=claim['workflow_id'], attempt=claim['attempt'],
                )
                from app.core.intelligence_config import get_intelligence_settings
                from app.services.intelligence_service import assess_fdr, build_features
                advisory = {'assessment': 'unavailable', 'summary': 'Standard scrutiny applies.'}
                if get_intelligence_settings().enabled:
                    evidence = [item.model_dump(mode='json') for item in discrepancies]
                    evidence.extend(item.model_dump(mode='json') for item in validation.discrepancies)
                    features = build_features(
                        amount=fdr.amount, issue_date=fdr.issue_date,
                        maturity_date=fdr.maturity_date, declared=fdr.declared_data or {},
                        extracted=extracted.model_dump(mode='json'), discrepancies=evidence,
                    )
                    assessment = await assess_fdr(features)
                    advisory = {key: assessment.get(key) for key in ('assessment', 'summary')}
                high = sum(item.severity == 'high' for item in [
                    *discrepancies, *validation.discrepancies,
                ])
                await session.commit()
                return {
                    'bank_found': bool(bank.found),
                    'verification_source': 'mock' if bank.found else 'none',
                    'verification_outcome': decision['outcome'],
                    'verification_reasons': decision['reasons'],
                    'bank_verification_status': bank.verification_status,
                    'validation_result': validation.model_dump(mode='json'),
                    'discrepancy_count': len(discrepancies) + len(validation.discrepancies),
                    'high_discrepancy_count': high,
                    'review_assessment': advisory,
                }, None
            validation = await engine.validate_fdr_data(session, fdr, extraction_result)
            return {'validation_result': validation.model_dump(mode='json')}, None

        if claim['node'] == 'detect_discrepancies':
            from app.schemas.verification import OcrResult
            extracted = OcrResult.model_validate(fdr.ocr_data or {})
            discrepancies = await engine.detect_fdr_discrepancies(
                fdr, extracted, None,
            )
            return {'discrepancies': [
                item.model_dump(mode='json') for item in discrepancies
            ]}, None

        if claim['node'] == 'verify_bank':
            from app.schemas.verification import OcrResult
            bank = await engine.verify_fdr_with_bank(fdr)
            extracted = OcrResult.model_validate(fdr.ocr_data or {})
            items = await engine.detect_fdr_discrepancies(fdr, extracted, bank)
            return {
                'bank_result': bank.model_dump(mode='json'),
                'discrepancies': [item.model_dump(mode='json') for item in items],
            }, None

        if claim['node'] == 'evaluate_policy':
            from app.schemas.verification import BankVerifyResponse, DiscrepancyOut
            from app.schemas.workflow import ValidationResult
            validation_output = await prior_output('validate_fields')
            bank_output = await prior_output('verify_bank')
            validation = ValidationResult.model_validate(validation_output['validation_result'])
            items = [DiscrepancyOut.model_validate(item)
                     for item in bank_output['discrepancies']]
            bank = BankVerifyResponse.model_validate(bank_output['bank_result'])
            result = engine.evaluate_fdr_verification(
                validation, [*items, *validation.discrepancies], bank,
            )
            from app.core.intelligence_config import get_intelligence_settings
            from app.services.intelligence_service import assess_fdr, build_features
            review_assessment = {
                'assessment': 'unavailable', 'summary': 'Standard scrutiny applies.',
                'evidence_indices': [], 'provider': 'none',
            }
            if get_intelligence_settings().enabled:
                evidence = [item.model_dump(mode='json') for item in items]
                evidence.extend(item.model_dump(mode='json')
                                for item in validation.discrepancies)
                features = build_features(
                    amount=fdr.amount, issue_date=fdr.issue_date,
                    maturity_date=fdr.maturity_date, declared=fdr.declared_data or {},
                    extracted=(fdr.ocr_data or {}), discrepancies=evidence,
                )
                assessment = await assess_fdr(features)
                review_assessment = {
                    key: assessment.get(key) for key in ('assessment', 'summary')
                }
            return {'decision': result, 'validation_result': validation_output['validation_result'],
                    'discrepancies': bank_output['discrepancies'],
                    'bank_result': bank_output['bank_result'],
                    'review_assessment': review_assessment}, None

        if claim['node'] == 'persist_result':
            from app.schemas.verification import BankVerifyResponse, DiscrepancyOut, OcrResult
            from app.schemas.workflow import ValidationResult
            evaluated = await prior_output('evaluate_policy')
            context = await prior_output('get_fdr_context')
            document = await session.get(Document, context['document_id'])
            if not document: raise InputFailure('The selected FDR document version no longer exists.')
            extracted = OcrResult.model_validate(fdr.ocr_data or {})
            bank = BankVerifyResponse.model_validate(evaluated['bank_result'])
            items = [DiscrepancyOut.model_validate(item)
                     for item in evaluated['discrepancies']]
            validation = ValidationResult.model_validate(evaluated['validation_result'])
            run = await engine.save_fdr_verification_result(
                session, fdr=fdr, document=document, extracted=extracted, bank=bank,
                discrepancies=items, validation=validation,
                workflow_id=claim['workflow_id'], attempt=claim['attempt'],
            )
            await session.commit()
            return {'verification_run_id': run.id, 'decision': evaluated['decision'],
                    'bank_found': bool(bank.found),
                    'bank_verification_status': bank.verification_status,
                    'discrepancy_count': len(items) + len(validation.discrepancies),
                    'high_discrepancy_count': sum(
                        item.severity == 'high'
                        for item in [*items, *validation.discrepancies]
                    )}, None

        if claim['node'] == 'route_case':
            high_rows = list((await session.scalars(select(Discrepancy).where(
                Discrepancy.fdr_id == fdr.id, Discrepancy.resolved.is_(False),
                Discrepancy.severity == 'high'))).all())
            return {'route': 'human_review',
                'high_discrepancy_count': len(high_rows),
                'discrepancy_ids': [row.id for row in high_rows],
                'routing_reason': 'Discrepancies require AICTE official scrutiny before any correction is requested.'}, 'human_review'

        raise InputFailure(f'No executor registered for workflow node {claim["node"]}')


async def _finish_node(claim: dict, output: dict, branch: str | None):
    now = _utcnow()
    async with SessionLocal() as session:
        instance = await session.scalar(select(WorkflowInstance).where(
            WorkflowInstance.id == claim['workflow_id']).with_for_update())
        node = await session.get(WorkflowNodeExecution, claim['run_id'])
        if not instance or not node or node.status != 'running':
            await session.commit(); return
        node.status = 'succeeded'; node.output_ref = output; node.finished_at = now
        node.duration_ms = max(0, int((now - _aware(node.started_at)).total_seconds() * 1000))
        state = {**(node.input_ref or {}), 'output': output, 'branch': branch,
                 'workflow_version': instance.workflow_version}
        session.add(WorkflowCheckpoint(workflow_instance_id=instance.id,
            node_execution_id=node.id, schema_version=1, state_snapshot=state))
        await record(session, None, 'workflow_node_execution', node.id, 'NODE_SUCCEEDED', 'worker',
            {'status': ['running','succeeded'], 'output': output}, actor_type='system',
            institution_id=instance.institution_id)
        await publish(session,instance.id,'node.succeeded',{'node_execution_id':node.id,
            'node_key':node.node_key,'attempt':node.attempt,'duration_ms':node.duration_ms},
            f'workflow-node:{node.id}:succeeded')
        previous_worker_lease = instance.worker_lease_until
        instance.worker_lease_until = None
        instance.updated_at = now
        previous_execution_state = instance.execution_state
        previous_current_node = instance.current_node
        previous_lifecycle_state = instance.lifecycle_state
        fdr = await session.get(FDR, instance.fdr_id)
        if node.node_key == 'route_case' or branch == 'correction':
            if branch == 'correction':
                lifecycle, execution = workflow_transition(instance, 'NEEDS_CORRECTION')
                fdr.status = FDRStatus.MISMATCH.value if node.node_key == 'route_case' else fdr.status
                fdr.lifecycle_state = LifecycleState.CORRECTION_REQUIRED.value
                fdr.execution_state = execution
                fdr.authorization_state = AuthorizationState.PENDING.value
                instance.lifecycle_state = lifecycle
                instance.execution_state = execution
                if not await session.scalar(select(CorrectionRequest.id).where(
                    CorrectionRequest.workflow_instance_id == instance.id,
                    CorrectionRequest.status == 'open')):
                    from app.models.user import User
                    institution_user = await session.scalar(select(User.id).where(
                        User.institution_id == instance.institution_id, User.role == 'institution').limit(1))
                    if institution_user:
                        correction=CorrectionRequest(workflow_instance_id=instance.id, fdr_id=fdr.id,
                            requested_by=institution_user,
                            reason='FDR scan could not be extracted or contains inconsistent required fields.',
                            required_fields=[{'discrepancy_id': item} for item in output.get('discrepancy_ids', [])],
                            due_at=now + timedelta(days=30))
                        session.add(correction); await session.flush()
                        institution=await session.get(Institution,instance.institution_id)
                        stage=f'CORRECTION-{correction.id}'
                        if institution and institution.contact_email and not await session.scalar(select(Notification.id).where(
                            Notification.fdr_id==fdr.id,Notification.stage==stage,Notification.channel=='email')):
                            import html
                            notification=Notification(fdr_id=fdr.id,stage=stage,channel='email',
                                recipient=institution.contact_email,status='queued')
                            session.add(notification);await session.flush()
                            safe_number=html.escape(fdr.fdr_number)
                            await enqueue_outbox(session,str(fdr.id),'DELIVER_NOTIFICATION',
                                {'notification_id':notification.id,'channel':'email','recipient':institution.contact_email,
                                 'subject':f'FDR correction required: {fdr.fdr_number}',
                                 'body':f'<p>Further information or a corrected scan is required for FDR {safe_number}. Sign in to your institution portal to review the case.</p>',
                                 'template_version':'correction-request-v1'},
                                f'correction:{correction.id}:notification:institution')
                instance.next_wake_at = now + timedelta(days=30)
                if not await session.scalar(select(ExceptionItem.id).where(
                    ExceptionItem.workflow_instance_id == instance.id,
                    ExceptionItem.reason_code.in_(['HIGH_DISCREPANCY','OCR_INPUT_REQUIRED']), ExceptionItem.status == 'open')):
                    session.add(ExceptionItem(workflow_instance_id=instance.id,
                        reason_code='HIGH_DISCREPANCY' if output.get('discrepancy_ids') else 'OCR_INPUT_REQUIRED',
                        priority=1, status='open', evidence_refs=[{'discrepancy_id': item} for item in output.get('discrepancy_ids', [])],
                        recommended_action='AICTE Official review or institution correction is required.'))
            else:
                lifecycle, execution = workflow_transition(instance, 'READY_FOR_REVIEW')
                instance.lifecycle_state = lifecycle
                instance.execution_state = execution
                instance.authorization_state = AuthorizationState.PENDING.value
                fdr.lifecycle_state = lifecycle
                fdr.execution_state = execution
                fdr.authorization_state = AuthorizationState.PENDING.value
                if not await session.scalar(select(ExceptionItem.id).where(
                    ExceptionItem.workflow_instance_id==instance.id,
                    ExceptionItem.reason_code=='OFFICIAL_REVIEW_REQUIRED',ExceptionItem.status=='open')):
                    latest_verification=await session.scalar(select(VerificationRun).where(
                        VerificationRun.fdr_id==fdr.id).order_by(VerificationRun.created_at.desc()).limit(1))
                    session.add(ExceptionItem(workflow_instance_id=instance.id,
                        reason_code='OFFICIAL_REVIEW_REQUIRED',priority=2,status='open',
                        evidence_refs=[{'verification_run_id':latest_verification.id} if latest_verification else
                            {'source':'declared_and_extracted_records'}],
                        recommended_action='Review the institution declaration, document extraction and any demo-gateway result; record an authorized decision.'))
            instance.current_node = None
            await publish(session, instance.id, 'WORKFLOW_ROUTED', output,
                f'workflow:{instance.id}:execution:{instance.execution_version}:routed:{node.id}')
            await record(session, None, 'workflow', instance.id, 'WORKFLOW_ROUTED', 'worker', output,
                actor_type='system', institution_id=instance.institution_id)
        else:
            _, instance.execution_state = workflow_transition(instance, 'NODE_SUCCEEDED')
            following = next_node(node.node_key, branch, instance.workflow_version)
            instance.current_node = following
            instance.version += 1
            # The current worker invocation continues directly into the next
            # node. If this process stops before claiming it, stale-workflow
            # recovery re-arms a wake using the persisted current_node state.
            await publish(session,instance.id,'state.changed',{'lifecycle_state':instance.lifecycle_state,
                'execution_state':instance.execution_state,'current_node':instance.current_node},
                f'workflow:{instance.id}:state:{instance.version}:{instance.execution_state}:{instance.current_node or "waiting"}')
        await record(
            session, None, 'workflow', instance.id, 'WORKFLOW_NODE_FINISHED', 'worker',
            {
                'execution_state': [previous_execution_state, instance.execution_state],
                'lifecycle_state': [previous_lifecycle_state, instance.lifecycle_state],
                'current_node': [previous_current_node, instance.current_node],
                'worker_lease_until': [
                    previous_worker_lease.isoformat() if previous_worker_lease else None,
                    None,
                ],
            },
            actor_type='system', institution_id=instance.institution_id,
        )
        if node.node_key == 'route_case' or branch == 'correction':
            from app.services.command_workflow_service import mark_workflow_reference_finished
            await mark_workflow_reference_finished(session, instance.id)
        await session.commit()


async def _fail_node(claim: dict, exc: Exception):
    now = _utcnow()
    async with SessionLocal() as session:
        instance = await session.scalar(select(WorkflowInstance).where(
            WorkflowInstance.id == claim['workflow_id']).with_for_update())
        node = await session.get(WorkflowNodeExecution, claim['run_id'])
        if not instance or not node: return
        previous_execution_state = instance.execution_state
        previous_lifecycle_state = instance.lifecycle_state
        previous_current_node = instance.current_node
        node.status = 'failed'; node.finished_at = now
        node.duration_ms = max(0, int((now - _aware(node.started_at)).total_seconds() * 1000))
        node.error_class = 'INPUT' if isinstance(exc, InputFailure) else 'TRANSIENT' if isinstance(exc, TransientFailure) else 'PERMANENT'
        node.error_code = type(exc).__name__
        node.error_message = str(exc)[:2000]
        instance.worker_lease_until = None
        attempts = int((await session.scalar(select(func.count(WorkflowNodeExecution.id)).where(
            WorkflowNodeExecution.workflow_instance_id == instance.id,
            WorkflowNodeExecution.node_key == node.node_key))) or 1)
        if isinstance(exc, TransientFailure) and attempts < NODES[node.node_key].max_attempts:
            _, instance.execution_state = workflow_transition(instance, 'TRANSIENT_FAILURE')
            retry_at = now + timedelta(seconds=min(NODES[node.node_key].retry_base_seconds * (2 ** (attempts - 1)), 300))
            instance.next_wake_at = retry_at
            await enqueue_outbox(session, str(instance.id), 'WORKFLOW_WAKE',
                {'workflow_instance_id': instance.id, 'retry_node': node.node_key},
                f'workflow:{instance.id}:node:{node.node_key}:retry:{attempts}',
                not_before=retry_at)
        else:
            _, instance.execution_state = workflow_transition(instance, 'PERMANENT_FAILURE')
            instance.lifecycle_state = LifecycleState.VALIDATION_FAILED.value if isinstance(exc, InputFailure) else instance.lifecycle_state
            session.add(ExceptionItem(workflow_instance_id=instance.id, reason_code=node.error_code or 'NODE_FAILURE',
                priority=1, status='open', evidence_refs=[{'node_execution_id': node.id}],
                recommended_action='Inspect the failed workflow step and retry only after the input or dependency issue is addressed.'))
            await publish(session,instance.id,'exception.created',{'node_execution_id':node.id,
                'reason_code':node.error_code or 'NODE_FAILURE'},
                f'workflow:{instance.id}:exception:node:{node.id}')
        instance.version += 1
        await record(session, None, 'workflow_node_execution', node.id, 'NODE_FAILED', 'worker',
            {'status': ['running','failed'], 'error_class': [None,node.error_class], 'error_code': [None,node.error_code]},
            actor_type='system', institution_id=instance.institution_id)
        await record(
            session, None, 'workflow', instance.id, 'WORKFLOW_NODE_FAILURE_HANDLED', 'worker',
            {
                'execution_state': [previous_execution_state, instance.execution_state],
                'lifecycle_state': [previous_lifecycle_state, instance.lifecycle_state],
                'current_node': [previous_current_node, instance.current_node],
                'next_wake_at': [None, instance.next_wake_at.isoformat() if instance.next_wake_at else None],
            },
            actor_type='system', institution_id=instance.institution_id,
        )
        await publish(session,instance.id,'node.failed',{'node_execution_id':node.id,
            'node_key':node.node_key,'error_code':node.error_code,'error_class':node.error_class},
            f'workflow-node:{node.id}:failed')
        if instance.execution_state in {
            ExecutionState.FAILED.value, ExecutionState.BLOCKED.value,
            ExecutionState.CANCELLED.value,
        }:
            from app.services.command_workflow_service import mark_workflow_reference_finished
            await mark_workflow_reference_finished(session, instance.id)
        await session.commit()


async def _process_workflow(workflow_id: int):
    # Continue through every runnable node in one invocation instead of
    # waiting for a new broker wake between nodes. This removes beat/queue
    # round-trip latency while the per-node timeout and step bound still keep
    # one invocation bounded.
    for _ in range(MAX_NODE_STEPS):
        claim = await _claim_next_node(workflow_id)
        if not claim: return
        try:
            output, branch = await asyncio.wait_for(_execute_node(claim), timeout=NODES[claim['node']].timeout_seconds)
            await _finish_node(claim, output, branch)
        except Exception as exc:
            logger.exception('workflow node failed workflow=%s node=%s', workflow_id, claim['node'])
            if isinstance(exc, asyncio.TimeoutError):
                exc = TransientFailure(f'Node timed out after {NODES[claim["node"]].timeout_seconds}s')
            await _fail_node(claim, exc)
            return
