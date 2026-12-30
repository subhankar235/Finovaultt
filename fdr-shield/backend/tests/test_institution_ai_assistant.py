"""Tests for the Institutional AI Assistant - LangGraph multi-agent system.

Tests cover:
- Tool registry and catalog
- Tool dispatcher (allowlisting, auth, confirmation, audit)
- Institution LLM service (dedicated config, separate from AICTE)
- LangGraph agent pipeline
- Security: institution isolation, FDR access control
"""

import asyncio
from datetime import date, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.enums import Role
from app.models import FDR, Institution, User
from app.services.institution_tools import (
    TOOL_REGISTRY, get_tool_catalog, get_tool_metadata,
    list_enabled_tools, dispatch, DispatchResult,
)
from app.services.institution_tools.registry import list_tools_by_category
from app.services.institution_llm_service import (
    institution_llm_providers, request_institution_llm,
    generate_institution_reply, institution_llm_error_message,
)
from app.services.institution_agent.graph import (
    build_institution_assistant_graph, run_institution_assistant_graph,
)
from app.services.institution_agent.state import InstitutionAssistantState


# ---------------------------------------------------------------------------
# Tool Registry Tests
# ---------------------------------------------------------------------------

def test_tool_registry_has_all_categories():
    """All required tool categories are present."""
    categories = {meta.category for meta in TOOL_REGISTRY.values()}
    assert {'a', 'b', 'c', 'd', 'e', 'f'}.issubset(categories)


def test_tool_registry_count():
    """Expected number of tools are registered."""
    assert len(TOOL_REGISTRY) >= 60


def test_get_tool_metadata():
    """Tool metadata retrieval works."""
    meta = get_tool_metadata('get_case_state')
    assert meta is not None
    assert meta.name == 'get_case_state'
    assert meta.category == 'a'
    assert meta.read_only is True
    assert meta.confirmation_required is False


def test_get_tool_metadata_unknown():
    """Unknown tool returns None."""
    assert get_tool_metadata('nonexistent_tool') is None


def test_list_enabled_tools():
    """Lists only enabled tools."""
    enabled = list_enabled_tools()
    assert len(enabled) == len(TOOL_REGISTRY)
    assert 'get_case_state' in enabled


def test_list_tools_by_category():
    """Lists tools filtered by category."""
    cat_a = list_tools_by_category('a')
    assert len(cat_a) >= 15  # All category A tools
    assert all(t in TOOL_REGISTRY for t in cat_a)


def test_get_tool_catalog():
    """Tool catalog returns structured data for LLM consumption."""
    catalog = get_tool_catalog()
    assert len(catalog) > 0
    entry = catalog[0]
    assert 'name' in entry
    assert 'description' in entry
    assert 'input_schema' in entry
    assert 'category' in entry
    assert 'read_only' in entry


def test_category_b_tools_require_confirmation():
    """State-changing tools require confirmation."""
    for name in ['submit_correction', 'request_renewal', 'create_release_request',
                 'resubmit_case', 'cancel_release_request', 'retry_failed_action']:
        meta = get_tool_metadata(name)
        assert meta is not None
        assert meta.read_only is False
        assert meta.confirmation_required is True


def test_category_a_tools_read_only():
    """Category A tools are all read-only."""
    for name in list_tools_by_category('a'):
        meta = get_tool_metadata(name)
        assert meta.read_only is True


# ---------------------------------------------------------------------------
# Tool Dispatcher Tests
# ---------------------------------------------------------------------------

class MockUser:
    def __init__(self, id=1, institution_id=10, role='institution',
                 is_active=True, email='test@example.test'):
        self.id = id
        self.institution_id = institution_id
        self.role = role
        self.is_active = is_active
        self.email = email


def _run(coro):
    return asyncio.run(coro)


async def _make_session():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
                                 connect_args={'check_same_thread': False})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return factory, engine


def test_dispatch_unknown_tool_rejected():
    """Unknown tools are rejected by the dispatcher."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            result = await dispatch(
                session=session, tool_name='nonexistent_tool',
                arguments={}, actor_user=MockUser(), ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'rejected'


def test_dispatch_disabled_tool():
    """Disabled tools are rejected."""
    meta = get_tool_metadata('get_user_preferences')  # Not FDR-scoped
    meta.enabled = False
    try:
        async def run():
            factory, engine = await _make_session()
            async with factory() as session:
                result = await dispatch(
                    session=session, tool_name='get_user_preferences',
                    arguments={}, actor_user=MockUser(), ip='',
                )
            await engine.dispose()
            return result
        result = _run(run())
        assert result.success is False
        assert result.status == 'disabled'
    finally:
        meta.enabled = True


def test_dispatch_unauthenticated_user():
    """Unauthenticated users are rejected."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            result = await dispatch(
                session=session, tool_name='get_case_state',
                arguments={'fdr_ref': 'FDR-001'}, actor_user=None, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'unauthenticated'


