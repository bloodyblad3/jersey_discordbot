from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


class RedditFeed(SQLModel, table=True):
    __tablename__: ClassVar[str] = "reddit_feeds"

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    subreddit: str = Field(index=True)
    channel_id: int
    # Existing column stores the per-subreddit deny-list for RSS flair/category terms.
    allowed_flairs_json: str = Field(default="[]")
    enabled: bool = Field(default=True)
    filter_categories_json: str = Field(default="null")
    last_post_id: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RedditDelivery(SQLModel, table=True):
    """Discord-side delivery ledger; protects retries after parser acknowledgements fail."""

    __tablename__: ClassVar[str] = "reddit_deliveries"
    __table_args__ = (
        UniqueConstraint("guild_id", "subreddit", "post_id", name="uq_reddit_delivery"),
    )

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    subreddit: str = Field(index=True)
    post_id: str
    channel_id: int
    message_id: int
    delivered_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class GuildJoinRole(SQLModel, table=True):
    __tablename__: ClassVar[str] = "guild_join_roles"

    guild_id: int = Field(primary_key=True)
    role_id: int


class GameRolePanel(SQLModel, table=True):
    __tablename__: ClassVar[str] = "game_role_panels"

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    channel_id: int
    message_id: int = Field(unique=True, index=True)
    roles_json: str = Field(default="[]")


class Poll(SQLModel, table=True):
    __tablename__: ClassVar[str] = "polls"

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    channel_id: int
    message_id: int | None = Field(default=None, unique=True, index=True)
    creator_id: int
    title: str
    options_json: str
    allow_multiple: bool = Field(default=False)
    ends_at: datetime | None = Field(default=None, index=True)
    is_closed: bool = Field(default=False)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class PollVote(SQLModel, table=True):
    __tablename__: ClassVar[str] = "poll_votes"
    __table_args__ = (UniqueConstraint("poll_id", "user_id", name="uq_poll_vote_user"),)

    id: int | None = Field(default=None, primary_key=True)
    poll_id: int = Field(index=True)
    user_id: int = Field(index=True)
    choices_json: str


class Reminder(SQLModel, table=True):
    __tablename__: ClassVar[str] = "reminders"

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    channel_id: int
    user_id: int = Field(index=True)
    title: str
    # SQLModel 0.0.50 maps datetime to UTCDateTime: keep values timezone-aware.
    remind_at: datetime = Field(index=True)
    timezone: str = Field(default="UTC")
    local_datetime: str
    repeat_yearly: bool = Field(default=False)
    delivery_lease_token: str | None = Field(default=None)
    delivery_lease_until: datetime | None = Field(default=None, index=True)
    next_attempt_at: datetime | None = Field(default=None, index=True)
    delivery_attempts: int = Field(default=0)
    delivery_failed: bool = Field(default=False)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class GuildVoiceConfig(SQLModel, table=True):
    __tablename__: ClassVar[str] = "guild_voice_configs"

    guild_id: int = Field(primary_key=True)
    lobby_channel_id: int
    category_id: int
    default_user_limit: int = Field(default=0)


class TemporaryVoiceRoom(SQLModel, table=True):
    __tablename__: ClassVar[str] = "temporary_voice_rooms"

    channel_id: int = Field(primary_key=True)
    guild_id: int = Field(index=True)
    owner_id: int
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class VoicePreferences(SQLModel, table=True):
    """Persistent per-owner defaults for temporary voice rooms."""

    __tablename__: ClassVar[str] = "voice_preferences"
    __table_args__ = (UniqueConstraint("guild_id", "owner_id", name="uq_voice_preferences_owner"),)

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    owner_id: int = Field(index=True)
    room_name: str | None = Field(default=None)
    user_limit: int = Field(default=0)
    is_locked: bool = Field(default=False)
    access_json: str = Field(default="{}")


class GameNewsSource(SQLModel, table=True):
    """Guild-specific destination and role for an official game-news source."""

    __tablename__: ClassVar[str] = "game_news_sources"
    __table_args__ = (
        UniqueConstraint("guild_id", "provider", "app_id", name="uq_game_news_source"),
    )

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    game: str
    provider: str = Field(default="steam")
    app_id: int
    channel_id: int
    role_id: int | None = Field(default=None)
    enabled: bool = Field(default=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class GameNewsDelivery(SQLModel, table=True):
    """Discord-side idempotency ledger for official news deliveries."""

    __tablename__: ClassVar[str] = "game_news_deliveries"
    __table_args__ = (
        UniqueConstraint("guild_id", "source_id", "article_id", name="uq_game_news_delivery"),
    )

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    source_id: int = Field(foreign_key="game_news_sources.id", ondelete="CASCADE")
    article_id: str
    message_id: int
    delivery_status: str = Field(default="published")
    pinned: bool = Field(default=True)
    role_notified: bool = Field(default=True)
    delivered_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class GameNewsSchedulerState(SQLModel, table=True):
    """Persistent schedule markers shared across bot restarts."""

    __tablename__: ClassVar[str] = "game_news_scheduler_state"

    id: int = Field(default=1, primary_key=True)
    last_regular_at: datetime | None = Field(default=None)
    last_daily_moscow_date: str | None = Field(default=None)


class PlannerItem(SQLModel, table=True):
    """Persistent personal notes, timers, reminders and recurring events."""

    __tablename__: ClassVar[str] = "planner_items"

    id: int | None = Field(default=None, primary_key=True)
    guild_id: int = Field(index=True)
    channel_id: int
    delivery_mode: str = Field(default="dm")
    user_id: int = Field(index=True)
    kind: str = Field(default="reminder", index=True)
    title: str
    body: str = Field(default="")
    scheduled_at: datetime | None = Field(default=None, index=True)
    advance_at: datetime | None = Field(default=None, index=True)
    advance_sent: bool = Field(default=False)
    channel_delivered: bool = Field(default=False)
    dm_delivered: bool = Field(default=False)
    timezone: str = Field(default="UTC")
    local_datetime: str | None = Field(default=None)
    recurrence: str = Field(default="none")
    interval_seconds: int | None = Field(default=None)
    recurrence_anchor_day: int | None = Field(default=None)
    status: str = Field(default="active", index=True)
    delivery_lease_token: str | None = Field(default=None)
    delivery_lease_until: datetime | None = Field(default=None, index=True)
    next_attempt_at: datetime | None = Field(default=None, index=True)
    delivery_attempts: int = Field(default=0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = Field(default=None)


class GuildChannelConfig(SQLModel, table=True):
    """Per-guild destinations for reminders, polls and audit logs."""

    __tablename__: ClassVar[str] = "guild_channel_configs"
    guild_id: int = Field(primary_key=True)
    reminders_channel_id: int | None = Field(default=None)
    polls_channel_id: int | None = Field(default=None)
    audit_log_channel_id: int | None = Field(default=None)
