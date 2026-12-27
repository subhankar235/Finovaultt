from pathlib import Path

from app.core.config import settings_env_file


def test_development_database_uses_local_override_when_present(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'dev')
    selected = settings_env_file()
    backend_dir = Path(__file__).resolve().parents[1]
    local_file = backend_dir / '.env.local'

    assert selected == (local_file if local_file.is_file() else backend_dir / '.env')


def test_production_never_loads_a_repository_dotenv_file(monkeypatch):
    monkeypatch.setenv('APP_ENV', 'production')
    assert settings_env_file() is None


def test_shell_database_url_still_overrides_development_dotenv(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv('APP_ENV', 'dev')
    monkeypatch.setenv(
        'DATABASE_URL',
        'postgresql+asyncpg://local-user:local-password@127.0.0.1:5432/testdb',
    )
    settings = Settings()
    assert settings.database_url.endswith('@127.0.0.1:5432/testdb')
