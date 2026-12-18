from __future__ import annotations

import io
import logging

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel

from jersey.database import _matches_initial_schema, _migrate_connection, _migration_config


def _create_legacy_baseline(connection) -> None:
    command.upgrade(_migration_config(connection), "0001_initial")
    connection.execute(text("DROP TABLE alembic_version"))


def test_empty_database_receives_initial_alembic_schema() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            _migrate_connection(connection)
        with engine.connect() as connection:
            connection.execute(text("PRAGMA foreign_keys=ON"))
            tables = set(inspect(connection).get_table_names())
            assert "alembic_version" in tables
            assert set(SQLModel.metadata.tables).issubset(tables)
            assert "reaction_role_messages" not in tables
            assert {
                fk["referred_table"] for fk in inspect(connection).get_foreign_keys("poll_votes")
            } == {"polls"}
            index_names = {
                row[0]
                for row in connection.execute(
                    text("SELECT name FROM sqlite_master WHERE type='index'")
                )
            }
            assert "uq_reddit_feed_guild_subreddit_norm" in index_names
            assert "uq_reddit_delivery_normalized" in index_names
            assert "uq_temporary_voice_room_owner" in index_names
            assert "ix_reminders_guild_user_due" in index_names
            plan = connection.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT * FROM reminders "
                    "WHERE guild_id=1 AND user_id=2 ORDER BY remind_at LIMIT 20"
                )
            ).all()
            assert any("ix_reminders_guild_user_due" in str(row[3]) for row in plan)
            with pytest.raises(IntegrityError):
                with connection.begin_nested():
                    connection.execute(
                        text(
                            "INSERT INTO reddit_feeds "
                            "(guild_id, subreddit, channel_id, allowed_flairs_json, created_at) "
                            "VALUES (7, 'Example', 10, '[]', '2026-01-01 00:00:00')"
                        )
                    )
                    connection.execute(
                        text(
                            "INSERT INTO reddit_feeds "
                            "(guild_id, subreddit, channel_id, allowed_flairs_json, created_at) "
                            "VALUES (7, 'https://www.reddit.com/r/example/', 11, '[]', "
                            "'2026-01-01 00:00:00')"
                        )
                    )
            with pytest.raises(IntegrityError):
                with connection.begin_nested():
                    connection.execute(
                        text(
                            "INSERT INTO temporary_voice_rooms "
                            "(channel_id, guild_id, owner_id, created_at) "
                            "VALUES (101, 7, 9, '2026-01-01 00:00:00')"
                        )
                    )
                    connection.execute(
                        text(
                            "INSERT INTO temporary_voice_rooms "
                            "(channel_id, guild_id, owner_id, created_at) "
                            "VALUES (102, 7, 9, '2026-01-01 00:00:00')"
                        )
                    )
            connection.execute(
                text(
                    "INSERT INTO polls "
                    "(guild_id, channel_id, creator_id, title, options_json, "
                    "allow_multiple, is_closed, created_at) "
                    "VALUES (1, 2, 3, 'question', '[\"a\", \"b\"]', 0, 0, "
                    "'2026-01-01 00:00:00')"
                )
            )
            poll_id = connection.execute(text("SELECT id FROM polls")).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO poll_votes (poll_id, user_id, choices_json) "
                    "VALUES (:poll_id, 4, '[0]')"
                ),
                {"poll_id": poll_id},
            )
            connection.execute(text("DELETE FROM polls WHERE id=:poll_id"), {"poll_id": poll_id})
            assert connection.execute(text("SELECT COUNT(*) FROM poll_votes")).scalar_one() == 0
    finally:
        engine.dispose()


def test_matching_legacy_schema_is_stamped_without_rewriting_data() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            _create_legacy_baseline(connection)
            assert _matches_initial_schema(connection)
            connection.execute(
                text(
                    "INSERT INTO game_role_panels "
                    "(guild_id, channel_id, message_id, roles_json) "
                    "VALUES (10, 20, 30, '[123, 456]')"
                )
            )
            _migrate_connection(connection)
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT guild_id, message_id, roles_json FROM game_role_panels")
            ).one()
            assert tuple(row) == (10, 30, "[123, 456]")
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0014_audit_log_channel"
            )
    finally:
        engine.dispose()