def test_dispatch_confirmation_required():
    """State-changing tools without confirmation return confirmation_required."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            # Create an FDR for this institution
            inst = Institution(aicte_id='CONF-A', name='Conf Inst A', state='Delhi',
                head_name='A', contact_email='a@test.test', contact_phone='9000000001', status='active')
            session.add(inst); await session.flush()
            fdr = FDR(institution_id=inst.id, fdr_number='FDR-CONF-001', bank_name='SBI',
                branch='', amount=100, issue_date=date.today(),
                maturity_date=date.today()+timedelta(days=30), status='submitted',
                trust_badge='self_declared', declared_data={})
            session.add(fdr); await session.commit()

            # Use a user tied to this institution
            user = MockUser(id=1, institution_id=inst.id)
            result = await dispatch(
                session=session, tool_name='submit_correction',
                arguments={'fdr_ref': 'FDR-CONF-001', 'reason': 'test'},
                actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'confirmation_required'


def test_dispatch_result_structure():
    """DispatchResult has the expected structure."""
    result = DispatchResult(
        success=True, tool_name='test_tool', status='completed',
        data={'key': 'value'}, error=None,
        source_references=[{'type': 'fdr', 'reference': 'FDR-001'}],
        execution_id='exec-123', trace_id='trace-456',
    )
    d = result.to_dict()
    assert d['success'] is True
    assert d['tool_name'] == 'test_tool'
    assert d['status'] == 'completed'
    assert d['data'] == {'key': 'value'}
    assert d['error'] is None
    assert len(d['source_references']) == 1
    assert d['execution_id'] == 'exec-123'
    assert d['trace_id'] == 'trace-456'


# ---------------------------------------------------------------------------
# Institution LLM Service Tests
# ---------------------------------------------------------------------------

def test_institution_llm_providers_empty_without_config():
    """No providers when institutional LLM is not configured (independent of .env)."""
    from types import SimpleNamespace
    settings = SimpleNamespace(
        institution_groq_base_url='', institution_groq_api_key='', institution_groq_model='',
        institution_gemini_api_key='', institution_gemini_model='',
    )
    providers = institution_llm_providers(settings)
    assert providers == []


def test_institution_llm_error_message():
    """Error message doesn't leak provider details."""
    msg = institution_llm_error_message(None)
    assert 'unavailable' in msg.lower()
    assert 'groq' not in msg.lower()
    assert 'api' not in msg.lower()


def test_generate_institution_reply_disabled(monkeypatch):
    """When institution AI is disabled, returns deterministic fallback."""
    from types import SimpleNamespace
    import app.services.institution_llm_service as llm_service
    monkeypatch.setattr(llm_service, 'get_settings', lambda: SimpleNamespace(institution_ai_enabled=False))
    async def run():
        reply, source = await generate_institution_reply(
            question='What is my FDR status?',
            tool_results=[],
        )
        return reply, source
    reply, source = _run(run())
    assert source == 'deterministic-institution-fallback'


def test_generate_institution_reply_with_results(monkeypatch):
    """Grounded reply uses actual tool results."""
    from types import SimpleNamespace
    import app.services.institution_llm_service as llm_service
    monkeypatch.setattr(
        llm_service,
        'get_settings',
        lambda: SimpleNamespace(institution_ai_enabled=False),
    )
    tool_results = [
        {
            'tool_name': 'get_case_state',
            'success': True,
            'data': {
                'fdr_number': 'FDR-001',
                'bank_name': 'SBI',
                'amount': 500000,
                'maturity_date': '2027-12-31',
                'lifecycle_state': 'accepted',
                'trust_badge': 'self_declared',
            },
        }
    ]
    async def run():
        reply, source = await generate_institution_reply(
            question='What is the status of FDR-001?',
            tool_results=tool_results,
        )
        return reply, source
    reply, source = _run(run())
    assert source == 'deterministic-institution-fallback'
    assert 'FDR-001' in reply
    assert 'SBI' in reply


