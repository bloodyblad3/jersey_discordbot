from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


class RedditFeed(SQLModel, table=True):
    __tablename__ = "reddit_feeds"

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    subreddit: str = Field(index=True)
    channel_id: int
    allowed_flairs_json: str = Field(default="[]")
    last_post_id: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ReactionRoleMessage(SQLModel, table=True):
    __tablename__ = "reaction_role_messages"

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    message_id: int = Field(unique=True, index=True)
    channel_id: int
    emoji_role_map: str = Field(default="{}")


class RedditDelivery(SQLModel, table=True):
    """Discord-side delivery ledger; protects retries after parser acknowledgements fail."""

    __tablename__ = "reddit_deliveries"
    __table_args__ = (
        UniqueConstraint("guild_id", "subreddit", "post_id", name="uq_reddit_delivery"),
    )

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    subreddit: str = Field(index=True)
    post_id: str
    channel_id: int
    message_id: int
    delivered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
