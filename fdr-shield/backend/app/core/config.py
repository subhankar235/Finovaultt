from functools import lru_cache
import os
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import model_validator
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from cryptography.fernet import Fernet
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def settings_env_file() -> Path | None:
    """Select a development env file without loading local files in production.

    Environment variables always take precedence over this file through
    pydantic-settings. Production therefore reads deployment-injected values
    only; it never falls back to a developer or checked-in dotenv file.
    """
    app_env = os.environ.get('APP_ENV', 'dev').strip().lower()
    if app_env == 'test':
        return None
    if app_env not in {'dev', 'development'}:
        return None

    backend_dir = Path(__file__).resolve().parents[2]
    local_file = backend_dir / '.env.local'
    return local_file if local_file.is_file() else backend_dir / '.env'


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=settings_env_file(), extra='ignore')
    app_env: str = 'dev'
    database_url: str = 'postgresql+asyncpg://fdr:fdr@localhost:5432/fdrshield'
    database_connect_timeout: float = 10
    database_pool_size: int = 5
    database_max_overflow: int = 10
    database_pool_timeout: float = 30
    database_pool_recycle: int = 1800
    redis_url: str = 'redis://localhost:6379/0'
    jwt_secret: str = ''
    jwt_algorithm: str = 'HS256'
    access_token_minutes: int = 720
    refresh_token_days: int = 30
    cookie_secure: bool = False
    cookie_samesite: str = 'lax'
    cookie_domain: str = ''
    login_max_failures: int = 5
    lockout_minutes: int = 15
    initial_admin_email: str = ''
    initial_admin_password: str = ''
    super_admin_setup_secret: str = ''
    mfa_encryption_key: str = ''
    frontend_origin: str = 'http://localhost:5173'
    s3_endpoint: str = 'http://localhost:9000'
    s3_public_endpoint: str = ''
    s3_access_key: str = 'minioadmin'
    s3_secret_key: str = 'minioadmin'
    s3_region: str = 'us-east-1'
    s3_bucket: str = 'fdr-documents'
    mock_bank_url: str = 'http://localhost:9100'
    mock_bank_timeout_seconds: float = 20
    mock_bank_retries: int = 6
    mock_bank_retry_backoff_seconds: float = 2
    smtp_host: str = 'localhost'
    smtp_port: int = 1025
    smtp_user: str = ''
    smtp_pass: str = ''
    email_provider: str = 'smtp'
    email_enabled: bool = False
    resend_api_key: str = ''
    resend_webhook_secret: str = ''
    email_from: str = ''
    email_from_name: str = 'NidhiTrack'
    app_base_url: str = 'http://localhost:5173'
    notification_email_verification_minutes: int = 20
    telegram_bot_token: str = ''
    ocr_engine: str = 'disabled'
    ollama_base_url: str = ''
    ollama_model: str = ''
    ollama_api_key: str = ''
    ollama_timeout: float = 120
    ocr_space_api_key: str = ''
    ocr_space_engine: int = 3
    ocr_space_language: str = 'eng'
    ocr_space_timeout_seconds: float = 60
    ocr_format_check: bool = True
    ocr_reference_dir: str = 'reference_formats'
    storage_backend: str = 'minio'
    storage_local_path: str = './var/fdr-documents'
    celery_task_always_eager: bool = False
    cors_origins: str = 'http://localhost:5173'
    trusted_proxy_ips: str = ''
    command_llm_enabled: bool = False
    command_llm_provider_timeout: float = 15
    command_llm_groq_api_url: str = 'https://api.groq.com/openai/v1/chat/completions'
    command_llm_groq_api_key: str = ''
    command_llm_groq_model: str = 'openai/gpt-oss-120b'
    command_llm_gemini_api_url: str = 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'
    command_llm_gemini_api_key: str = ''
    command_llm_gemini_model: str = 'gemini-2.0-flash'
    command_llm_openrouter_api_url: str = 'https://openrouter.ai/api/v1/chat/completions'
    command_llm_openrouter_api_key: str = ''
    command_llm_openrouter_model: str = 'openrouter/free'
    clamav_host: str = ''
    clamav_port: int = 3310
    clamav_timeout_seconds: float = 3
    rate_limit_commands_per_minute: int = 20
    rate_limit_assistant_per_minute: int = 20
    rate_limit_ocr_per_minute: int = 10
    command_read_concurrency: int = 3
    rules_default_tz: str = 'Asia/Kolkata'
    # Demo-only toggle: reports anomaly detection as available in ML governance.
    # Set ML_ANOMALY_DEMO=true for presentations; leave false (default) in real deployments.
    ml_anomaly_demo: bool = False
    google_client_id: str = ''
    # Optional comma-separated email domains allowed for new Google official/admin
    # applications. Empty means manual approval remains the only gate.
    google_official_signup_domains: str = ''

    # Gemini embeddings for RAG (separate from the command LLM configuration).
    gemini_api_key: str = ''
    embedding_model: str = 'gemini-embedding-001'
    embedding_dimensions: int = 768
    embedding_max_retries: int = 4
    embedding_retry_base_seconds: float = 1.0

    # ==========================================
    # INSTITUTIONAL AI ASSISTANT — LLM CONFIG
    # Dedicated configuration separate from AICTE Command Center
    # ==========================================
    institution_ai_enabled: bool = False
    institution_ai_provider: str = 'groq'
    institution_groq_api_key: str = ''
    institution_groq_model: str = 'openai/gpt-oss-120b'
    institution_groq_base_url: str = 'https://api.groq.com/openai/v1'
    institution_ai_temperature: float = 0.2
    institution_ai_max_tokens: int = 4096
    institution_ai_timeout_seconds: int = 60
    institution_ai_max_retries: int = 3
    institution_ai_fallback_enabled: bool = False

    # Optional institutional Gemini (only if a separate institutional account is configured)
    institution_gemini_api_key: str = ''
    institution_gemini_model: str = ''

    # Bounded autonomous agent mode for the Institutional AI Assistant.
    # Disabled by default; the legacy single-tool planner remains the active
    # path until explicitly enabled. Shadow mode records an autonomous plan
    # alongside the legacy plan without executing it.
    institution_agent_autonomy_enabled: bool = False
    institution_agent_shadow_mode: bool = False
    institution_agent_max_steps: int = 6
    institution_agent_max_tool_calls: int = 8
    institution_agent_max_replans: int = 3
    institution_agent_max_rag_calls: int = 2
    institution_agent_max_llm_calls: int = 6
    institution_agent_per_tool_retries: int = 1
    institution_agent_run_timeout_seconds: int = 90

    @model_validator(mode='after')
    def validate_production_secrets(self):
        database_url = self.database_url.strip()
        try:
            database = make_url(database_url)
        except ArgumentError as exc:
            raise ValueError('DATABASE_URL must be a valid PostgreSQL asyncpg URL.') from exc
        if database.drivername not in {'postgresql+asyncpg', 'sqlite+aiosqlite'}:
            raise ValueError('DATABASE_URL must use postgresql+asyncpg or sqlite+aiosqlite.')
        if database.drivername == 'sqlite+aiosqlite':
            if self.app_env.lower() not in {'dev', 'development', 'test'}:
                raise ValueError('SQLite DATABASE_URL is allowed only in development or test.')
            if not database.database:
                raise ValueError('SQLite DATABASE_URL must include a database path.')
        else:
            if not database.host or not database.username or database.password is None or not database.database:
                raise ValueError('DATABASE_URL must include host, username, password and database name.')
            if database.host != database.host.strip() or database.username != database.username.strip():
                raise ValueError('DATABASE_URL host and username must not contain surrounding whitespace.')
            placeholders = {'host', 'user', 'username', 'password', 'dbname'}
            marker_values = ('replace', 'change_me', 'generate_a_secret')
            values = (database.host.casefold(), database.username.casefold(),
                      database.password.casefold(), database.database.casefold())
            if (any(value in placeholders for value in values) or
                    any(marker in value for value in values for marker in marker_values)):
                raise ValueError('DATABASE_URL contains placeholder connection values.')
            if database.port is not None and not 1 <= database.port <= 65535:
                raise ValueError('DATABASE_URL port must be between 1 and 65535.')
        self.database_url = database_url
        self.email_provider = self.email_provider.strip().lower()
        if self.email_provider not in {'smtp', 'resend'}:
            raise ValueError('EMAIL_PROVIDER must be smtp or resend.')
        try: ZoneInfo(self.rules_default_tz)
        except ZoneInfoNotFoundError as exc: raise ValueError('RULES_DEFAULT_TZ must be a valid IANA timezone.') from exc
        secret = self.jwt_secret.strip()
        if len(secret) < 32 or any(marker in secret.casefold() for marker in ('replace', 'change_me', 'generate_a_secret')):
            raise ValueError('JWT_SECRET must be a configured, random secret of at least 32 characters.')
        self.jwt_secret = secret
        self.cookie_samesite = self.cookie_samesite.strip().lower()
        if self.cookie_samesite not in {'lax', 'strict', 'none'}:
            raise ValueError('COOKIE_SAMESITE must be lax, strict, or none.')
        if self.cookie_samesite == 'none' and not self.cookie_secure:
            raise ValueError('COOKIE_SECURE must be enabled when COOKIE_SAMESITE=none.')
        if self.access_token_minutes < 1 or self.refresh_token_days < 1:
            raise ValueError('ACCESS_TOKEN_MINUTES and REFRESH_TOKEN_DAYS must be positive.')
        if not 1 <= self.command_read_concurrency <= 32:
            raise ValueError('COMMAND_READ_CONCURRENCY must be between 1 and 32.')
        if self.embedding_dimensions != 768:
            raise ValueError(
                'EMBEDDING_DIMENSIONS must be 768 for the current pgvector schema.'
            )
        if self.embedding_max_retries < 1:
            raise ValueError('EMBEDDING_MAX_RETRIES must be at least 1.')
        if self.embedding_retry_base_seconds <= 0:
            raise ValueError('EMBEDDING_RETRY_BASE_SECONDS must be positive.')
        self.jwt_algorithm=self.jwt_algorithm.strip().upper()
        if self.jwt_algorithm not in {'HS256','HS384','HS512'}:
            raise ValueError('JWT_ALGORITHM must be one of HS256, HS384, or HS512.')
        if self.app_env.lower() not in {'dev', 'development', 'test'}:
            if not self.cookie_secure:
                raise ValueError('COOKIE_SECURE must be enabled outside development.')
            if not self.frontend_origin.startswith('https://'):
                raise ValueError('FRONTEND_ORIGIN must use HTTPS outside development.')
            origins = [origin.strip() for origin in self.cors_origins.split(',') if origin.strip()]
            if '*' in origins or self.frontend_origin not in origins or any(not origin.startswith('https://') for origin in origins):
                raise ValueError('CORS_ORIGINS must list explicit HTTPS origins including FRONTEND_ORIGIN.')
            if not self.mfa_encryption_key:
                raise ValueError('MFA_ENCRYPTION_KEY must be configured outside development.')
            try: Fernet(self.mfa_encryption_key.encode())
            except Exception as exc: raise ValueError('MFA_ENCRYPTION_KEY must be a valid Fernet key.') from exc
        return self

@lru_cache
def get_settings() -> Settings:
    return Settings()
