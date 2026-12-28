"""Fixtures: async test client, in-memory/sqlite or test-postgres session, auth token factories per role."""
import os

# Isolate tests from developer dotenv files and real provider traffic.
os.environ.setdefault('APP_ENV', 'test')
os.environ['COMMAND_LLM_ENABLED'] = 'false'
os.environ['OCR_ENGINE'] = 'disabled'
os.environ['INSTITUTION_GROQ_API_KEY'] = ''
os.environ.setdefault('JWT_SECRET', 'test-only-signing-secret-not-for-deployment-98f1')
os.environ.setdefault('DATABASE_URL',
    'postgresql+asyncpg://test:test@localhost:5432/test')
