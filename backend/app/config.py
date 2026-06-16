"""Application configuration loaded from environment / .env file."""
from functools import lru_cache
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_graph_version: str = "v21.0"
    meta_redirect_uri: str = "http://localhost:8000/api/auth/callback"
    frontend_url: str = "http://localhost:5173"
    meta_scopes: str = (
        "ads_management,ads_read,business_management,"
        "pages_show_list,pages_read_engagement"
    )
    google_drive_api_key: Optional[str] = None
    session_secret: str = "change-me-to-a-long-random-string"
    # Postgres / Supabase connection string. Accepts either the standard
    # `postgresql://...` URL (we'll swap in the asyncpg driver automatically)
    # or `postgresql+asyncpg://...`.
    database_url: str = ""

    @property
    def graph_base(self) -> str:
        return f"https://graph.facebook.com/{self.meta_graph_version}"

    @property
    def scopes_list(self) -> list[str]:
        return [s.strip() for s in self.meta_scopes.split(",") if s.strip()]

    @property
    def is_configured(self) -> bool:
        return bool(self.meta_app_id and self.meta_app_secret)

    @property
    def async_database_url(self) -> str:
        """Database URL with the asyncpg driver forced on."""
        url = (self.database_url or "").strip()
        if not url:
            return ""
        if url.startswith("postgresql+asyncpg://"):
            return url
        if url.startswith("postgresql://"):
            return "postgresql+asyncpg://" + url[len("postgresql://"):]
        if url.startswith("postgres://"):
            return "postgresql+asyncpg://" + url[len("postgres://"):]
        return url

    @property
    def sync_database_url(self) -> str:
        """Database URL with psycopg2 driver — used by Alembic offline mode."""
        url = (self.database_url or "").strip()
        if not url:
            return ""
        if url.startswith("postgresql+asyncpg://"):
            return "postgresql://" + url[len("postgresql+asyncpg://"):]
        return url

    @property
    def db_configured(self) -> bool:
        return bool(self.async_database_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()
