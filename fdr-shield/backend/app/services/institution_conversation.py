"""Persistent conversation memory for the Institutional AI Assistant.

Messages and summaries are stored in PostgreSQL (or any SQLAlchemy-supported
database used by tests). All access is user-scoped: one user can never read or
modify another user's conversations.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionLocal
from app.models.conversation import (
    InstitutionConversationMessage,
    InstitutionConversationSummary,
)
from app.services import audit_service


async def _with_session(session: Optional[AsyncSession], fn):
    """Run ``fn`` with the caller's session or a short-lived owned session."""
    if session is not None:
        return await fn(session)
    async with SessionLocal() as owned:
        result = await fn(owned)
        await owned.commit()
        return result


async def get_conversation_messages(
    *,
    user_id: int,
    conversation_id: Optional[str] = None,
    limit: int = 50,
    session: Optional[AsyncSession] = None,
) -> list[dict]:
    """Return the most recent ``limit`` messages in chronological order."""
    try:
        limit = max(0, int(limit))
    except (TypeError, ValueError):
        limit = 50
    if limit == 0:
        return []

    async def _load(db: AsyncSession) -> list[dict]:
        base = select(InstitutionConversationMessage).where(
            InstitutionConversationMessage.user_id == user_id,
        )
        if conversation_id:
            base = base.where(
                InstitutionConversationMessage.conversation_id == conversation_id,
            )
        rows = list((await db.scalars(
            base.order_by(InstitutionConversationMessage.id.desc()).limit(limit)
        )).all())
        rows.reverse()
        return [
            {
                'role': row.role,
                'content': row.content,
                'metadata': row.message_metadata or {},
                'created_at': (
                    row.created_at.isoformat() if row.created_at else None
                ),
            }
            for row in rows
        ]

    return await _with_session(session, _load)


async def save_conversation_message(
    *,
    user_id: int,
    conversation_id: str,
    role: str,
    content: str,
    metadata: dict | None = None,
    session: Optional[AsyncSession] = None,
    institution_id: int | None = None,
    ip: str = '',
) -> None:
    """Persist a conversation message and audit the write in the same transaction."""
    async def _save(db: AsyncSession) -> None:
        message = InstitutionConversationMessage(
            user_id=user_id,
            conversation_id=conversation_id,
            role=role,
            content=content,
            message_metadata=metadata or {},
        )
        db.add(message)
        await db.flush()
        await audit_service.record(
            db,
            user_id,
            'conversation_message',
            message.id,
            'CONVERSATION_MESSAGE_SAVED',
            ip,
            {
                'conversation_id': [None, conversation_id],
                'role': [None, role],
            },
            institution_id=institution_id,
        )

    await _with_session(session, _save)


async def save_conversation_summary(
    *,
    user_id: int,
    conversation_id: str,
    summary: str,
    session: Optional[AsyncSession] = None,
    institution_id: int | None = None,
    ip: str = '',
) -> dict:
    """Create or update a conversation summary and audit the write."""
    async def _save(db: AsyncSession) -> dict:
        row = await db.scalar(
            select(InstitutionConversationSummary).where(
                InstitutionConversationSummary.user_id == user_id,
                InstitutionConversationSummary.conversation_id == conversation_id,
            )
        )
        previous = row.summary if row else None
        if row is None:
            row = InstitutionConversationSummary(
                user_id=user_id,
                conversation_id=conversation_id,
                summary=summary,
            )
            db.add(row)
            await db.flush()
        else:
            row.summary = summary
            row.updated_at = datetime.now(timezone.utc)
        await audit_service.record(
            db,
            user_id,
            'conversation_summary',
            row.id,
            'CONVERSATION_SUMMARY_SAVED',
            ip,
            {
                'conversation_id': [None, conversation_id],
                'summary_changed': [previous is not None, True],
            },
            institution_id=institution_id,
        )
        return {
            'summary': row.summary,
            'user_id': row.user_id,
            'conversation_id': row.conversation_id,
            'updated_at': row.updated_at.isoformat() if row.updated_at else None,
        }

    return await _with_session(session, _save)


async def get_conversation_summary(
    *,
    user_id: int,
    conversation_id: str,
    session: Optional[AsyncSession] = None,
) -> Optional[dict]:
    async def _load(db: AsyncSession) -> Optional[dict]:
        row = await db.scalar(
            select(InstitutionConversationSummary).where(
                InstitutionConversationSummary.user_id == user_id,
                InstitutionConversationSummary.conversation_id == conversation_id,
            )
        )
        if row is None:
            return None
        return {
            'summary': row.summary,
            'user_id': row.user_id,
            'conversation_id': row.conversation_id,
            'updated_at': row.updated_at.isoformat() if row.updated_at else None,
        }

    return await _with_session(session, _load)


async def clear_conversation(
    *,
    user_id: int,
    conversation_id: str,
    session: Optional[AsyncSession] = None,
    institution_id: int | None = None,
    ip: str = '',
) -> None:
    """Delete a user's conversation messages and summary."""
    async def _clear(db: AsyncSession) -> None:
        await db.execute(
            delete(InstitutionConversationMessage).where(
                InstitutionConversationMessage.user_id == user_id,
                InstitutionConversationMessage.conversation_id == conversation_id,
            )
        )
        await db.execute(
            delete(InstitutionConversationSummary).where(
                InstitutionConversationSummary.user_id == user_id,
                InstitutionConversationSummary.conversation_id == conversation_id,
            )
        )
        await audit_service.record(
            db,
            user_id,
            'conversation',
            0,
            'CONVERSATION_CLEARED',
            ip,
            {'conversation_id': [conversation_id, None]},
            institution_id=institution_id,
        )

    await _with_session(session, _clear)


async def list_user_conversations(
    *,
    user_id: int,
    session: Optional[AsyncSession] = None,
) -> list[dict]:
    async def _load(db: AsyncSession) -> list[dict]:
        rows = list((await db.scalars(
            select(InstitutionConversationMessage)
            .where(InstitutionConversationMessage.user_id == user_id)
            .order_by(InstitutionConversationMessage.id.asc())
        )).all())
        conversations: dict[str, dict] = {}
        for row in rows:
            entry = conversations.setdefault(
                row.conversation_id,
                {
                    'conversation_id': row.conversation_id,
                    'message_count': 0,
                    'last_message': None,
                },
            )
            entry['message_count'] += 1
            entry['last_message'] = {
                'role': row.role,
                'content': row.content,
                'metadata': row.message_metadata or {},
                'created_at': row.created_at.isoformat() if row.created_at else None,
            }
        return list(conversations.values())

    return await _with_session(session, _load)
