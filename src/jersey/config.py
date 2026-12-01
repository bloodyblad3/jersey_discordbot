import json
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


class FeedConfig(BaseSettings):
    subreddit: str
    channel_id: int
    allowed_flairs: list[str] = Field(default_factory=list)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    discord_token: str
    discord_guild_id: int | None = None

    fetchlayer_token: str = ""

    database_url: str = "sqlite+aiosqlite:///./jersey.db"
    sentry_dsn: str | None = None

    reddit_feeds_json: str = "[]"

    @property
    def feeds(self) -> list[FeedConfig]:
        try:
            data = json.loads(self.reddit_feeds_json)
            return [FeedConfig(**item) for item in data]
        except (json.JSONDecodeError, TypeError) as e:
            raise ValueError(f"Некорректный REDDIT_FEEDS_JSON: {e}") from e


settings = Settings()