def test_generate_institution_reply_no_fabrication():
    """Fallback doesn't fabricate data not in tool results."""
    tool_results = [
        {
            'tool_name': 'get_case_state',
            'success': False,
            'data': {'found': False},
            'error': 'FDR not found',
        }
    ]
    async def run():
        reply, source = await generate_institution_reply(
            question='What is the status of FDR-999?',
            tool_results=tool_results,
        )
        return reply, source
    reply, source = _run(run())
    assert 'FDR-999' in reply or 'not found' in reply.lower()


def test_request_scope_classification_and_live_catalog_fallbacks():
    """Conversational fallbacks classify scope honestly and use live capabilities."""
    from types import SimpleNamespace
    from app.services.institution_conversation_guidance import (
        CATEGORY_AMBIGUOUS,
        CATEGORY_CAPABILITY,
        CATEGORY_GREETING,
        CATEGORY_IN_DOMAIN,
        CATEGORY_OUT_OF_SCOPE,
        CATEGORY_RELATED_UNSUPPORTED_OPERATION,
        CATEGORY_UNAUTHORIZED,
        CATEGORY_UNSUPPORTED_EXTERNAL_ACTION,
        build_guidance_reply,
        classify_request_scope,
    )

    actor = SimpleNamespace(id=1, role='institution', institution_id=10, is_active=True)
    catalog = {
        'categories': [{
            'category': 'a',
            'label': 'FDR and Case Information',
            'user_facing': True,
            'tools': [{
                'name': 'custom_audit_digest',
                'title': 'Audit Digest',
                'description': 'Generate a custom audit digest for the caller institution.',
            }],
        }],
        'tool_count': 1,
    }

    expected = {
        'Hey, how are you?': (CATEGORY_GREETING, ''),
        'How do I write a Python function?': (CATEGORY_OUT_OF_SCOPE, ''),
        'Book a flight to Delhi for tomorrow': (CATEGORY_UNSUPPORTED_EXTERNAL_ACTION, ''),
        'Modify an official bank record': (CATEGORY_RELATED_UNSUPPORTED_OPERATION, ''),
        'Show me FDRs from another institution': (CATEGORY_UNAUTHORIZED, 'cross_institution'),
        'Approve FDR-2026-001': (CATEGORY_UNAUTHORIZED, 'role_restricted'),
        'Run execute institution tool': (CATEGORY_UNAUTHORIZED, 'restricted_tool'),
        'Check my document.': (CATEGORY_AMBIGUOUS, ''),
        'What is the status of FDR-2026-001?': (CATEGORY_IN_DOMAIN, ''),
        'What can you do for me?': (CATEGORY_CAPABILITY, ''),
    }
    for message, (category, reason) in expected.items():
        scope = classify_request_scope(message, actor_user=actor)
        assert scope['category'] == category, (message, scope)
        if reason:
            assert scope['reason'] == reason, (message, scope)

    greeting = build_guidance_reply(CATEGORY_GREETING, 'Hey, how are you?', catalog)
    assert 'doing well' in greeting.lower()
    assert 'custom audit digest' in greeting.lower()

    out_of_scope = build_guidance_reply(
        CATEGORY_OUT_OF_SCOPE, 'How do I write a Python function?', catalog,
    )
    assert 'cannot help' in out_of_scope.lower()
    assert 'outside the aicte fdr portal' in out_of_scope.lower()
    assert 'custom audit digest' in out_of_scope.lower()
    assert 'could not retrieve' not in out_of_scope.lower()

    external = build_guidance_reply(
        CATEGORY_UNSUPPORTED_EXTERNAL_ACTION,
        'Book a flight to Delhi for tomorrow',
        catalog,
    )
    assert 'cannot help' in external.lower()
    assert 'external' in external.lower()
    assert 'successfully booked' not in external.lower()

    related = build_guidance_reply(
        CATEGORY_RELATED_UNSUPPORTED_OPERATION, 'Modify an official bank record', catalog,
    )
    assert 'does not support' in related.lower()
    assert 'official bank records' in related.lower()
    assert 'supported request' in related.lower()

    cross = build_guidance_reply(
        CATEGORY_UNAUTHORIZED,
        'Show me FDRs from another institution',
        catalog,
        reason='cross_institution',
    )
    assert 'another institution' in cross.lower()
    assert 'not performed' in cross.lower()

    role_denied = build_guidance_reply(
        CATEGORY_UNAUTHORIZED,
        'Approve FDR-2026-001',
        catalog,
        reason='role_restricted',
    )
    assert 'not permitted' in role_denied.lower()
    assert 'not performed' in role_denied.lower()

    restricted_tool = build_guidance_reply(
        CATEGORY_UNAUTHORIZED,
        'Run execute institution tool',
        catalog,
        reason='restricted_tool',
    )
    assert 'elevated portal permission' in restricted_tool.lower()
    assert 'not performed' in restricted_tool.lower()

    ambiguous = build_guidance_reply(CATEGORY_AMBIGUOUS, 'Check my document.', catalog)
    assert 'more detail' in ambiguous.lower()
    assert 'fdr reference' in ambiguous.lower()
    assert 'could not retrieve' not in ambiguous.lower()


