"""Per-request runtime context for the Institutional AI Assistant graph.

LangGraph only carries channels declared on the state TypedDict.  Internal
objects such as the authenticated ``actor_user`` and the SQLAlchemy
``session`` must never be serialized into graph state (especially when an
optional checkpointer is enabled), so they are bound through contextvars for
the duration of ``run_institution_assistant_graph``.

The helpers also fall back to private keys on ``state`` so direct unit calls
to individual agent functions keep working.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

_actor_user_var: ContextVar[Any] = ContextVar('institution_actor_user', default=None)
_session_var: ContextVar[Any] = ContextVar('institution_session', default=None)
_ip_var: ContextVar[str] = ContextVar('institution_ip', default='')
_user_agent_var: ContextVar[str] = ContextVar('institution_user_agent', default='')
_idempotency_key_var: ContextVar[str | None] = ContextVar('institution_idempotency_key', default=None)
_confirmation_token_var: ContextVar[str | None] = ContextVar('institution_confirmation_token', default=None)
_approved_var: ContextVar[bool | None] = ContextVar('institution_confirmation_approved', default=None)
_trace_id_var: ContextVar[str] = ContextVar('institution_trace_id', default='')


def bind_institution_runtime(state: dict[str, Any]) -> dict[str, Token]:
    """Bind runtime-only request context before invoking the graph."""
    return {
        'actor_user': _actor_user_var.set(state.get('_actor_user')),
        'session': _session_var.set(state.get('_session')),
        'ip': _ip_var.set(state.get('_ip', '') or ''),
        'user_agent': _user_agent_var.set(state.get('_user_agent', '') or ''),
        'idempotency_key': _idempotency_key_var.set(state.get('_idempotency_key')),
        'confirmation_token': _confirmation_token_var.set(state.get('_confirmation_token')),
        'approved': _approved_var.set(state.get('_approved')),
        'trace_id': _trace_id_var.set(
            str(state.get('_trace_id') or state.get('trace_id') or '')
        ),
    }


def reset_institution_runtime(tokens: dict[str, Token]) -> None:
    """Restore previous contextvar values after the graph finishes."""
    if not tokens:
        return
    for var, token in (
        (_actor_user_var, tokens.get('actor_user')),
        (_session_var, tokens.get('session')),
        (_ip_var, tokens.get('ip')),
        (_user_agent_var, tokens.get('user_agent')),
        (_idempotency_key_var, tokens.get('idempotency_key')),
        (_confirmation_token_var, tokens.get('confirmation_token')),
        (_approved_var, tokens.get('approved')),
        (_trace_id_var, tokens.get('trace_id')),
    ):
        if token is not None:
            var.reset(token)


def get_institution_runtime(state: dict[str, Any] | None = None):
    """Return (actor_user, session, ip, user_agent) for the current request."""
    actor_user = None
    session = None
    ip = ''
    user_agent = ''
    if isinstance(state, dict):
        actor_user = state.get('_actor_user')
        session = state.get('_session')
        ip = state.get('_ip') or ''
        user_agent = state.get('_user_agent') or ''
    if actor_user is None:
        actor_user = _actor_user_var.get()
    if session is None:
        session = _session_var.get()
    if not ip:
        ip = _ip_var.get()
    if not user_agent:
        user_agent = _user_agent_var.get()
    return actor_user, session, ip, user_agent


def get_idempotency_key(state: dict[str, Any] | None = None) -> str | None:
    if isinstance(state, dict) and state.get('_idempotency_key'):
        return str(state['_idempotency_key'])
    return _idempotency_key_var.get()


def get_confirmation_token(state: dict[str, Any] | None = None) -> str | None:
    if isinstance(state, dict) and state.get('_confirmation_token'):
        return str(state['_confirmation_token'])
    return _confirmation_token_var.get()


def get_trace_id(state: dict[str, Any] | None = None) -> str:
    if isinstance(state, dict):
        value = state.get('_trace_id') or state.get('trace_id')
        if value:
            return str(value)
    return _trace_id_var.get() or ''