def test_empty_legacy_reaction_role_table_is_removed_by_migration() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            _create_legacy_baseline(connection)
            assert _matches_initial_schema(connection)
            _migrate_connection(connection)
            assert "reaction_role_messages" not in inspect(connection).get_table_names()
    finally:
        engine.dispose()


def test_nonempty_legacy_reaction_role_table_blocks_baseline_stamp() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            _create_legacy_baseline(connection)
            connection.execute(text("INSERT INTO reaction_role_messages VALUES (1, 2, 3, 4, '{}')"))
            with pytest.raises(RuntimeError, match="not a recognized Jersey baseline"):
                _migrate_connection(connection)
            assert (
                connection.execute(text("SELECT COUNT(*) FROM reaction_role_messages")).scalar_one()
                == 1
            )
    finally:
        engine.dispose()


def test_unrecognized_legacy_schema_fails_closed_and_preserves_rows() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE reminders (id INTEGER PRIMARY KEY, title TEXT)"))
            connection.execute(text("INSERT INTO reminders (title) VALUES ('keep me')"))
            with pytest.raises(RuntimeError, match="not a recognized Jersey baseline"):
                _migrate_connection(connection)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT title FROM reminders")).scalar_one() == "keep me"
            assert "alembic_version" not in inspect(connection).get_table_names()
    finally:
        engine.dispose()


def test_integrity_migration_aborts_on_duplicate_normalized_feeds() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            _create_legacy_baseline(connection)
            connection.execute(
                text(
                    "INSERT INTO reddit_feeds "
                    "(guild_id, subreddit, channel_id, allowed_flairs_json, created_at) "
                    "VALUES (1, 'Example', 10, '[]', '2026-01-01 00:00:00')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO reddit_feeds "
                    "(guild_id, subreddit, channel_id, allowed_flairs_json, created_at) "
                    "VALUES (1, 'https://www.reddit.com/r/Example/', 11, '[]', '2026-01-01 00:00:00')"
                )
            )
        with pytest.raises(RuntimeError, match="duplicate Reddit feed keys"):
            with engine.begin() as connection:
                _migrate_connection(connection)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT COUNT(*) FROM reddit_feeds")).scalar_one() == 2
            assert "alembic_version" in inspect(connection).get_table_names()
            assert (
                connection.execute(text("SELECT COUNT(*) FROM alembic_version")).scalar_one() == 0
            )
        with pytest.raises(RuntimeError, match="duplicate Reddit feed keys"):
            with engine.begin() as connection:
                _migrate_connection(connection)
    finally:
        engine.dispose()


def test_embedded_migrations_preserve_application_logging() -> None:
    root_logger = logging.getLogger()
    original_level = root_logger.level
    original_handlers = root_logger.handlers[:]
    test_handler = logging.StreamHandler(io.StringIO())
    try:
        root_logger.handlers = [test_handler]
        root_logger.setLevel(logging.INFO)
        engine = create_engine("sqlite://")
        try:
            with engine.begin() as connection:
                _migrate_connection(connection)
        finally:
            engine.dispose()

        assert root_logger.level == logging.INFO
        assert root_logger.handlers == [test_handler]
    finally:
        root_logger.handlers = original_handlers
        root_logger.setLevel(original_level)


