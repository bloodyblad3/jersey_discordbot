from datetime import datetime, timezone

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