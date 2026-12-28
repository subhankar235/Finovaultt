from collections.abc import AsyncIterator
import asyncio
import socket
import ssl

import asyncpg
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from app.core.config import get_settings

class Base(DeclarativeBase): pass

settings = get_settings()
engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_recycle=settings.database_pool_recycle,
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
    pool_timeout=settings.database_pool_timeout,
    connect_args={'timeout': settings.database_connect_timeout},
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

REQUIRED_ASSISTANT_TABLES = {
    'users',
    'institutions',
    'fdrs',
    'audit_logs',
    'agent_preferences',
    'institution_tool_idempotency',
    'institution_tool_pending_actions',
    'institution_conversation_messages',
    'institution_conversation_summaries',
    'institution_agent_runs',
    'institution_agent_steps',
}


class DatabaseSchemaError(RuntimeError):
    def __init__(self, missing_tables: set[str]):
        self.missing_tables = tuple(sorted(missing_tables))
        super().__init__('Required application tables are missing.')


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise

async def init_db() -> None:
    if get_settings().app_env == 'dev':
        from app import models
        async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)


async def check_database() -> None:
    async with engine.connect() as connection:
        await connection.execute(text('SELECT 1'))
        table_names = await connection.run_sync(
            lambda sync_connection: set(inspect(sync_connection).get_table_names())
        )
        missing_tables = REQUIRED_ASSISTANT_TABLES - table_names
        if missing_tables:
            raise DatabaseSchemaError(missing_tables)


async def close_database() -> None:
    await engine.dispose()


def classify_database_error(exc: BaseException) -> str:
    if isinstance(exc, DatabaseSchemaError):
        return 'schema_outdated'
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
        if isinstance(current, SQLAlchemyError):
            if current.__class__.__name__ == 'TimeoutError':
                return 'pool_exhausted'
        for attr in ('orig', '__cause__', '__context__'):
            nested = getattr(current, attr, None)
            if isinstance(nested, BaseException):
                pending.append(nested)
    return 'database_unavailable'