def test_generate_institution_reply_failures_and_missing_info_are_honest(monkeypatch):
    """Fallback never fabricates success or leaks internal backend details."""
    from app.services import institution_llm_service

    monkeypatch.setattr(institution_llm_service, 'institution_llm_providers', lambda settings: [])

    async def run():
        failed_reply, failed_source = await generate_institution_reply(
            question='Submit a correction for FDR-2026-001 because the amount is wrong',
            tool_results=[{
                'tool_name': 'submit_correction',
                'success': False,
                'status': 'execution_failed',
                'data': {},
                'error': 'internal socket 10.0.0.5:5432 refused',
            }],
            request_scope={'category': 'in_domain', 'reason': ''},
        )
        denied_reply, _ = await generate_institution_reply(
            question='Approve FDR-2026-001',
            tool_results=[{
                'tool_name': 'approve_fdr',
                'success': False,
                'status': 'unauthorized',
                'data': {},
                'error': 'User lacks required permission: institution:execute',
            }],
            request_scope={'category': 'in_domain', 'reason': ''},
        )
        missing_reply, _ = await generate_institution_reply(
            question="What's the status of my FDR?",
            tool_results=[],
            request_scope={'category': 'in_domain', 'reason': ''},
            missing_information=['get_case_state:fdr_ref'],
        )
        return failed_reply, failed_source, denied_reply, missing_reply

    failed_reply, failed_source, denied_reply, missing_reply = _run(run())
    assert failed_source == 'deterministic-institution-fallback'
    assert "couldn't complete" in failed_reply.lower()
    assert 'no changes were made' in failed_reply.lower()
    assert 'successfully' not in failed_reply.lower()
    assert '10.0.0.5' not in failed_reply
    assert 'execution_failed' not in failed_reply.lower()
    assert 'submit_correction' not in failed_reply.lower()
    assert 'here is what i found' not in failed_reply.lower()

    assert 'permission' in denied_reply.lower()
    assert 'not performed' in denied_reply.lower()
    assert 'institution:execute' not in denied_reply
    assert 'tool' not in denied_reply.lower()

    assert 'Please provide the missing information' in missing_reply
    assert 'FDR Ref' in missing_reply
    assert 'FDR-2026' not in missing_reply


def test_generate_institution_reply_scrubs_internal_leaks(monkeypatch):
    """LLM replies never expose tool/agent/JSON/provider/status internals."""
    from app.services import institution_llm_service

    async def leaky_llm(settings, payload):
        return (
            'FDR-2026-001 is currently accepted. (get_case_state returned '
            '{"tool_name":"get_case_state","status":"completed"})\n'
            'tool_name: get_case_state\n'
            'Trace ID: abc-123\n'
            'I used the get_case_state tool to check it for you.',
            'stub-provider',
            None,
        )

    monkeypatch.setattr(institution_llm_service, 'institution_llm_providers', lambda settings: [('stub', 'http://x', 'k', 'm')])
    monkeypatch.setattr(institution_llm_service, 'request_institution_llm', leaky_llm)

    async def run():
        return await generate_institution_reply(
            question='What is the status of FDR-2026-001?',
            tool_results=[{
                'tool_name': 'get_case_state',
                'success': True,
                'status': 'completed',
                'data': {'fdr_number': 'FDR-2026-001', 'lifecycle_state': 'accepted'},
            }],
        )

    reply, source = _run(run())
    assert source == 'llm-institution-stub-provider'
    assert 'FDR-2026-001 is currently accepted' in reply
    for forbidden in (
        'get_case_state', 'tool_name', '"status"', 'completed',
        'Trace ID', 'abc-123', 'stub-provider', 'llm-institution',
    ):
        assert forbidden not in reply, (forbidden, reply)
    assert 'tool' not in reply.lower()