def test_current_schema_upgrade_adds_reminder_delivery_state_without_data_loss() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            command.upgrade(_migration_config(connection), "0003_remove_reaction_roles")
            connection.execute(
                text(
                    "INSERT INTO reminders "
                    "(guild_id, channel_id, user_id, title, remind_at, timezone, "
                    "local_datetime, repeat_yearly, created_at) "
                    "VALUES (1, 2, 3, 'keep reminder', '2027-01-01 09:00:00', "
                    "'UTC', '2027-01-01T09:00', 0, '2026-12-01 00:00:00')"
                )
            )
            _migrate_connection(connection)
        with engine.connect() as connection:
            reminder = connection.execute(
                text(
                    "SELECT title, delivery_attempts, delivery_failed, "
                    "delivery_lease_token, next_attempt_at FROM reminders"
                )
            ).one()
            assert tuple(reminder) == ("keep reminder", 0, 0, None, None)
            planner_columns = {
                column["name"] for column in inspect(connection).get_columns("planner_items")
            }
            delivery_columns = {
                column["name"] for column in inspect(connection).get_columns("game_news_deliveries")
            }
            assert {"channel_delivered", "dm_delivered"} <= planner_columns
            assert {"delivery_status", "pinned", "role_notified"} <= delivery_columns
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0014_audit_log_channel"
            )
    finally:
        engine.dispose()


def test_reddit_controls_migration_preserves_feeds_and_adds_safe_defaults() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            command.upgrade(_migration_config(connection), "0004_reminder_delivery")
            connection.execute(
                text(
                    "INSERT INTO reddit_feeds "
                    "(guild_id, subreddit, channel_id, allowed_flairs_json, created_at) "
                    "VALUES (9, 'WutheringWaves', 10, '[]', '2026-12-01 00:00:00')"
                )
            )
            _migrate_connection(connection)
        with engine.connect() as connection:
            feed = connection.execute(
                text(
                    "SELECT subreddit, channel_id, enabled, filter_categories_json "
                    "FROM reddit_feeds WHERE guild_id=9"
                )
            ).one()
            assert tuple(feed) == ("WutheringWaves", 10, 1, "null")
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0014_audit_log_channel"
            )
    finally:
        engine.dispose()


def test_partially_added_reminder_columns_are_not_mistaken_for_legacy_baseline() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            command.upgrade(_migration_config(connection), "0001_initial")
            connection.execute(text("DROP TABLE alembic_version"))
            connection.execute(
                text("ALTER TABLE reminders ADD COLUMN delivery_lease_token VARCHAR")
            )
            assert not _matches_initial_schema(connection)
    finally:
        engine.dispose()


def test_unknown_legacy_index_is_not_accepted_as_initial_schema() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            _create_legacy_baseline(connection)
            connection.execute(
                text("CREATE INDEX ix_unexpected_reminder_title ON reminders(title)")
            )
            assert not _matches_initial_schema(connection)
    finally:
        engine.dispose()


def test_post_baseline_migrations_can_downgrade_and_upgrade_again() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            config = _migration_config(connection)
            command.upgrade(config, "head")
            assert "planner_items" in inspect(connection).get_table_names()
            assert "game_news_deliveries" in inspect(connection).get_table_names()

            command.downgrade(config, "0001_initial")
            tables = set(inspect(connection).get_table_names())
            assert "reddit_feeds" in tables
            assert "planner_items" not in tables
            assert "game_news_deliveries" not in tables

            command.upgrade(config, "head")
            assert "planner_items" in inspect(connection).get_table_names()
            assert "game_news_deliveries" in inspect(connection).get_table_names()
    finally:
        engine.dispose()


def test_audit_channel_migration_preserves_existing_guild_settings() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            config = _migration_config(connection)
            command.upgrade(config, "0013_game_news_delivery_state")
            connection.execute(
                text(
                    "INSERT INTO guild_channel_configs "
                    "(guild_id, reminders_channel_id, polls_channel_id) "
                    "VALUES (7, 70, 71)"
                )
            )
            _migrate_connection(connection)
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT reminders_channel_id, polls_channel_id, audit_log_channel_id "
                    "FROM guild_channel_configs WHERE guild_id=7"
                )
            ).one()
            assert tuple(row) == (70, 71, None)
            assert (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0014_audit_log_channel"
            )
    finally:
        engine.dispose()
