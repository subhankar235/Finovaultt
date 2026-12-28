from pathlib import Path

from app.core.config import Settings


def test_backend_uses_its_dotenv_file():
    backend_dir = Path(__file__).resolve().parents[1]
    assert Settings.model_config['env_file'] == backend_dir / '.env'


def test_shell_database_url_still_overrides_dotenv(monkeypatch):
    monkeypatch.setenv(
        'DATABASE_URL',
        'postgresql+asyncpg://local-user:local-password@127.0.0.1:5432/testdb',
    )
    settings = Settings()
    assert settings.database_url.endswith('@127.0.0.1:5432/testdb')
