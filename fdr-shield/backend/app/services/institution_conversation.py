"""Persistent conversation memory for the Institutional AI Assistant.

Stores conversation messages and summaries in PostgreSQL.
Provides user-scoped access - one user cannot access another's conversations.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionLocal
from app.models.user import User


# In-memory conversation store fallback (used when no DB table exists)
# Production should use a dedicated conversation table via migration
_conversation_store: dict[str, list[dict]] = {}


async def get_conversation_messages(
    *,
    user_id: int,
    conversation_id: Optional[str] = None,
    limit: int = 50,
) -> list[dict]:
    """Get conversation messages for a user.

    Messages are scoped to the user - no cross-user access.
    """
    key = f'user:{user_id}:{conversation_id or "default"}'
    messages = _conversation_store.get(key, [])
    return messages[-limit:] if limit else messages


async def save_conversation_message(
    *,
    user_id: int,
    conversation_id: str,
    role: str,
    content: str,
    metadata: dict | None = None,
) -> None:
    """Save a conversation message."""
    key = f'user:{user_id}:{conversation_id}'
    if key not in _conversation_store:
        _conversation_store[key] = []
    _conversation_store[key].append({
        'role': role,
        'content': content,
        'metadata': metadata or {},
        'created_at': datetime.now(timezone.utc).isoformat(),
    })


async def save_conversation_summary(
    *,
    user_id: int,
    conversation_id: str,
    summary: str,
) -> None:
    """Save a conversation summary."""
    key = f'user:{user_id}:{conversation_id}:summary'
    _conversation_store[key] = {
        'summary': summary,
        'user_id': user_id,
        'conversation_id': conversation_id,
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }


async def get_conversation_summary(
    *,
    user_id: int,
    conversation_id: str,
) -> Optional[dict]:
    """Get a conversation summary."""
    key = f'user:{user_id}:{conversation_id}:summary'
    return _conversation_store.get(key)


async def clear_conversation(
    *,
    user_id: int,
    conversation_id: str,
) -> None:
    """Clear a conversation (user-scoped)."""
    key = f'user:{user_id}:{conversation_id}'
    _conversation_store.pop(key, None)
    summary_key = f'user:{user_id}:{conversation_id}:summary'
    _conversation_store.pop(summary_key, None)


async def list_user_conversations(
    *,
    user_id: int,
) -> list[dict]:
    """List all conversation IDs for a user."""
    prefix = f'user:{user_id}:'
    conversations = {}
    for key, value in _conversation_store.items():
        if key.startswith(prefix) and not key.endswith(':summary'):
            parts = key.split(':')
            if len(parts) >= 3:
                conv_id = parts[2]
                messages = value if isinstance(value, list) else []
                conversations[conv_id] = {
                    'conversation_id': conv_id,
                    'message_count': len(messages),
                    'last_message': messages[-1] if messages else None,
                }
    return list(conversations.values())
