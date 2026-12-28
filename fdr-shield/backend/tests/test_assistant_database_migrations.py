import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.database import DatabaseSchemaError, check_database


def test_assistant_schema_check_reports_missing_required_tables():
    # This exercises the same check with an isolated engine by replacing the
    # module engine; no configured/local/production database is touched.
    import app.core.database as database

    async def run_isolated():
        engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        previous = database.engine
        database.engine = engine
        try:
            async with engine.begin():
                pass
            with pytest.raises(DatabaseSchemaError) as error:
                await check_database()
            assert 'institution_conversation_messages' in error.value.missing_tables
        finally:
            database.engine = previous
            await engine.dispose()

    import asyncio
    asyncio.run(run_isolated())


def test_conversation_and_agent_migrations_upgrade_downgrade_upgrade(tmp_path):
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / 'assistant-migrations.sqlite'
    with sqlite3.connect(db_path) as connection:
        connection.execute('CREATE TABLE users (id INTEGER PRIMARY KEY)')
        connection.execute(
            'CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL)'
        )
        connection.execute(
            'INSERT INTO alembic_version(version_num) VALUES (?)',
            ('0040_institution_tool_idempotency',),
        )

    env = os.environ.copy()
    env.update({
        'APP_ENV': 'test',
        'DATABASE_URL': f'sqlite+aiosqlite:///{db_path.as_posix()}',
        'JWT_SECRET': 'migration-test-secret-that-is-long-enough-123456789',
    })
    env.pop('REDIS_URL', None)

    def alembic(*args):
        result = subprocess.run(
            [sys.executable, '-m', 'alembic', *args],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, (
            f'Alembic command failed ({args!r}):\n{result.stdout}\n{result.stderr}'
        )
        return result.stdout + result.stderr

    alembic('upgrade', 'head')
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            'SELECT version_num FROM alembic_version'
        ).fetchone()[0] == '0042_institution_agent_runs'
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {
            'institution_conversation_messages',
            'institution_conversation_summaries',
            'institution_agent_runs',
            'institution_agent_steps',
        } <= tables

        connection.execute(
            "INSERT INTO users(id) VALUES (1)"
        )
        connection.execute(
            """INSERT INTO institution_conversation_messages
               (user_id, conversation_id, role, content, metadata)
               VALUES (1, 'same-conversation', 'user', 'hello', '{"ok": true}')"""
        )
        row = connection.execute(
            """SELECT user_id, conversation_id, role, content, metadata, created_at
               FROM institution_conversation_messages"""
        ).fetchone()
        assert row[:4] == (1, 'same-conversation', 'user', 'hello')
        assert row[4] == '{"ok": true}'
        assert row[5]

        message_columns = {
            row[1]: row[2] for row in connection.execute(
                'PRAGMA table_info(institution_conversation_messages)'
            )
        }
        assert message_columns == {
            'id': 'INTEGER',
            'user_id': 'INTEGER',
            'conversation_id': 'VARCHAR(128)',
            'role': 'VARCHAR(32)',
            'content': 'TEXT',
            'metadata': 'JSON',
            'created_at': 'DATETIME',
        }
        foreign_keys = list(connection.execute(
            'PRAGMA foreign_key_list(institution_conversation_messages)'
        ))
        assert any(row[2] == 'users' and row[3] == 'user_id' for row in foreign_keys)
        indexes = {
            row[1] for row in connection.execute(
                'PRAGMA index_list(institution_conversation_messages)'
            )
        }
        assert 'ix_institution_conversation_messages_user_conv' in indexes
        summary_unique = list(connection.execute(
            'PRAGMA index_list(institution_conversation_summaries)'
        ))
        assert any(row[2] for row in summary_unique)

    alembic('downgrade', '0040_institution_tool_idempotency')
    with sqlite3.connect(db_path) as connection:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert 'users' in tables  # pre-existing data/table is preserved
        assert 'institution_conversation_messages' not in tables
        assert 'institution_agent_runs' not in tables

    alembic('upgrade', 'head')
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            'SELECT version_num FROM alembic_version'
        ).fetchone()[0] == '0042_institution_agent_runs'
        assert connection.execute(
            'SELECT COUNT(*) FROM users'
        ).fetchone()[0] == 1
