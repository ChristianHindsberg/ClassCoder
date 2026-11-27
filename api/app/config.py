"""Settings read from the environment (and .env). Defaults suit tests and local development only."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The app connects as a role that cannot UPDATE or DELETE events.
    database_url: str = "sqlite:///./dev.db"
    # Migrations and admin commands connect as the schema owner.
    migration_database_url: str | None = None
    app_db_role: str = "classcoder_app"

    data_dir: Path = Path("./data")

    runner_url: str = "ws://localhost:8001"
    runner_token: str = "dev-runner-token"

    # "hashing" needs no download and is used in tests; "fastembed" is the real local model.
    embedder: str = "hashing"
    # "fake" needs no API key and is used in tests; "claude" calls the Claude API.
    model_provider: str = "fake"
    anthropic_api_key: str | None = None
    tutor_model: str = "claude-haiku-5-5"

    # Secure cookies need https. Set COOKIE_SECURE=false only for local http development; the API
    # then logs a warning at startup.
    cookie_secure: bool = True
    # The absolute maximum age of a login; a login also ends after this many idle hours.
    session_days: int = 14
    session_idle_hours: int = 12

    # How long logs and work are kept, shown in the first-login notice: "kept until <this>".
    retention_notice: str = "the end of the term plus one year"

    # Serve /api/docs and /api/openapi.json. Off by default.
    enable_api_docs: bool = False

    # Demo mode (app/demo.py): seeds demo accounts at startup and adds one-click demo logins, which
    # skip the password. Only for a local demo stack (docker-compose.demo.yml); the API refuses to
    # start with it on unless COOKIE_SECURE is false and CLASSCODER_DOMAIN is empty.
    demo_mode: bool = False
    # The public name in the deploy profile (Caddy). Only read here to refuse demo mode on a server.
    classcoder_domain: str = ""
    # The demo stack's published address (docker-compose.demo.yml); the API refuses demo mode if it
    # is not on the local machine. Empty outside Compose.
    demo_web_publish: str = ""
    # Client addresses, besides loopback, that demo logins accept: the demo network's Docker gateway,
    # which is where the host's own browser comes from. Set by docker-compose.demo.yml.
    demo_allowed_clients: str = ""

    @property
    def materials_dir(self) -> Path:
        return self.data_dir / "materials"

    @property
    def keys_dir(self) -> Path:
        return self.data_dir / "keys"


@lru_cache
def get_settings() -> Settings:
    return Settings()
