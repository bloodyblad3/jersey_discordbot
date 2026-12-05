"""Add data-integrity constraints and query indexes.

Revision ID: 0002_integrity
Revises: 0001_initial
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_integrity"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

_NORMALIZED_SUBREDDIT = (
    "trim(trim(replace(replace(replace(replace(replace({_NORMALIZED_SUBREDDIT}, "
    "'https://www.reddit.com/r/', ''), 'https://reddit.com/r/', ''), "
    "'http://www.reddit.com/r/', ''), 'http://reddit.com/r/', ''), 'r/', ''), '/'))"
)


def _assert_no_conflicts(sql: str, description: str) -> None:
    count = op.get_bind().execute(sa.text(sql)).scalar_one()
    if count:
        raise RuntimeError(
            f"Migration 0002 aborted: {description} conflicts were found. "
            "No automatic row deletion or merging was attempted."
        )


def upgrade() -> None:
    _assert_no_conflicts(
        f"""
        SELECT COUNT(*) FROM (
            SELECT guild_id, {_NORMALIZED_SUBREDDIT}
            FROM reddit_feeds
            GROUP BY guild_id, {_NORMALIZED_SUBREDDIT}
            HAVING COUNT(*) > 1
        )
        """,
        "duplicate Reddit feed keys",
    )
    _assert_no_conflicts(
        f"""
        SELECT COUNT(*) FROM (
            SELECT guild_id, {_NORMALIZED_SUBREDDIT}, post_id
            FROM reddit_deliveries
            GROUP BY guild_id, {_NORMALIZED_SUBREDDIT}, post_id
            HAVING COUNT(*) > 1
        )
        """,
        "duplicate Reddit delivery keys",
    )
    _assert_no_conflicts(
        """
        SELECT COUNT(*) FROM (
            SELECT guild_id, owner_id
            FROM temporary_voice_rooms
            GROUP BY guild_id, owner_id
            HAVING COUNT(*) > 1
        )
        """,
        "multiple temporary rooms for one owner",
    )
    _assert_no_conflicts(
        """
        SELECT COUNT(*)
        FROM poll_votes AS votes
        LEFT JOIN polls ON polls.id = votes.poll_id
        WHERE polls.id IS NULL
        """,
        "orphan poll votes",
    )

    with op.batch_alter_table("poll_votes", recreate="always") as batch:
        batch.create_foreign_key(
            "fk_poll_votes_poll_id_polls",
            "polls",
            ["poll_id"],
            ["id"],
            ondelete="CASCADE",
        )

    op.create_index(
        "uq_reddit_feed_guild_subreddit_norm",
        "reddit_feeds",
        ["guild_id", sa.text(_NORMALIZED_SUBREDDIT)],
        unique=True,
    )
    op.create_index(
        "uq_reddit_delivery_normalized",
        "reddit_deliveries",
        ["guild_id", sa.text(_NORMALIZED_SUBREDDIT), "post_id"],
        unique=True,
    )
    op.create_index(
        "uq_temporary_voice_room_owner",
        "temporary_voice_rooms",
        ["guild_id", "owner_id"],
        unique=True,
    )
    op.create_index(
        "ix_reminders_guild_user_due",
        "reminders",
        ["guild_id", "user_id", "remind_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_reminders_guild_user_due", table_name="reminders")
    op.drop_index("uq_temporary_voice_room_owner", table_name="temporary_voice_rooms")
    op.drop_index("uq_reddit_delivery_normalized", table_name="reddit_deliveries")
    op.drop_index("uq_reddit_feed_guild_subreddit_norm", table_name="reddit_feeds")
    with op.batch_alter_table("poll_votes", recreate="always") as batch:
        batch.drop_constraint("fk_poll_votes_poll_id_polls", type_="foreignkey")
