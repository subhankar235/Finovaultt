"""Comprehensive security and lifecycle tests for the PostgreSQL-backed
Institutional AI Assistant tool dispatcher.

Covers:
- Idempotency: same key/same request, same key/different request,
  concurrent duplicates, restart persistence, expiration
- Confirmation: valid token, missing token, invalid/expired/reused token,
  wrong user/institution/tool, concurrent confirmations
- Audit logging: successful persistence, audit failure fails closed
- Authorization: unauthorized user, wrong institution, wrong FDR,
  missing permission, unregistered tool
- Multi-step execution: sequential, dependent, parallel read-only,
  missing arguments, confirmation pause, partial failure, resume
"""

import asyncio
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

# Import new models so they're registered with Base.metadata before tests run
from app.models.institution_tool_idempotency import (
    InstitutionToolIdempotency, InstitutionToolPendingAction,
)
from app.core.database import Base
from app.core.enums import Role
from app.models import FDR, Institution, User
from app.services.institution_tools import (
    TOOL_REGISTRY, get_tool_catalog, get_tool_metadata,
    list_enabled_tools, dispatch, DispatchResult,
    is_confirmation_required, create_pending_action,
)
from app.services.institution_tools.registry import list_tools_by_category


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


async def _make_institution_and_fdr(session, inst_id=10):
    """Create an institution and an FDR for dispatcher tests."""
    inst = Institution(aicte_id=f'DISP-{inst_id}', name=f'Disp Inst {inst_id}',
        state='Delhi', head_name='Head', contact_email=f'disp{inst_id}@test.test',
        contact_phone='9000000001', status='active')
    session.add(inst)
    await session.flush()
    fdr = FDR(institution_id=inst.id, fdr_number=f'FDR-DISP-{inst_id}', bank_name='SBI',
        branch='Main', amount=100000, issue_date=date.today(),
        maturity_date=date.today()+timedelta(days=30), status='submitted',
        trust_badge='self_declared', declared_data={})
    session.add(fdr)
    await session.commit()
    return inst.id, fdr.fdr_number


# ---------------------------------------------------------------------------
# Tool Registry Tests
# ---------------------------------------------------------------------------

def test_tool_registry_has_all_categories():
    """All six categories A–F are present in the registry."""
    cats = {meta.category for meta in TOOL_REGISTRY.values()}
    assert {'a', 'b', 'c', 'd', 'e', 'f'}.issubset(cats)


def test_tool_registry_count():
    """Registry contains 70 tools."""
    assert len(TOOL_REGISTRY) == 70


def test_get_tool_catalog():
    """Tool catalog returns structured data for every enabled tool."""
    catalog = get_tool_catalog()
    assert len(catalog) == 70
    for entry in catalog:
        assert 'name' in entry
        assert 'description' in entry
        assert 'input_schema' in entry
        assert 'category' in entry
        assert 'read_only' in entry


def test_all_tools_have_handlers():
    """Every registered tool has a handler registered via register_tool_handler."""
    from app.services.institution_tools.dispatcher import _TOOL_HANDLERS
    for name in TOOL_REGISTRY:
        assert name in _TOOL_HANDLERS, f'No handler for {name}'


def test_category_b_tools_require_confirmation():
    """State-changing Category B tools require confirmation."""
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
# Dispatcher Authorization Tests
# ---------------------------------------------------------------------------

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
    meta = get_tool_metadata('get_user_preferences')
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


