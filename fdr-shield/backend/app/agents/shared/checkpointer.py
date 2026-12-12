"""PostgreSQL checkpointer connection normalization for LangGraph agents."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def postgres_connection_string(database_url: str) -> str:
    """Normalize async SQLAlchemy Postgres URLs for psycopg checkpointers."""
    url = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    url = url.replace("postgres+asyncpg://", "postgresql://", 1)
    parts = urlsplit(url)
    if not parts.query:
        return url
    raw_params = parse_qsl(parts.query, keep_blank_values=True)
    keys = {key.lower() for key, _ in raw_params}
    normalized: list[tuple[str, str]] = []
    for key, value in raw_params:
        if key.lower() == "ssl":
            if "sslmode" not in keys:
                normalized.append(("sslmode", {"true": "require", "false": "disable"}.get(value.lower(), value)))
        else:
            normalized.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(normalized), parts.fragment))
