"""Bounded-autonomy budget and loop-detection helpers."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from app.core.config import get_settings


def default_budgets(settings=None) -> dict[str, int]:
    """Return hard autonomy limits from settings (never LLM-controlled)."""
    settings = settings or get_settings()
    return {
        'max_steps': max(1, int(getattr(settings, 'institution_agent_max_steps', 6))),
        'max_tool_calls': max(1, int(getattr(settings, 'institution_agent_max_tool_calls', 8))),
        'max_replans': max(0, int(getattr(settings, 'institution_agent_max_replans', 3))),
        'max_rag_calls': max(0, int(getattr(settings, 'institution_agent_max_rag_calls', 2))),
        'max_llm_calls': max(0, int(getattr(settings, 'institution_agent_max_llm_calls', 6))),
        'per_tool_retries': max(0, int(getattr(settings, 'institution_agent_per_tool_retries', 1))),
        'run_timeout_seconds': max(1, int(getattr(settings, 'institution_agent_run_timeout_seconds', 90))),
    }


def default_usage() -> dict[str, int]:
    return {
        'tool_calls': 0,
        'rag_calls': 0,
        'replans': 0,
        'llm_calls': 0,
        'steps_executed': 0,
    }


def get_budgets(state: dict[str, Any], settings=None) -> dict[str, int]:
    budgets = default_budgets(settings)
    state_budgets = state.get('budgets')
    if isinstance(state_budgets, dict):
        for key in budgets:
            if key in state_budgets:
                try:
                    budgets[key] = max(0, int(state_budgets[key]))
                except (TypeError, ValueError):
                    pass
    return budgets


def get_usage(state: dict[str, Any]) -> dict[str, int]:
    usage = default_usage()
    state_usage = state.get('budget_usage')
    if isinstance(state_usage, dict):
        for key in usage:
            try:
                usage[key] = max(0, int(state_usage.get(key, 0) or 0))
            except (TypeError, ValueError):
                usage[key] = 0
    return usage


def can_consume(state: dict[str, Any], key: str, amount: int = 1, settings=None) -> bool:
    budgets = get_budgets(state, settings)
    usage = get_usage(state)
    if key == 'tool_calls':
        limit = budgets['max_tool_calls']
    elif key == 'rag_calls':
        limit = budgets['max_rag_calls']
    elif key == 'replans':
        limit = budgets['max_replans']
    elif key == 'llm_calls':
        limit = budgets['max_llm_calls']
    elif key == 'steps_executed':
        limit = budgets['max_steps']
    else:
        return False
    return usage.get(key, 0) + amount <= limit


def consume(state: dict[str, Any], key: str, amount: int = 1, settings=None) -> tuple[dict[str, int], bool]:
    """Return ``(new_usage, consumed)``; usage is unchanged if over budget."""
    usage = get_usage(state)
    if not can_consume(state, key, amount, settings):
        return usage, False
    usage[key] = usage.get(key, 0) + amount
    return usage, True


def is_timed_out(state: dict[str, Any], now: float | None = None, settings=None) -> bool:
    started = state.get('run_started_at')
    if not started:
        return False
    budgets = get_budgets(state, settings)
    try:
        elapsed = (now if now is not None else time.time()) - float(started)
    except (TypeError, ValueError):
        return False
    return elapsed > budgets['run_timeout_seconds']


def arithmetic_summary(state: dict[str, Any]) -> dict[str, Any]:
    return {
        'budgets': get_budgets(state),
        'usage': get_usage(state),
        'timed_out': is_timed_out(state),
    }


def normalize_arguments(arguments: Any) -> dict[str, Any]:
    """Strip internal/secret keys and normalize nested values for loop signatures."""
    if not isinstance(arguments, dict):
        return {}
    clean = {
        key: value for key, value in arguments.items()
        if not str(key).startswith('_')
        and str(key) not in {'confirmation_token', 'password', 'api_key', 'secret'}
    }
    try:
        return json.loads(json.dumps(clean, sort_keys=True, default=str))
    except Exception:
        return {str(k): str(v) for k, v in clean.items()}


def stable_hash(value: Any) -> str:
    try:
        serialized = json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)
    except Exception:
        serialized = str(value)
    return hashlib.sha256(serialized[:50000].encode('utf-8')).hexdigest()


def step_signature(tool_name: str, arguments: Any, observation_state: str) -> str:
    normalized = normalize_arguments(arguments)
    payload = json.dumps(
        {
            'tool': tool_name or '',
            'arguments': normalized,
            'observation': observation_state or '',
        },
        sort_keys=True, separators=(',', ':'), default=str,
    )
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()
