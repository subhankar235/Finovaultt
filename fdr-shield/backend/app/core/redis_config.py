"""Redis connection configuration with proper TLS/SSL handling.

Provides a shared connection pool, health checks, and graceful
degradation when Redis is unavailable.
"""

from __future__ import annotations

import logging
import ssl
import threading
from typing import Any
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

import redis.asyncio as aioredis
from redis.asyncio import Redis

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_redis_pool: Any = None
_redis_pool_lock = threading.Lock()


def _normalize_redis_url(raw_url: str) -> str:
    """Normalize Redis URL for SSL/TLS compatibility.

    Fixes common issues:
    - ssl_cert_reqs=CERT_NONE -> ssl_cert_reqs=none (redis-py expects lowercase)
    - Adds ssl_check_hostname=false for Render internal hostnames
      whose certificate may not match the hostname.
    """
    parsed = urlparse(raw_url)
    if parsed.scheme != 'rediss':
        return raw_url

    params = parse_qsl(parsed.query, keep_blank_values=True)
    normalized: list[tuple[str, str]] = []
    for key, value in params:
        key_lower = key.lower()
        if key_lower == 'ssl_cert_reqs':
            # redis-py expects lowercase: none, optional, required
            normalized.append((key, value.lower()))
        elif key_lower == 'ssl_check_hostname':
            normalized.append((key, value.lower()))
        else:
            normalized.append((key, value))

    # Ensure ssl_check_hostname is set for internal hostnames
    has_hostname_check = any(k.lower() == 'ssl_check_hostname' for k, _ in normalized)
    if not has_hostname_check:
        normalized.append(('ssl_check_hostname', 'false'))

    new_query = urlencode(normalized)
    return urlunparse((
        parsed.scheme, parsed.netloc, parsed.path,
        parsed.params, new_query, parsed.fragment,
    ))


def get_redis_url() -> str:
    """Return the normalized Redis URL from settings."""
    return _normalize_redis_url(get_settings().redis_url)


def _ssl_context_from_url() -> dict[str, Any] | None:
    """Extract SSL connection kwargs from the normalized Redis URL."""
    raw_url = get_settings().redis_url
    parsed = urlparse(raw_url)
    if parsed.scheme != 'rediss':
        return None

    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    ssl_kwargs: dict[str, Any] = {}

    cert_reqs = params.get('ssl_cert_reqs', 'none').lower()
    if cert_reqs == 'none':
        ssl_kwargs['ssl_cert_reqs'] = ssl.CERT_NONE
    elif cert_reqs == 'optional':
        ssl_kwargs['ssl_cert_reqs'] = ssl.CERT_OPTIONAL
    elif cert_reqs == 'required':
        ssl_kwargs['ssl_cert_reqs'] = ssl.CERT_REQUIRED

    check_hostname = params.get('ssl_check_hostname', 'false').lower()
    ssl_kwargs['ssl_check_hostname'] = check_hostname == 'true'

    return ssl_kwargs


async def get_redis_client() -> Redis:
    """Get or create a shared Redis client with connection pooling."""
    global _redis_pool
    if _redis_pool is None:
        # Construction is synchronous and does not connect. Guard it with a
        # thread lock so concurrent first requests do not leak extra pools.
        with _redis_pool_lock:
            if _redis_pool is None:
                url = get_redis_url()
                ssl_kwargs = _ssl_context_from_url() or {}
                _redis_pool = Redis.from_url(
                    url,
                    decode_responses=True,
                    socket_connect_timeout=5,
                    socket_timeout=5,
                    socket_keepalive=True,
                    health_check_interval=30,
                    max_connections=20,
                    **ssl_kwargs,
                )
    return _redis_pool


async def redis_health_check() -> dict[str, Any]:
    """Check Redis connectivity. Returns status and diagnostics."""
    result: dict[str, Any] = {
        'configured': bool(get_settings().redis_url.strip()),
        'scheme': 'unknown',
        'host': 'unknown',
        'ping': False,
        'error': None,
    }
    try:
        parsed = urlparse(get_settings().redis_url)
        result['scheme'] = parsed.scheme
        result['host'] = parsed.hostname or 'unknown'
        result['port'] = parsed.port

        client = await get_redis_client()
        pong = await client.ping()
        result['ping'] = bool(pong)
    except Exception as exc:
        logger.warning('Redis health check failed: %s', type(exc).__name__)
        # Exception strings from clients can contain URLs or deployment detail.
        result['error'] = type(exc).__name__
    return result


async def close_redis() -> None:
    """Close the shared Redis connection pool."""
    global _redis_pool
    if _redis_pool is not None:
        pool = _redis_pool
        _redis_pool = None
        try:
            await pool.aclose()
        except Exception:
            logger.exception('Error closing Redis pool.')
