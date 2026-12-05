from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlmodel import SQLModel

from jersey.database import _matches_initial_schema, _migrate_connection


def test_empty_database_receives_initial_alembic_schema() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            _migrate_connection(connection)
        with engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
            assert "alembic_version" in tables
            assert set(SQLModel.metadata.tables).issubset(tables)
            assert _matches_initial_schema(connection)
    finally:
        engine.dispose()


def test_matching_legacy_schema_is_stamped_without_rewriting_data() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            SQLModel.metadata.create_all(connection)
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
                == "0001_initial"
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
