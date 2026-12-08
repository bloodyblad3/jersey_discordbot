from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class FeedConfig(BaseModel):
    """A Reddit feed seeded into the database on first start."""

    subreddit: str
    channel_id: int


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    discord_token: str = ""
    discord_guild_id: int | None = None
    redlisten_key: str = ""
    database_url: str = "sqlite+aiosqlite:///./data/jersey.db"
    reddit_state_db: Path = Path("data/reddit_state.sqlite3")
    backup_directory: Path = Path("backups")
    backup_interval_hours: int = Field(default=24, ge=1, le=168)
    backup_retention_count: int = Field(default=14, ge=1, le=90)
    backup_max_size_mb: int = Field(default=64, ge=8, le=256)
    sentry_dsn: str | None = None
    log_level: str = "INFO"
    reddit_poll_interval_minutes: int = Field(default=46, ge=1, le=1440)
    reddit_queue_max_pending: int = Field(default=5000, ge=100, le=50000)
    reddit_parser_timeout_seconds: int = Field(default=120, ge=5, le=600)
    game_news_parser_timeout_seconds: int = Field(default=90, ge=5, le=600)
    fortnite_news_locale: str = "en-US"
    reddit_feeds_json: str = "[]"

    @property
    def feeds(self) -> list[FeedConfig]:
        """Parse feed definitions while preserving useful validation errors."""
        try:
            raw: Any = json.loads(self.reddit_feeds_json)
            if not isinstance(raw, list):
                raise ValueError("REDDIT_FEEDS_JSON must contain a JSON array")
            return [FeedConfig.model_validate(item) for item in raw]
        except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid REDDIT_FEEDS_JSON: {exc}") from exc


settings = Settings()