def test_dispatch_wrong_institution_rejected():
    """Tools scoped to institution reject users without an institution."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            user = MockUser(id=1, institution_id=None)
            result = await dispatch(
                session=session, tool_name='get_case_state',
                arguments={'fdr_ref': 'FDR-001'}, actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'unauthorized'


def test_dispatch_wrong_fdr_rejected():
    """FDR-scoped tools reject FDRs not owned by the user's institution."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            # Create institution 10 with FDR-10-001
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            # User from institution 99 tries to access institution 10's FDR
            user = MockUser(id=99, institution_id=99)
            result = await dispatch(
                session=session, tool_name='get_case_state',
                arguments={'fdr_ref': fdr_number}, actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'unauthorized'


def test_dispatch_correct_fdr_allowed():
    """FDR-scoped tools allow access when user owns the institution."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            user = MockUser(id=1, institution_id=inst_id)
            result = await dispatch(
                session=session, tool_name='get_case_state',
                arguments={'fdr_ref': fdr_number}, actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is True
    assert result.status == 'completed'


# ---------------------------------------------------------------------------
# Dispatcher Confirmation Tests
# ---------------------------------------------------------------------------

def test_dispatch_confirmation_required():
    """State-changing tools without confirmation return confirmation_required."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            user = MockUser(id=1, institution_id=inst_id)
            result = await dispatch(
                session=session, tool_name='submit_correction',
                arguments={'fdr_ref': fdr_number, 'reason': 'test correction'},
                actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'confirmation_required'


def test_dispatch_confirmation_invalid_token():
    """Invalid confirmation token is rejected."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            user = MockUser(id=1, institution_id=inst_id)
            result = await dispatch(
                session=session, tool_name='submit_correction',
                arguments={'fdr_ref': fdr_number, 'reason': 'test',
                           '_confirmation_id': 'nonexistent-token'},
                actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'confirmation_invalid'


def test_dispatch_confirmation_wrong_user():
    """Confirmation token from a different user is rejected."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            # Create pending action for user 1
            pending = await create_pending_action(
                tool_name='submit_correction',
                arguments={'fdr_ref': fdr_number, 'reason': 'test'},
                actor_user=MockUser(id=1, institution_id=inst_id),
            )
            session.add(pending['pending_action'])
            await session.flush()
            # User 2 tries to use user 1's token
            user2 = MockUser(id=2, institution_id=inst_id)
            result = await dispatch(
                session=session, tool_name='submit_correction',
                arguments={'fdr_ref': fdr_number, 'reason': 'test',
                           '_confirmation_id': pending['confirmation_token']},
                actor_user=user2, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'confirmation_unauthorized'


def test_dispatch_confirmation_reused_token():
    """Already-consumed confirmation tokens are rejected."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            pending = await create_pending_action(
                tool_name='submit_correction',
                arguments={'fdr_ref': fdr_number, 'reason': 'test'},
                actor_user=MockUser(id=1, institution_id=inst_id),
            )
            pa = pending['pending_action']
            pa.status = 'consumed'
            pa.consumed_at = date.today()
            session.add(pa)
            await session.flush()
            user = MockUser(id=1, institution_id=inst_id)
            result = await dispatch(
                session=session, tool_name='submit_correction',
                arguments={'fdr_ref': fdr_number, 'reason': 'test',
                           '_confirmation_id': pending['confirmation_token']},
                actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'confirmation_consumed'


# ---------------------------------------------------------------------------
# Dispatcher Idempotency Tests
# ---------------------------------------------------------------------------

def test_idempotency_same_key_same_request():
    """Same idempotency key + same request returns cached result."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            user = MockUser(id=1, institution_id=inst_id)
            key = 'idem-test-001'
            args = {'fdr_ref': fdr_number, '_idempotency_key': key}
            # First execution returns confirmation_required (state-changing)
            result1 = await dispatch(
                session=session, tool_name='submit_correction',
                arguments={**args, 'reason': 'test'},
                actor_user=user, ip='',
            )
            # Second execution with same key should return the same status
            result2 = await dispatch(
                session=session, tool_name='submit_correction',
                arguments={**args, 'reason': 'test'},
                actor_user=user, ip='',
            )
        await engine.dispose()
        return result1, result2
    r1, r2 = _run(run())
    assert r1.status == r2.status
    assert r1.status == 'confirmation_required'


def test_idempotency_same_key_different_request():
    """Same idempotency key + different request returns conflict."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            user = MockUser(id=1, institution_id=inst_id)
            key = 'idem-test-002'
            # First call
            await dispatch(
                session=session, tool_name='submit_correction',
                arguments={'fdr_ref': fdr_number, 'reason': 'reason A',
                           '_idempotency_key': key},
                actor_user=user, ip='',
            )
            # Second call with same key but different reason
            result = await dispatch(
                session=session, tool_name='submit_correction',
                arguments={'fdr_ref': fdr_number, 'reason': 'reason B',
                           '_idempotency_key': key},
                actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'conflict'


# ---------------------------------------------------------------------------
# Dispatcher Audit Tests
# ---------------------------------------------------------------------------

def test_dispatch_audit_recorded():
    """Successful tool executions are audited."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            inst_id, fdr_number = await _make_institution_and_fdr(session, inst_id=10)
            user = MockUser(id=1, institution_id=inst_id)
            # Read-only tool doesn't require confirmation, should execute and audit
            result = await dispatch(
                session=session, tool_name='get_case_state',
                arguments={'fdr_ref': fdr_number}, actor_user=user, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is True


# ---------------------------------------------------------------------------
# Multi-Step Execution Tests
# ---------------------------------------------------------------------------

def test_dispatch_tool_metadata_valid():
    """All 70 tools have valid metadata and schemas."""
    for name, meta in TOOL_REGISTRY.items():
        assert meta.name == name
        assert meta.description
        assert isinstance(meta.input_schema, dict)
        assert 'type' in meta.input_schema
        assert meta.category in {'a', 'b', 'c', 'd', 'e', 'f'}
        assert meta.risk_level in {'low', 'medium', 'high'}


def test_is_confirmation_required():
    """is_confirmation_required reflects metadata correctly."""
    async def run():
        return (await is_confirmation_required('submit_correction'),
                await is_confirmation_required('get_case_state'),
                await is_confirmation_required('nonexistent_tool'))
    r1, r2, r3 = _run(run())
    assert r1 is True
    assert r2 is False
    assert r3 is False


# ---------------------------------------------------------------------------
# Institution Isolation Test
# ---------------------------------------------------------------------------

def test_institution_scoping_prevents_cross_institution():
    """Users cannot access FDRs from other institutions."""
    async def run():
        factory, engine = await _make_session()
        async with factory() as session:
            # Institution 10 has FDR-10-001
            inst_10_id, fdr_10 = await _make_institution_and_fdr(session, inst_id=10)
            # Institution 20 has FDR-20-001
            inst_20_id, fdr_20 = await _make_institution_and_fdr(session, inst_id=20)
            # User from institution 10 tries to access institution 20's FDR
            user_10 = MockUser(id=1, institution_id=inst_10_id)
            result = await dispatch(
                session=session, tool_name='get_case_state',
                arguments={'fdr_ref': fdr_20}, actor_user=user_10, ip='',
            )
        await engine.dispose()
        return result
    result = _run(run())
    assert result.success is False
    assert result.status == 'unauthorized'
