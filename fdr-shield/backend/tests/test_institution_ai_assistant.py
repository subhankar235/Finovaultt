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
    """No providers when institutional LLM is not configured."""
    from app.core.config import get_settings
    settings = get_settings()
    providers = institution_llm_providers(settings)
    assert providers == []


def test_institution_llm_error_message():
    """Error message doesn't leak provider details."""
    msg = institution_llm_error_message(None)
    assert 'unavailable' in msg.lower()
    assert 'groq' not in msg.lower()
    assert 'api' not in msg.lower()


def test_generate_institution_reply_disabled():
    """When institution AI is disabled, returns deterministic fallback."""
    async def run():
        reply, source = await generate_institution_reply(
            question='What is my FDR status?',
            tool_results=[],
        )
        return reply, source
    reply, source = _run(run())
    assert source == 'deterministic-institution-fallback'


def test_generate_institution_reply_with_results():
    """Grounded reply uses actual tool results."""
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
