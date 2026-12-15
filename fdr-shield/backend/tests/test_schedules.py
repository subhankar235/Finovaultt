from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import time
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.exceptions import InvalidStateTransition, NotFound
from app.models.user import User
from app.services.schedule_service import (
    calculate_next, create_schedule, list_schedules, set_schedule_status, validate_trigger,
)


def test_schedule_trigger_validation_supports_timezone_and_rrule():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    one_time = validate_trigger(
        {'kind': 'temporal', 'mode': 'once', 'run_at': '2026-01-02T10:00:00'},
        'Asia/Kolkata',
        now,
    )
    assert one_time == datetime(2026, 1, 2, 4, 30, tzinfo=timezone.utc)

    next_run = validate_trigger(
        {'kind': 'temporal', 'mode': 'rrule', 'rrule': 'FREQ=HOURLY;INTERVAL=17'},
        'UTC',
        now,
    )
    assert next_run == now + timedelta(hours=17)


def test_schedule_trigger_fails_closed_for_unsupported_and_invalid_inputs():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(InvalidStateTransition, match='Only temporal triggers'):
        validate_trigger({'kind': 'event', 'event_type': 'FDR_UPDATED'}, 'UTC', now)
    with pytest.raises(InvalidStateTransition):
        validate_trigger({'kind': 'temporal', 'mode': 'rrule', 'rrule': 'FREQ=HOURLY;BYSECOND=2'}, 'UTC', now)


def test_rrule_count_exhaustion_does_not_create_fake_occurrences():
    from app.models.workflow import ScheduledTask

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    schedule = ScheduledTask(
        user_id=1, name='bounded', command_text='read', timezone='UTC',
        trigger_definition={
            'kind': 'temporal', 'mode': 'rrule', 'rrule': 'FREQ=DAILY;COUNT=1',
            'dtstart': start.isoformat(),
        },
        created_at=start,
    )
    assert calculate_next(schedule, start + timedelta(days=2)) is None


def test_resend_webhook_requires_valid_fresh_signature():
    from app.api.v1.schedules import _valid_resend_signature

    secret = base64.b64encode(b'webhook-test-secret').decode()
    body = b'{"type":"email.delivered","data":{"email_id":"email_123"}}'
    timestamp = str(int(time.time()))
    message_id = 'msg_test_1'
    signed = f'{message_id}.{timestamp}.'.encode() + body
    signature = base64.b64encode(
        hmac.new(base64.b64decode(secret), signed, hashlib.sha256).digest(),
    ).decode()
    headers = SimpleNamespace(get=lambda key, default='': {
        'svix-id': message_id, 'svix-timestamp': timestamp,
        'svix-signature': f'v1,{signature}',
    }.get(key, default))
    assert _valid_resend_signature(f'whsec_{secret}', body, headers)
    assert not _valid_resend_signature(f'whsec_{secret}', body + b'!', headers)


@pytest.mark.asyncio
async def test_schedule_lifecycle_is_owned_and_audited():
    engine = create_async_engine(
        'sqlite+aiosqlite:///:memory:', poolclass=StaticPool,
        connect_args={'check_same_thread': False},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        async with factory() as session:
            owner = User(email='schedule-owner@example.test', role='admin', status='active')
            other = User(email='schedule-other@example.test', role='admin', status='active')
            session.add_all([owner, other])
            await session.flush()
            future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
            schedule = await create_schedule(session, owner, {
                'name': 'Nightly FDR report',
                'command_text': 'Show FDRs approaching maturity',
                'timezone': 'Asia/Kolkata',
                'trigger_definition': {'kind': 'temporal', 'mode': 'once', 'run_at': future},
                'notify_on_completion': True,
            }, '127.0.0.1')
            assert schedule.status == 'active'
            assert schedule.next_run_at is not None
            assert [item.id for item in await list_schedules(session, owner.id)] == [schedule.id]
            with pytest.raises(NotFound):
                await set_schedule_status(session, other, schedule.id, 'paused', '127.0.0.1')
            schedule = await set_schedule_status(session, owner, schedule.id, 'paused', '127.0.0.1')
            assert schedule.status == 'paused'
            schedule = await set_schedule_status(session, owner, schedule.id, 'active', '127.0.0.1')
            assert schedule.status == 'active'
            schedule = await set_schedule_status(session, owner, schedule.id, 'cancelled', '127.0.0.1')
            assert schedule.status == 'cancelled'
    finally:
        await engine.dispose()
