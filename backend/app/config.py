"""Settings, read from FINOPS_* environment variables or backend/.env."""

from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
DEFAULT_DATABASE = BACKEND_DIR / "data" / "finops.db"

# There is no production authentication yet, so nothing else may start.
RUNNABLE_ENVIRONMENTS = ("development", "test")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FINOPS_", env_file=BACKEND_DIR / ".env", extra="ignore"
    )

    environment: str = "development"
    database_url: str = f"sqlite:///{DEFAULT_DATABASE.as_posix()}"
    max_upload_bytes: int = 5_000_000
    max_import_rows: int = 20_000
    # Pretends that it is another day, for tests and demonstrations.
    today: date | None = None

    def current_date(self) -> date:
        return self.today or date.today()


@lru_cache
def get_settings() -> Settings:
    return Settings()
