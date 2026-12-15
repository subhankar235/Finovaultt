"""Explicitly managed, user-scoped Command Center preferences and feedback."""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFound
from app.models.agent_memory import AgentFeedback, AgentPreference
from app.models.workflow import CommandExecution
from app.services import audit_service


async def get_preference(session: AsyncSession, user_id: int) -> AgentPreference | None:
    return await session.scalar(select(AgentPreference).where(AgentPreference.user_id == user_id))


async def save_preference(
    session: AsyncSession, user_id: int, preference_text: str, ip: str = '',
) -> AgentPreference:
    text = preference_text.strip()
    if not text:
        raise ValueError('Preference cannot be empty.')
    row = await get_preference(session, user_id)
    before = row.preference_text if row else None
    if row is None:
        row = AgentPreference(user_id=user_id, preference_text=text)
        session.add(row)
        await session.flush()
    else:
        row.preference_text = text
        row.updated_at = datetime.now(timezone.utc)
    await audit_service.record(
        session, user_id, 'agent_preference', row.id,
        'AGENT_PREFERENCE_SAVED', ip,
        {'preference_text': [before, text[:1000]]},
    )
    await session.commit()
    await session.refresh(row)
    return row


async def delete_preference(session: AsyncSession, user_id: int, ip: str = '') -> None:
    row = await get_preference(session, user_id)
    if row is None:
        return
    preference_id = row.id
    await audit_service.record(
        session, user_id, 'agent_preference', preference_id,
        'AGENT_PREFERENCE_DELETED', ip, {'deleted': True},
    )
    await session.delete(row)
    await session.commit()


async def add_feedback(
    session: AsyncSession, user_id: int, command_id: int,
    rating: str, comment: str | None, ip: str = '',
) -> AgentFeedback:
    command = await session.scalar(select(CommandExecution).where(
        CommandExecution.id == command_id, CommandExecution.user_id == user_id,
    ))
    if command is None:
        raise NotFound('Command not found.')
    row = AgentFeedback(
        user_id=user_id, command_id=command_id, rating=rating,
        comment=(comment.strip()[:500] or None) if comment else None,
    )
    session.add(row)
    await session.flush()
    await audit_service.record(
        session, user_id, 'agent_feedback', row.id,
        'AGENT_FEEDBACK_SUBMITTED', ip,
        {'command_id': command_id, 'rating': rating, 'comment': bool(row.comment)},
    )
    await session.commit()
    await session.refresh(row)
    return row


async def list_feedback(session: AsyncSession, user_id: int) -> list[AgentFeedback]:
    result = await session.scalars(
        select(AgentFeedback).where(AgentFeedback.user_id == user_id)
        .order_by(AgentFeedback.created_at.desc()).limit(100)
    )
    return list(result.all())


async def delete_feedback(
    session: AsyncSession, user_id: int, feedback_id: int, ip: str = '',
) -> None:
    row = await session.scalar(select(AgentFeedback).where(
        AgentFeedback.id == feedback_id, AgentFeedback.user_id == user_id,
    ))
    if row is None:
        raise NotFound('Feedback not found.')
    await audit_service.record(
        session, user_id, 'agent_feedback', row.id,
        'AGENT_FEEDBACK_DELETED', ip, {'deleted': True},
    )
    await session.delete(row)
    await session.commit()


async def planner_preference(session: AsyncSession, user_id: int) -> str | None:
    """Return only the user's short preference; never case data or feedback."""
    row = await get_preference(session, user_id)
    if not row:
        return None
    return row.preference_text[:1000]
