from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path
from sqlalchemy.engine import make_url, URL


class Settings(BaseSettings):
    app_env: str = "development"
    secret_key: str = "dev-only-change-me"
    database_url: str = "sqlite:///./lost_found.db"
    demo_mode: bool = True
    google_cloud_storage_bucket: str | None = None
    max_upload_mb: int = 8
    frontend_origin: str = "http://localhost:5173"
    additional_frontend_origins: str = ""
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None
    bootstrap_admin_name: str = "Campus Administrator"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)


settings = Settings()


def resolved_database_url(value: str | None = None) -> str:
    """Resolve relative SQLite URLs against backend/, independent of process CWD."""
    value = value or settings.database_url
    parsed = make_url(value)
    if parsed.get_backend_name() != "sqlite" or parsed.database in (None, ":memory:"):
        return value
    path = Path(parsed.database)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return URL.create("sqlite", database=str(path)).render_as_string(hide_password=False)


def allowed_frontend_origins() -> list[str]:
    origins = [settings.frontend_origin.strip()]
    origins.extend(origin.strip() for origin in settings.additional_frontend_origins.split(","))
    if settings.app_env != "production":
        origins.extend(["http://localhost:5173", "http://127.0.0.1:5173"])
    return list(dict.fromkeys(origin for origin in origins if origin))