def test_fallback_reply_shows_only_human_result_fields():
    from app.services.institution_conversation_guidance import sanitize_user_facing_reply
    from app.services.institution_llm_service import _grounded_fallback

    result = {
        'tool_name': 'get_case_state',
        'success': True,
        'status': 'completed',
        'data': {
            'fdr_number': 'FDR-2026-001',
            'bank_name': 'State Bank',
            'amount': 500000,
            'lifecycle_state': 'accepted',
            'is_synthetic': False,
        },
    }
    reply = sanitize_user_facing_reply(
        _grounded_fallback('What is the status of FDR-2026-001?', [result], None)
    )
    assert 'FDR-2026-001' in reply
    assert 'State Bank' in reply
    assert 'FDR number' in reply
    assert 'accepted' in reply
    for forbidden in (
        'get_case_state', 'tool_name', 'tool_results', 'lifecycle_state',
        'is_synthetic', 'success', 'status":',
    ):
        assert forbidden not in reply.lower(), (forbidden, reply)


# ---------------------------------------------------------------------------
# LangGraph Tests
# ---------------------------------------------------------------------------

def test_build_graph():
    """Graph builds successfully."""
    graph = build_institution_assistant_graph()
    assert graph is not None


def test_initial_state_structure():
    """Initial state has all required fields."""
    state: InstitutionAssistantState = {
        'user_id': '1',
        'institution_id': '10',
        'conversation_id': 'conv-1',
        'trace_id': 'trace-1',
        'user_message': 'Hello',
        'fdr_ref': None,
        'conversation_history': [],
        'intent': {},
        'resolved_references': {},
        'missing_information': [],
        'execution_plan': {},
        'discovered_tools': [],
        'selected_tools': [],
        'retrieved_documents': [],
        'retrieved_records': [],
        'evidence': [],
        'pending_confirmation': None,
        'human_approval': None,
        'tool_execution_results': [],
        'execution_status': 'pending',
        'final_answer': '',
        'citations': [],
        'errors': [],
        'agent_trace': [],
        'current_agent': 'safety_validation',
        'step_count': 0,
        'max_steps': 10,
        'done': False,
    }
    assert state['user_id'] == '1'
    assert state['institution_id'] == '10'
    assert state['done'] is False


# ---------------------------------------------------------------------------
# Security / Isolation Tests
# ---------------------------------------------------------------------------

def test_institution_scoping_prevents_cross_institution():
    """Institution A cannot access Institution B's FDRs."""
    async def run():
        engine = create_async_engine('sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
                                     connect_args={'check_same_thread': False})
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            inst_a = Institution(aicte_id='SEC-A', name='Inst A', state='Delhi',
                head_name='A', contact_email='a@test.test', contact_phone='9000000001', status='active')
            inst_b = Institution(aicte_id='SEC-B', name='Inst B', state='Delhi',
                head_name='B', contact_email='b@test.test', contact_phone='9000000002', status='active')
            session.add_all([inst_a, inst_b]); await session.flush()

            fdr_a = FDR(institution_id=inst_a.id, fdr_number='FDR-SEC-A-001', bank_name='SBI',
                branch='', amount=100, issue_date=date.today(),
                maturity_date=date.today()+timedelta(days=30), status='submitted',
                trust_badge='self_declared', declared_data={})
            fdr_b = FDR(institution_id=inst_b.id, fdr_number='FDR-SEC-B-001', bank_name='HDFC',
                branch='', amount=200, issue_date=date.today(),
                maturity_date=date.today()+timedelta(days=30), status='submitted',
                trust_badge='self_declared', declared_data={})
            session.add_all([fdr_a, fdr_b]); await session.commit()

            from app.services.institution_tools.action_tools import _scoped_fdr_lookup
            found_a = await _scoped_fdr_lookup(session, inst_a.id, 'FDR-SEC-A-001')
            assert found_a is not None
            assert found_a.id == fdr_a.id

            found_b = await _scoped_fdr_lookup(session, inst_a.id, 'FDR-SEC-B-001')
            assert found_b is None
        await engine.dispose()
    _run(run())


# ---------------------------------------------------------------------------
# Dedicated Config Separation Tests
# ---------------------------------------------------------------------------

def test_institution_config_separate_from_command_center():
    """Institutional LLM config uses INSTITUTION_* not command_llm_* settings."""
    from app.core.config import get_settings
    settings = get_settings()
    assert hasattr(settings, 'institution_ai_enabled')
    assert hasattr(settings, 'institution_groq_api_key')
    assert hasattr(settings, 'institution_groq_model')
    assert hasattr(settings, 'institution_groq_base_url')
    assert hasattr(settings, 'command_llm_groq_api_key')
