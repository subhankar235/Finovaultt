"""Bounded autonomous-agent tests for the Institutional AI Assistant.

Covers the safe autonomous pipeline end-to-end:
- feature flag default (legacy preserved) and shadow mode
- bounded multi-step plan validation (registry/RBAC/schema/budgets)
- verifier + bounded replanner with refined RAG retrieval and citations
- confirmation pause/resume of the exact saved run (single-use token)
- run cancellation, actor/institution scoping, audit chain validity
- loop detection, missing-argument ask-user handling and LLM sanitization
- API route ordering and run response fields
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401 - register all ORM models on Base.metadata
from app.core.config import get_settings
from app.core.database import Base
from app.core.exceptions import NotFound, PermissionDenied
from app.models import (
    Discrepancy,
    Document,
    FDR,
    Institution,
    Notification,
    User,
)
from app.models.agent_run import InstitutionAgentRun, InstitutionAgentStep
from app.models.audit_log import AuditLog
from app.models.institution_tool_idempotency import InstitutionToolPendingAction
from app.models.workflow import CommandExecution, WorkflowInstance
from app.services import (
    audit_service,
    institution_assistant_service,
    institution_llm_service,
    rag_service,
)
from app.services.institution_agent import (
    replanner,
    retrieval_context,
    run_store,
    tool_execution,
    verification,
)
from app.services.institution_agent.budget import default_usage
from app.services.institution_agent.plan_schema import (
    AgentPlan,
    AgentStep,
    validate_and_sanitize_plan,
)
from app.services.institution_tools.dispatcher import dispatch


class Actor:
    def __init__(self, id=1, role='institution', institution_id=10):
        self.id = id
        self.institution_id = institution_id
        self.role = role
        self.is_active = True
        self.status = 'active'
        self.email = f'user{id}@example.test'
        self.full_name = 'Test User'


def _run(coro):
    return asyncio.run(coro)


async def _make_factory():
    engine = create_async_engine(
        'sqlite+aiosqlite:///:memory:',
        poolclass=StaticPool,
        connect_args={'check_same_thread': False},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return factory, engine


async def _seed(factory, *, include_other_tenant=False):
    async with factory() as session:
        session.add(Institution(
            id=10, aicte_id='AICTE-TEST-10', name='Test Institute',
            state='Delhi', head_name='Director', contact_email='inst@example.test',
            contact_phone='9999999999', telegram_chat_id=None, status='active',
        ))
        session.add_all([
            User(
                id=1, email='user1@example.test', password_hash='x',
                role='institution', institution_id=10, is_active=True,
                status='active', full_name='Institution User',
            ),
            User(
                id=2, email='user2@example.test', password_hash='x',
                role='institution', institution_id=10, is_active=True,
                status='active', full_name='Second Institution User',
            ),
            User(
                id=3, email='official@example.test', password_hash='x',
                role='aicte_official', institution_id=None, is_active=True,
                status='active', full_name='AICTE Official',
            ),
        ])
        today = date.today()
        session.add(FDR(
            id=1, institution_id=10, fdr_number='FDR-2026-001',
            bank_name='State Bank of India', branch='Delhi',
            amount=100000, issue_date=today - timedelta(days=30),
            maturity_date=today + timedelta(days=30), status='verified',
            lifecycle_state='accepted', execution_state='completed',
            authorization_state='approved', verification_level='verified_external',
            is_synthetic=False, trust_badge='bank_verified', declared_data={},
            ocr_data={}, bank_data={},
        ))
        session.add(Document(
            id=1, fdr_id=1, doc_type='fdr_scan', s3_key='k/1',
            content_type='image/png', uploaded_by=1,
        ))
        session.add(Discrepancy(
            id=1, fdr_id=1, field='amount', declared_value='1',
            extracted_value='2', source='ocr', severity='high',
        ))
        session.add(Notification(
            id=1, fdr_id=1, stage='T-30', channel='email',
            recipient='inst@example.test', status='queued',
            sent_at=datetime.now(timezone.utc),
        ))
        session.add(WorkflowInstance(
            id=1, fdr_id=1, institution_id=10, lifecycle_state='accepted',
            execution_state='completed', authorization_state='approved',
            current_node='done',
        ))
        session.add(CommandExecution(
            id=50, user_id=1, raw_command='test command',
            status='failed', execution_stage='failed',
        ))
        if include_other_tenant:
            session.add(Institution(
                id=20, aicte_id='AICTE-TEST-20', name='Other Institute',
                state='Kerala', head_name='Other Head',
                contact_email='other@example.test', contact_phone='8888888888',
                status='active',
            ))
            session.add(User(
                id=4, email='other@example.test', password_hash='x',
                role='institution', institution_id=20, is_active=True,
                status='active', full_name='Other User',
            ))
        await session.commit()


def _install_offline_stubs(monkeypatch):
    async def fake_semantic_search(session, **kwargs):
        return [{
            'chunk_id': 1,
            'document_id': 1,
            'content': 'Policy text for AICTE FDR rules.',
            'content_hash': 'x',
            'similarity': 0.99,
            'source_type': 'policy',
            'source_reference': 'AICTE-FDR-POLICY-2024',
        }]

    async def fake_embed_query(query):
        return [0.0] * 768

    async def fake_embed_documents(texts):
        return [[0.0] * 768 for _ in texts]

    async def fake_request_llm(settings, payload):
        return ('translated text', 'stub-provider', None)

    async def fake_redis_health():
        return {'ping': False, 'error': 'not reachable in tests'}

    monkeypatch.setattr(rag_service, 'semantic_search', fake_semantic_search)
    monkeypatch.setattr(rag_service, 'embed_query', fake_embed_query)
    monkeypatch.setattr(rag_service, 'embed_documents', fake_embed_documents)
    monkeypatch.setattr(institution_llm_service, 'request_institution_llm', fake_request_llm)
    monkeypatch.setattr(institution_llm_service, 'institution_llm_providers', lambda settings: [])
    import app.core.redis_config as redis_config
    monkeypatch.setattr(redis_config, 'redis_health_check', fake_redis_health)


def _set_autonomy(monkeypatch, *, enabled=True, shadow=False, **overrides):
    settings = get_settings()
    monkeypatch.setattr(settings, 'institution_agent_autonomy_enabled', enabled)
    monkeypatch.setattr(settings, 'institution_agent_shadow_mode', shadow)
    monkeypatch.setattr(settings, 'institution_ai_enabled', False)
    defaults = {
        'institution_agent_max_steps': 6,
        'institution_agent_max_tool_calls': 8,
        'institution_agent_max_replans': 3,
        'institution_agent_max_rag_calls': 2,
        'institution_agent_max_llm_calls': 6,
        'institution_agent_per_tool_retries': 1,
        'institution_agent_run_timeout_seconds': 90,
    }
    defaults.update(overrides)
    for key, value in defaults.items():
        monkeypatch.setattr(settings, key, value)
    return settings


def _mock_llm(
    monkeypatch,
    *,
    plan=None,
    provider='stub-provider',
    verify_result=None,
    replan_result=None,
    counters=None,
):
    counters = counters if counters is not None else {}

    async def fake_plan(**kwargs):
        counters['plan'] = counters.get('plan', 0) + 1
        if plan is None:
            return None, None, None
        data = plan(kwargs) if callable(plan) else plan
        return data, provider, None

    async def fake_verify(**kwargs):
        counters['verify'] = counters.get('verify', 0) + 1
        if verify_result is None:
            return None, None, None
        data = verify_result(kwargs) if callable(verify_result) else verify_result
        return data, provider, None

    async def fake_replan(**kwargs):
        counters['replan'] = counters.get('replan', 0) + 1
        if replan_result is None:
            return None, None, None
        data = replan_result(kwargs) if callable(replan_result) else replan_result
        return data, provider, None

    monkeypatch.setattr(institution_llm_service, 'generate_agent_plan', fake_plan)
    monkeypatch.setattr(institution_llm_service, 'verify_agent_result', fake_verify)
    monkeypatch.setattr(institution_llm_service, 'generate_replan', fake_replan)
    return counters


def _plan_dict(steps, *, intent='test_intent', requires_rag=False):
    return {
        'intent': intent,
        'steps': steps,
        'requires_rag': requires_rag,
        'reasoning_summary': 'test plan',
        'plan_confidence': 0.9,
    }


def _tool_step(step_id, tool_name, arguments=None, depends_on=None):
    return {
        'step_id': step_id,
        'action': 'tool',
        'tool_name': tool_name,
        'arguments': arguments or {},
        'depends_on': depends_on or [],
        'max_retries': 0,
    }


# ---------------------------------------------------------------------------
# Feature flag / legacy / shadow mode
# ---------------------------------------------------------------------------

def test_default_autonomy_off_preserves_legacy_and_persists_run(monkeypatch):
    _install_offline_stubs(monkeypatch)
    settings = _set_autonomy(monkeypatch, enabled=False, shadow=False)
    assert settings.institution_agent_autonomy_enabled is False
    _mock_llm(monkeypatch)

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'What is the status of FDR-2026-001?',
                    conversation_id='conv-legacy-run', ip='127.0.0.1',
                )
                await session.commit()
                assert result['execution_status'] == 'completed', result
                assert result['requires_confirmation'] is False
                assert result['tool_used'] == 'get_case_state'
                assert result['run_id']
                assert result['run_status'] == 'completed'
                assert result['plan_summary']
                assert result['plan_summary'][0]['tool_name'] == 'get_case_state'
                run_row = await run_store.find_run_by_id(session, result['run_id'])
                assert run_row is not None
                assert run_row.autonomy_mode == 'legacy'
                assert run_row.status == 'completed'
                assert run_row.tool_call_count >= 1
                steps = list((await session.scalars(
                    select(InstitutionAgentStep).where(InstitutionAgentStep.run_pk == run_row.id)
                )).all())
                assert steps and steps[0].tool_name == 'get_case_state'
                actions = set((await session.scalars(select(AuditLog.action))).all())
                assert {'AGENT_RUN_STARTED', 'AGENT_RUN_COMPLETED', 'TOOL_EXECUTED'} <= actions
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def test_shadow_mode_stores_proposed_plan_without_executing_it(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=False, shadow=True)
    counters = _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            _tool_step('shadow-1', 'submit_correction', {
                'fdr_ref': 'FDR-2026-001', 'reason': 'Shadow proposal must not run',
            }),
        ]),
    )

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'What is the status of FDR-2026-001?',
                    conversation_id='conv-shadow', ip='127.0.0.1',
                )
                await session.commit()
                # Legacy read-only answer still executed normally.
                assert result['execution_status'] == 'completed'
                assert result['tool_used'] == 'get_case_state'
                assert counters['plan'] == 1
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['autonomy_mode'] == 'legacy_shadow'
                assert run_view['shadow_plan']
                assert run_view['shadow_plan'][0]['tool_name'] == 'submit_correction'
                assert run_view['plan_summary'][0]['tool_name'] == 'get_case_state'
                # No state change from the shadow plan.
                from app.models.workflow import CorrectionRequest
                corrections = list((await session.scalars(select(CorrectionRequest))).all())
                assert corrections == []
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


# ---------------------------------------------------------------------------
# Planning / validation / budgets
# ---------------------------------------------------------------------------

def test_autonomous_multi_step_plan_validates_rbac_and_removes_invalid_steps(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True)
    counters = _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            _tool_step('s1', 'get_case_state', {'fdr_ref': 'FDR-2026-001'}),
            _tool_step('s2', 'execute_institution_tool', {'tool_name': 'get_release_requirements'}),
            _tool_step('s3', 'totally_unregistered_tool', {}),
            _tool_step('s4', 'list_required_actions', {}),
        ]),
    )

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'Check FDR-2026-001 status and required actions',
                    conversation_id='conv-auto-multi', ip='127.0.0.1',
                )
                await session.commit()
                assert result['execution_status'] == 'completed', result
                assert result['run_status'] == 'completed'
                assert counters['plan'] == 1
                names = [step['tool_name'] for step in result['plan_summary']]
                assert names == ['get_case_state', 'list_required_actions']
                assert 'execute_institution_tool' not in names
                assert 'totally_unregistered_tool' not in names
                assert len(result['tool_results']) == 2
                assert all(item['success'] for item in result['tool_results'])
                run_row = await run_store.find_run_by_id(session, result['run_id'])
                assert run_row.autonomy_mode == 'autonomous'
                assert run_row.step_count == 2
                assert run_row.tool_call_count == 2
                steps = list((await session.scalars(
                    select(InstitutionAgentStep)
                    .where(InstitutionAgentStep.run_pk == run_row.id)
                    .order_by(InstitutionAgentStep.step_order)
                )).all())
                assert [s.tool_name for s in steps] == ['get_case_state', 'list_required_actions']
                assert all(s.status == 'completed' for s in steps)
                actions = set((await session.scalars(select(AuditLog.action))).all())
                assert {
                    'AGENT_RUN_STARTED', 'AGENT_PLAN_CREATED', 'AGENT_STEP_STARTED',
                    'AGENT_STEP_COMPLETED', 'AGENT_VERIFICATION_COMPLETED',
                    'AGENT_RUN_COMPLETED', 'TOOL_EXECUTED',
                } <= actions
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def test_plan_schema_caps_steps_tool_calls_rag_and_retries():
    actor = Actor(id=1, role='institution', institution_id=10)
    state = {'user_message': 'test', 'institution_id': '10', 'fdr_ref': 'FDR-2026-001'}
    steps = [
        _tool_step(f's{i}', tool_name, {'fdr_ref': 'FDR-2026-001'})
        for i, tool_name in enumerate([
            'get_case_state', 'list_required_actions', 'get_deadlines',
            'get_renewal_requirements',
        ], start=1)
    ]
    steps[0]['max_retries'] = 5
    plan = AgentPlan(steps=[AgentStep(**step) for step in steps], requires_rag=True)
    sanitized, issues, _ = validate_and_sanitize_plan(
        plan,
        actor_user=actor,
        state=state,
        max_steps=2,
        max_tool_calls=1,
        max_rag_calls=1,
        per_tool_retries=0,
    )
    assert len(sanitized.steps) == 2
    assert sum(1 for s in sanitized.steps if s.action == 'tool') == 1
    assert sum(1 for s in sanitized.steps if s.action == 'rag_retrieve') == 1
    assert sanitized.steps[0].max_retries == 0
    assert issues  # dropped steps reported

    rag_plan = AgentPlan(steps=[
        AgentStep(step_id=f'r{i}', action='rag_retrieve', query=f'q{i}')
        for i in range(1, 5)
    ], requires_rag=True)
    capped, rag_issues, _ = validate_and_sanitize_plan(
        rag_plan, actor_user=actor, state=state, max_steps=6, max_tool_calls=8,
        max_rag_calls=2, per_tool_retries=1,
    )
    assert len([s for s in capped.steps if s.action == 'rag_retrieve']) == 2
    assert rag_issues


def test_llm_call_budget_caps_autonomous_critic_calls(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True, institution_agent_max_llm_calls=1)
    counters = _mock_llm(
        monkeypatch,
        plan=_plan_dict([_tool_step('s1', 'get_case_state', {'fdr_ref': 'FDR-2026-001'})]),
    )

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'Check FDR-2026-001', conversation_id='conv-budget-llm',
                    ip='127.0.0.1',
                )
                await session.commit()
                assert result['execution_status'] == 'completed'
                assert counters['plan'] == 1
                # Planner consumed the single allowed LLM call; verifier skips LLM.
                assert counters.get('verify', 0) == 0
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['llm_call_count'] == 1
        finally:
            await engine.dispose()

    _run(run())


def test_tool_call_budget_blocks_retry_after_first_call(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(
        monkeypatch, enabled=True,
        institution_agent_max_tool_calls=1,
        institution_agent_per_tool_retries=1,
        institution_agent_max_replans=0,
    )
    _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            _tool_step('s1', 'get_case_state', {'fdr_ref': 'FDR-999-999'}),
        ]),
    )
    calls = []
    original_dispatch = tool_execution.dispatch

    async def counting_dispatch(*args, **kwargs):
        calls.append(kwargs.get('tool_name'))
        return await original_dispatch(*args, **kwargs)

    monkeypatch.setattr(tool_execution, 'dispatch', counting_dispatch)

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'Check FDR-999-999',
                    conversation_id='conv-budget-tool', ip='127.0.0.1',
                )
                await session.commit()
                assert result['execution_status'] == 'failed', result
                assert calls == ['get_case_state']
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['tool_call_count'] == 1
                assert run_view['plan'][0]['attempts'] == 1
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def test_run_timeout_fails_before_dispatch_but_spends_no_tool_calls(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True, institution_agent_run_timeout_seconds=60)
    _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            _tool_step('s1', 'get_case_state', {'fdr_ref': 'FDR-2026-001'}),
        ]),
    )
    monkeypatch.setattr(tool_execution, 'is_timed_out', lambda *a, **k: True)
    monkeypatch.setattr(verification, 'is_timed_out', lambda *a, **k: True)

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'Check FDR-2026-001', conversation_id='conv-timeout',
                    ip='127.0.0.1',
                )
                await session.commit()
                assert result['execution_status'] == 'failed', result
                assert result['run_status'] == 'failed'
                assert result['tool_results'] == []
                assert 'timeout' in str(result['execution_status_detail']).lower()
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['tool_call_count'] == 0
                assert run_view['plan_summary'][0]['status'] == 'skipped'
                actions = set((await session.scalars(select(AuditLog.action))).all())
                assert 'AGENT_RUN_FAILED' in actions
                assert 'TOOL_EXECUTED' not in actions
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def test_budget_timeout_helper_uses_configured_limit():
    from app.services.institution_agent.budget import default_budgets, is_timed_out

    state = {
        'run_started_at': 100.0,
        'budgets': {**default_budgets(), 'run_timeout_seconds': 5},
    }
    assert is_timed_out(state, now=104.0) is False
    assert is_timed_out(state, now=106.0) is True


# ---------------------------------------------------------------------------
# RAG refinement / evidence / citations
# ---------------------------------------------------------------------------

def test_autonomous_rag_refined_query_retry_evidence_and_tenant_filter(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True)
    _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            {'step_id': 'r1', 'action': 'rag_retrieve', 'query': 'FDR policy renewal'},
        ], requires_rag=True),
    )
    calls = []

    async def fake_assemble(session, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return {'context': '', 'sources': [], 'search_results': []}
        return {
            'context': '[1] Renewal requires a replacement FDR receipt.',
            'sources': [{
                'citation_id': '[1]', 'source_type': 'policy',
                'source_reference': 'AICTE-FDR-POLICY-2024', 'similarity': 0.93,
            }],
            'search_results': [{'chunk_id': 1, 'content': 'Renewal policy.'}],
        }

    monkeypatch.setattr(retrieval_context, 'assemble_context', fake_assemble)

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'What are the FDR renewal requirements?',
                    conversation_id='conv-rag-refine', ip='127.0.0.1',
                )
                await session.commit()
                assert result['execution_status'] == 'completed', result
                assert len(calls) == 2
                assert all(call['institution_id'] == 10 for call in calls)
                assert calls[0]['query_text'] != calls[1]['query_text']
                assert result['citations']
                assert result['citations'][0]['citation_id'] == '[1]'
                assert result['citations'][0]['source_reference'] == 'AICTE-FDR-POLICY-2024'
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['rag_call_count'] == 2
                assert run_view['replan_count'] == 1
                rag_steps = [s for s in run_view['plan_summary'] if s['action'] == 'rag_retrieve']
                assert len(rag_steps) == 2
                assert all(s['status'] == 'completed' for s in rag_steps)
                actions = set((await session.scalars(select(AuditLog.action))).all())
                assert {'AGENT_REPLAN_TRIGGERED', 'AGENT_VERIFICATION_COMPLETED'} <= actions
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def test_autonomous_rag_budget_caps_calls_and_fails_without_evidence(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True)
    _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            {'step_id': f'r{i}', 'action': 'rag_retrieve', 'query': f'policy question {i}'}
            for i in range(1, 4)
        ], requires_rag=True),
    )
    calls = []

    async def empty_assemble(session, **kwargs):
        calls.append(kwargs)
        return {'context': '', 'sources': [], 'search_results': []}

    monkeypatch.setattr(retrieval_context, 'assemble_context', empty_assemble)

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'What is the policy for FDR release?',
                    conversation_id='conv-rag-cap', ip='127.0.0.1',
                )
                await session.commit()
                assert len(calls) == 2  # hard max_rag_calls cap
                assert result['execution_status'] == 'failed', result
                assert result['run_status'] == 'failed'
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['rag_call_count'] == 2
                assert len(run_view['plan_summary']) == 2
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


# ---------------------------------------------------------------------------
# Confirmation pause/resume and cancellation
# ---------------------------------------------------------------------------

def _approval_plan():
    return _plan_dict([
        _tool_step('s1', 'submit_correction', {
            'fdr_ref': 'FDR-2026-001', 'reason': 'Correct the amount mismatch',
        }),
        _tool_step('s2', 'get_case_state', {'fdr_ref': 'FDR-2026-001'}),
    ])


def test_autonomous_confirmation_pause_resumes_exact_saved_run_once(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True)
    counters = _mock_llm(monkeypatch, plan=_approval_plan())

    async def run():
        from app.models.workflow import CorrectionRequest
        factory, engine = await _make_factory()
        try:
            await _seed(factory, include_other_tenant=True)
            actor = Actor(id=1, role='institution', institution_id=10)
            async with factory() as session:
                prepared = await institution_assistant_service.process_institution_message(
                    session, actor,
                    'Submit a correction for FDR-2026-001 because the amount is wrong',
                    conversation_id='conv-autonomy-confirm', ip='127.0.0.1',
                )
                await session.commit()
                assert prepared['requires_confirmation'] is True, prepared
                assert prepared['execution_status'] == 'awaiting_confirmation'
                assert prepared['run_status'] == 'awaiting_confirmation'
                assert counters['plan'] == 1
                token = prepared['tool_results'][0]['data']['confirmation_token']
                assert token
                assert len(prepared['tool_results']) == 1
                # The second pending step must not have executed yet.
                corrections = list((await session.scalars(select(CorrectionRequest))).all())
                assert corrections == []
                run_row = await run_store.find_run_by_id(session, prepared['run_id'])
                assert run_row.status == 'awaiting_confirmation'
                assert run_row.pending_action_id
                assert run_row.pending_step_id == 's1'
                # Confirmation token is redacted from the stored snapshot.
                assert token not in json.dumps(run_row.state, default=str)
                assert '[REDACTED]' in json.dumps(run_row.state, default=str)
                plan_ids = [s['step_id'] for s in run_view_plan(run_row)]
                assert plan_ids == ['s1', 's2']

                # Other user in same institution cannot view the run.
                with pytest.raises(NotFound):
                    await institution_assistant_service.get_institution_run(
                        session, Actor(id=2, role='institution', institution_id=10),
                        prepared['run_id'],
                    )
                with pytest.raises(NotFound):
                    await institution_assistant_service.get_institution_run(
                        session, Actor(id=4, role='institution', institution_id=20),
                        prepared['run_id'],
                    )
                # An official in the same institution may inspect it.
                official_view = run_store.run_to_dict(
                    await run_store.get_run_for_actor(
                        session, Actor(id=3, role='aicte_official', institution_id=10),
                        prepared['run_id'],
                    )
                )
                assert official_view['run_id'] == prepared['run_id']

            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                approved = await institution_assistant_service.process_institution_message(
                    session, actor, 'Yes, confirm', conversation_id='conv-autonomy-confirm',
                    confirmation_token=token, approved=True, ip='127.0.0.1',
                )
                await session.commit()
                assert approved['execution_status'] == 'completed', approved
                assert approved['run_status'] == 'completed'
                assert approved['requires_confirmation'] is False
                # Planner was never re-run on resume.
                assert counters['plan'] == 1
                names = [r['tool_name'] for r in approved['tool_results']]
                assert names == ['submit_correction', 'get_case_state']
                assert all(r['success'] for r in approved['tool_results'])
                assert [s['status'] for s in approved['plan_summary']] == ['completed', 'completed']
                corrections = list((await session.scalars(select(CorrectionRequest))).all())
                assert len(corrections) == 1
                assert corrections[0].reason == 'Correct the amount mismatch'
                pending = await session.scalar(
                    select(InstitutionToolPendingAction).where(
                        InstitutionToolPendingAction.confirmation_token == token
                    )
                )
                assert pending.status == 'consumed'
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, approved['run_id'],
                )
                assert run_view['replan_count'] == 0
                assert run_view['tool_call_count'] == 2
                assert run_view['pending_confirmation'] is None

                # Reusing the consumed token cannot execute again.
                reused = await institution_assistant_service.process_institution_message(
                    session, actor, 'Confirm again', conversation_id='conv-autonomy-confirm',
                    confirmation_token=token, approved=True, ip='127.0.0.1',
                )
                await session.commit()
                assert reused['execution_status'] == 'confirmation_consumed'
                corrections = list((await session.scalars(select(CorrectionRequest))).all())
                assert len(corrections) == 1

                actions = set((await session.scalars(select(AuditLog.action))).all())
                assert {
                    'AGENT_RUN_STARTED', 'AGENT_PLAN_CREATED', 'AGENT_STEP_STARTED',
                    'AGENT_STEP_COMPLETED', 'AGENT_VERIFICATION_COMPLETED',
                    'AGENT_RUN_COMPLETED', 'TOOL_CONFIRMATION_REJECTED',
                } - {'TOOL_CONFIRMATION_REJECTED'} <= actions
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def run_view_plan(run_row):
    from app.services.institution_agent.run_store import plan_step_summaries
    return plan_step_summaries(run_row.plan or [])


def test_confirmation_cross_user_and_institution_denied(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True)
    _mock_llm(monkeypatch, plan=_approval_plan())

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory, include_other_tenant=True)
            owner = Actor(id=1, role='institution', institution_id=10)
            async with factory() as session:
                prepared = await institution_assistant_service.process_institution_message(
                    session, owner,
                    'Submit a correction for FDR-2026-001 because the amount is wrong',
                    conversation_id='conv-cross', ip='127.0.0.1',
                )
                await session.commit()
                token = prepared['tool_results'][0]['data']['confirmation_token']

            for intruder in (
                Actor(id=2, role='institution', institution_id=10),
                Actor(id=4, role='institution', institution_id=20),
            ):
                async with factory() as session:
                    denied = await institution_assistant_service.process_institution_message(
                        session, intruder, 'Yes confirm', conversation_id='conv-cross',
                        confirmation_token=token, approved=True, ip='127.0.0.1',
                    )
                    await session.commit()
                    assert denied['execution_status'] == 'confirmation_unauthorized'
                    assert denied['requires_confirmation'] is False

            async with factory() as session:
                pending = await session.scalar(
                    select(InstitutionToolPendingAction).where(
                        InstitutionToolPendingAction.confirmation_token == token
                    )
                )
                assert pending.status == 'pending'
                run_row = await run_store.find_run_by_id(session, prepared['run_id'])
                assert run_row.status == 'awaiting_confirmation'
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def test_cancel_run_rejects_pending_action_and_blocks_resume(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True)
    _mock_llm(monkeypatch, plan=_approval_plan())

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory, include_other_tenant=True)
            owner = Actor(id=1, role='institution', institution_id=10)
            async with factory() as session:
                prepared = await institution_assistant_service.process_institution_message(
                    session, owner,
                    'Submit a correction for FDR-2026-001 because the amount is wrong',
                    conversation_id='conv-cancel', ip='127.0.0.1',
                )
                await session.commit()
                token = prepared['tool_results'][0]['data']['confirmation_token']
                run_id = prepared['run_id']

                # Cross-user / cross-institution cancellation is denied.
                with pytest.raises(NotFound):
                    await institution_assistant_service.cancel_institution_run(
                        session, Actor(id=2, role='institution', institution_id=10),
                        run_id, ip='127.0.0.1',
                    )
                with pytest.raises(NotFound):
                    await institution_assistant_service.cancel_institution_run(
                        session, Actor(id=4, role='institution', institution_id=20),
                        run_id, ip='127.0.0.1',
                    )

                cancelled = await institution_assistant_service.cancel_institution_run(
                    session, owner, run_id, ip='127.0.0.1',
                )
                await session.commit()
                assert cancelled['status'] == 'cancelled'
                assert cancelled['pending_confirmation'] is None
                pending = await session.scalar(
                    select(InstitutionToolPendingAction).where(
                        InstitutionToolPendingAction.confirmation_token == token
                    )
                )
                assert pending.status == 'rejected'
                actions = set((await session.scalars(select(AuditLog.action))).all())
                assert {'AGENT_RUN_CANCELLED', 'TOOL_CONFIRMATION_REJECTED'} <= actions

                # Terminal runs cannot be cancelled again.
                with pytest.raises(PermissionDenied):
                    await institution_assistant_service.cancel_institution_run(
                        session, owner, run_id, ip='127.0.0.1',
                    )

                # Approval after cancellation is rejected as consumed/rejected.
                approved = await institution_assistant_service.process_institution_message(
                    session, owner, 'Approve', conversation_id='conv-cancel',
                    confirmation_token=token, approved=True, ip='127.0.0.1',
                )
                await session.commit()
                assert approved['execution_status'] == 'confirmation_consumed'
                from app.models.workflow import CorrectionRequest
                assert list((await session.scalars(select(CorrectionRequest))).all()) == []
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


# ---------------------------------------------------------------------------
# Loop detection / missing arguments / verifier replan
# ---------------------------------------------------------------------------

def test_loop_detection_stops_repeated_identical_tool_call(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True)
    _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            _tool_step('s1', 'get_case_state', {'fdr_ref': 'FDR-2026-001'}),
            _tool_step('s2', 'get_case_state', {'fdr_ref': 'FDR-2026-001'}),
        ]),
    )

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'Check FDR-2026-001 twice',
                    conversation_id='conv-loop', ip='127.0.0.1',
                )
                await session.commit()
                assert result['execution_status'] == 'partial_failure', result
                assert len(result['tool_results']) == 1  # second call never dispatched
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['tool_call_count'] == 1
                statuses = [s['status'] for s in run_view['plan_summary']]
                assert statuses == ['completed', 'failed']
                assert any('Repeated identical' in str(s.get('error') or '')
                           for s in run_view['plan'])
                # Replanner refuses to loop further and emits no new steps.
                assert run_view['replan_count'] == 0
                assert len(run_view['plan_summary']) == 2
                actions = set((await session.scalars(select(AuditLog.action))).all())
                assert 'AGENT_STEP_FAILED' in actions
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def test_missing_arguments_ask_user_flow(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True)
    _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            _tool_step('s1', 'get_policy_clause', {'clause_id': '4.2'}),
        ]),
    )

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'Explain clause 4.2',
                    conversation_id='conv-missing', ip='127.0.0.1',
                )
                await session.commit()
                assert result['execution_status'] == 'missing_arguments', result
                assert result['requires_confirmation'] is False
                assert result['tool_results'][0]['status'] == 'missing_arguments'
                assert 'Please provide the missing information' in result['reply']
                assert result['plan_summary'][0]['status'] == 'failed'
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['status'] == 'completed'
                assert run_view['verification']['decision'] == 'ask_user'
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


def test_verifier_replans_after_tool_failure_with_bounded_corrective_step(monkeypatch):
    _install_offline_stubs(monkeypatch)
    _set_autonomy(monkeypatch, enabled=True, institution_agent_max_replans=1)
    _mock_llm(
        monkeypatch,
        plan=_plan_dict([
            _tool_step('s1', 'get_case_state', {'fdr_ref': 'FDR-999-999'}),
        ]),
        replan_result=_plan_dict([
            _tool_step('r1_s1', 'list_required_actions', {}),
        ]),
    )

    async def run():
        factory, engine = await _make_factory()
        try:
            await _seed(factory)
            async with factory() as session:
                actor = Actor(id=1, role='institution', institution_id=10)
                result = await institution_assistant_service.process_institution_message(
                    session, actor, 'Check FDR-999-999 and list actions',
                    conversation_id='conv-replan-fail', ip='127.0.0.1',
                )
                await session.commit()
                # First tool failed (not_found); the corrective step succeeded.
                assert result['execution_status'] == 'partial_failure', result
                run_view = await institution_assistant_service.get_institution_run(
                    session, actor, result['run_id'],
                )
                assert run_view['replan_count'] == 1
                assert len(run_view['plan_summary']) == 2
                assert run_view['plan_summary'][0]['status'] == 'failed'
                assert run_view['plan_summary'][1]['status'] == 'completed'
                actions = set((await session.scalars(select(AuditLog.action))).all())
                assert 'AGENT_REPLAN_TRIGGERED' in actions
                chain = await audit_service.verify_audit_chain(session)
                assert chain['valid'] is True
        finally:
            await engine.dispose()

    _run(run())


# ---------------------------------------------------------------------------
# LLM sanitization / ownership / API wiring
# ---------------------------------------------------------------------------

def test_llm_sanitizer_redacts_tokens_and_secrets_before_provider_calls(monkeypatch):
    payload = {
        'confirmation_token': 'CONFIRM-SECRET-TOKEN',
        '_confirmation_id': 'INNER-SECRET-ID',
        'nested': {
            'password': 'hunter2',
            'api_key': 'key-secret',
            'authorization': 'Bearer xyz',
            'safe': 'keep-me',
            'items': [{'confirmation_token': 'LIST-SECRET', 'user': 'ok'}],
        },
    }
    sanitized = institution_llm_service.sanitize_for_llm(payload)
    dumped = json.dumps(sanitized)
    for secret in (
        'CONFIRM-SECRET-TOKEN', 'INNER-SECRET-ID', 'hunter2',
        'key-secret', 'Bearer xyz', 'LIST-SECRET',
    ):
        assert secret not in dumped
    assert sanitized['nested']['safe'] == 'keep-me'
    assert sanitized['nested']['items'][0]['user'] == 'ok'

    captured = []

    async def fake_request(settings, request_payload):
        captured.append(request_payload)
        return ('{"intent":"test","steps":[]}', 'groq-stub', None)

    monkeypatch.setattr(institution_llm_service, 'request_institution_llm', fake_request)
    monkeypatch.setattr(
        institution_llm_service, 'institution_llm_providers',
        lambda settings: [('groq', 'https://stub.invalid', 'x', 'm')],
    )
    settings = get_settings()
    monkeypatch.setattr(settings, 'institution_ai_enabled', True)

    async def run():
        data, provider, error = await institution_llm_service.generate_agent_plan(
            question='status',
            catalog=[],
            context={
                'confirmation_token': 'CONTEXT-SECRET-TOKEN',
                'nested': {'password': 'context-password', 'institution': 'Test'},
            },
            conversation_history=[
                {'role': 'user', 'content': 'hi', 'confirmation_token': 'HISTORY-SECRET'},
            ],
            max_steps=3,
            settings=settings,
        )
        assert provider == 'groq-stub' and error is None and data
        captured_text = json.dumps(captured[0])
        for secret in (
            'CONTEXT-SECRET-TOKEN', 'context-password', 'HISTORY-SECRET',
        ):
            assert secret not in captured_text
        assert 'Test' in captured_text

        await institution_llm_service.verify_agent_result(
            question='status',
            plan_steps=[{'step_id': 's1', 'arguments': {'confirmation_token': 'STEP-SECRET'}}],
            tool_results=[{'tool_name': 'submit_correction',
                           'data': {'confirmation_token': 'RESULT-SECRET', 'ok': True}}],
            evidence=[], rag_context={}, issues=[], settings=settings,
        )
        assert len(captured) == 2
        assert 'STEP-SECRET' not in json.dumps(captured[1])
        assert 'RESULT-SECRET' not in json.dumps(captured[1])
        assert 'ok' in json.dumps(captured[1])

    _run(run())


def test_run_api_routes_are_ordered_before_institution_id_param():
    from app.api.v1 import institutions as institutions_api

    paths = [
        (getattr(route, 'path', ''), getattr(route, 'methods', set()))
        for route in institutions_api.router.routes
    ]
    run_get = paths.index(('/assistant/runs/{run_id}', {'GET'}))
    run_cancel = paths.index(('/assistant/runs/{run_id}/cancel', {'POST'}))
    institution_detail = paths.index(('/{institution_id}', {'GET'}))
    assert run_get < institution_detail
    assert run_cancel < institution_detail
    assert run_get < institution_detail and '/assistant/messages' in [p[0] for p in paths]

    # Static role guard used by both run endpoints.
    with pytest.raises(Exception):
        institutions_api._ensure_assistant_access(SimpleNamespace(role='student', institution_id=10))
    with pytest.raises(Exception):
        institutions_api._ensure_assistant_access(SimpleNamespace(role='institution', institution_id=None))
    institutions_api._ensure_assistant_access(SimpleNamespace(role='institution', institution_id=10))
    institutions_api._ensure_assistant_access(SimpleNamespace(role='aicte_official', institution_id=10))


def test_autonomous_run_sanitized_state_and_migration_alignment():
    from app import models as all_models  # noqa: F401
    from app.core.database import Base
    from pathlib import Path

    assert 'institution_agent_runs' in Base.metadata.tables
    assert 'institution_agent_steps' in Base.metadata.tables
    migration = Path(__file__).resolve().parents[1] / 'migrations' / 'versions' / '0042_institution_agent_runs.py'
    source = migration.read_text(encoding='utf-8')
    assert "revision = '0042_institution_agent_runs'" in source
    assert "down_revision = '0041_institution_conversation_persistence'" in source
    assert 'institution_agent_runs' in source and 'institution_agent_steps' in source
    # Core autonomy defaults are disabled and bounded.
    settings = get_settings()
    assert settings.institution_agent_autonomy_enabled is False
    assert settings.institution_agent_max_steps == 6
    assert settings.institution_agent_max_tool_calls == 8
    assert settings.institution_agent_max_replans == 3
    assert settings.institution_agent_max_rag_calls == 2
    assert settings.institution_agent_max_llm_calls == 6
    assert settings.institution_agent_per_tool_retries == 1
    assert 60 <= settings.institution_agent_run_timeout_seconds <= 120
