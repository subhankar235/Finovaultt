"""Diagnose PostgreSQL configuration and connectivity without printing credentials."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import ssl

import asyncpg
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

DEFAULT_DATABASE_URL = 'postgresql+asyncpg://fdr:fdr@localhost:5432/fdrshield'


def _database_url() -> tuple[str, str]:
    if os.environ.get('DATABASE_URL'):
        return os.environ['DATABASE_URL'], 'environment'
    env_file = Path(__file__).resolve().parents[1] / '.env'
    if env_file.exists():
        for line in env_file.read_text(encoding='utf-8-sig').splitlines():
            if line.strip().startswith('DATABASE_URL='):
                return line.split('=', 1)[1].strip(), 'env_file'
    return DEFAULT_DATABASE_URL, 'default'


def _classify(exc: BaseException) -> str:
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, socket.gaierror):
            return 'dns'
        if isinstance(current, (asyncpg.InvalidPasswordError,
                                asyncpg.InvalidAuthorizationSpecificationError)):
            return 'authentication'
        if isinstance(current, ssl.SSLError):
            return 'ssl'
        if isinstance(current, (asyncio.TimeoutError, TimeoutError)):
            return 'timeout'
        if isinstance(current, (ConnectionRefusedError, OSError)):
            return 'network'
        if isinstance(current, (asyncpg.InvalidCatalogNameError,
                                asyncpg.CannotConnectNowError)):
            return 'database_unavailable'
        if isinstance(current, SQLAlchemyError) and current.__class__.__name__ == 'TimeoutError':
            return 'pool_exhausted'
        for attr in ('orig', '__cause__', '__context__'):
            nested = getattr(current, attr, None)
            if isinstance(nested, BaseException):
                pending.append(nested)
    return 'database_unavailable'


async def _direct_asyncpg(url_text: str, timeout: float) -> tuple[bool, str | None]:
    dsn = url_text.replace('postgresql+asyncpg://', 'postgresql://', 1)
    try:
        connection = await asyncpg.connect(dsn, timeout=timeout)
        await connection.close()
        return True, None
    except Exception as exc:
        return False, _classify(exc)


async def _sqlalchemy(url_text: str, timeout: float) -> tuple[bool, str | None]:
    engine = create_async_engine(url_text, connect_args={'timeout': timeout})
    try:
        async with engine.connect() as connection:
            await connection.execute(text('SELECT 1'))
        return True, None
    except Exception as exc:
        return False, _classify(exc)
    finally:
        await engine.dispose()


async def diagnose() -> dict:
    database_url, source = _database_url()
    try:
        url = make_url(database_url)
    except Exception as exc:
        return {
            'source': source,
            'configured': bool(database_url),
            'parse': {'ok': False, 'category': 'malformed_url'},
            'error': type(exc).__name__,
        }
    host = url.host or ''
    port = url.port or 5432
    result = {
        'source': source,
        'configured': bool(database_url),
        'scheme': url.drivername,
        'host': host,
        'port': port,
        'database': url.database or '',
        'username_set': bool(url.username),
        'password_set': url.password is not None,
        'ssl': url.query.get('ssl') or url.query.get('sslmode') or 'default',
        'dns': {'ok': False, 'category': None},
        'tcp': {'ok': False, 'category': None},
        'asyncpg': {'ok': False, 'category': None},
        'sqlalchemy': {'ok': False, 'category': None},
    }
    try:
        await asyncio.get_running_loop().getaddrinfo(host, port)
        result['dns']['ok'] = True
    except Exception as exc:
        result['dns']['category'] = _classify(exc)

    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5)
        writer.close()
        await writer.wait_closed()
        result['tcp']['ok'] = True
    except Exception as exc:
        result['tcp']['category'] = _classify(exc)

    asyncpg_ok, asyncpg_category = await _direct_asyncpg(database_url, 5)
    result['asyncpg'] = {'ok': asyncpg_ok, 'category': asyncpg_category}
    sqlalchemy_ok, sqlalchemy_category = await _sqlalchemy(database_url, 5)
    result['sqlalchemy'] = {'ok': sqlalchemy_ok, 'category': sqlalchemy_category}
    return result


if __name__ == '__main__':
    print(json.dumps(asyncio.run(diagnose()), indent=2))
