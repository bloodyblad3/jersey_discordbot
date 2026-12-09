from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from alembic import command
from alembic.config import Config
from sqlalchemy import CheckConstraint, Connection, UniqueConstraint, event, inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from jersey import models as _models  # noqa: F401
from jersey.config import PROJECT_ROOT, settings

engine = create_async_engine(settings.database_url, echo=False, pool_pre_ping=True)
async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


def _enable_sqlite_foreign_keys(dbapi_connection: object, _connection_record: object) -> None:
    if engine.dialect.name != "sqlite":
        return
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


event.listen(engine.sync_engine, "connect", _enable_sqlite_foreign_keys)


def _migration_config(connection: Connection) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


def _matches_initial_schema(connection: Connection) -> bool:
    """Return whether an unversioned database exactly matches the shipped baseline."""
    inspector = inspect(connection)
    actual_tables = set(inspector.get_table_names()) - {"alembic_version"}
    expected_tables = set(SQLModel.metadata.tables)
    legacy_reaction_table = "reaction_role_messages"
    if actual_tables - expected_tables not in (set(), {legacy_reaction_table}):
        return False
    if legacy_reaction_table in actual_tables:
        legacy_columns = {
            column["name"]: column for column in inspector.get_columns(legacy_reaction_table)
        }
        if set(legacy_columns) != {"id", "guild_id", "message_id", "channel_id", "emoji_role_map"}:
            return False
        if connection.execute(text("SELECT COUNT(*) FROM reaction_role_messages")).scalar_one():
            return False
    optional_new_tables = {
        "game_news_sources",
        "game_news_deliveries",
        "game_news_scheduler_state",
        "planner_items",
        "guild_channel_configs",
    }
    missing_tables = expected_tables - actual_tables
    if missing_tables - optional_new_tables:
        return False

    for table in SQLModel.metadata.sorted_tables:
        if table.name in missing_tables:
            # New additive features are created by their own forward Alembic revision.
            continue
        actual_columns = {column["name"]: column for column in inspector.get_columns(table.name)}
        expected_column_names = set(table.columns.keys())
        actual_column_names = set(actual_columns)
        additive_columns = (
            {
                "delivery_lease_token",
                "delivery_lease_until",
                "next_attempt_at",
                "delivery_attempts",
                "delivery_failed",
            }
            if table.name == "reminders"
            else {"enabled", "filter_categories_json"}
            if table.name == "reddit_feeds"
            else {"channel_delivered", "dm_delivered"}
            if table.name == "planner_items"
            else {"delivery_status", "pinned", "role_notified"}
            if table.name == "game_news_deliveries"
            else {"audit_log_channel_id"}
            if table.name == "guild_channel_configs"
            else set()
        )
        if actual_column_names not in (
            expected_column_names,
            expected_column_names - additive_columns,
        ):
            return False

        for expected in table.columns:
            if expected.name not in actual_columns:
                continue
            actual = actual_columns[expected.name]
            expected_type = expected.type.compile(dialect=connection.dialect).upper()
            actual_type = actual["type"].compile(dialect=connection.dialect).upper()
            if expected_type != actual_type:
                return False
            if bool(actual["nullable"]) != bool(expected.nullable):
                return False
            default_arg = (
                getattr(expected.server_default, "arg", None)
                if expected.server_default is not None
                else None
            )
            expected_default = str(default_arg) if default_arg is not None else None
            actual_default = actual.get("default")
            if expected_default is not None:
                if actual_default is None:
                    return False
                actual_default_value = str(actual_default).strip("()").strip("'").strip('"')
                expected_default_value = expected_default.strip("()").strip("'").strip('"')
                if actual_default_value != expected_default_value:
                    return False
            elif actual_default is not None:
                return False

        expected_pk = tuple(column.name for column in table.primary_key.columns)
        actual_pk = tuple(inspector.get_pk_constraint(table.name).get("constrained_columns") or ())
        if actual_pk != expected_pk:
            return False

        expected_indexes = {
            (tuple(column.name for column in index.columns), bool(index.unique))
            for index in table.indexes
            if not (
                additive_columns
                and any(column.name in additive_columns for column in index.columns)
            )
        }
        expected_indexes.update(
            (
                tuple(column.name for column in constraint.columns),
                True,
            )
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        )
        actual_indexes = {
            (tuple(index.get("column_names") or ()), bool(index.get("unique")))
            for index in inspector.get_indexes(table.name)
        }
        actual_indexes.update(
            (tuple(item.get("column_names") or ()), True)
            for item in inspector.get_unique_constraints(table.name)
        )
        if expected_indexes != actual_indexes:
            return False

        expected_fks = {
            (
                tuple(column.name for column in fk.columns),
                fk.referred_table,
                tuple(element.column.name for element in fk.elements),
            )
            for fk in table.foreign_key_constraints
        }
        actual_fks = {
            (
                tuple(fk.get("constrained_columns") or ()),
                fk.get("referred_table"),
                tuple(fk.get("referred_columns") or ()),
            )
            for fk in inspector.get_foreign_keys(table.name)
        }
        if expected_fks != actual_fks:
            return False

        expected_checks = {
            str(constraint.sqltext).strip()
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
        }
        actual_checks = {
            str(constraint.get("sqltext", "")).strip()
            for constraint in inspector.get_check_constraints(table.name)
        }
        if expected_checks != actual_checks:
            return False

    return True


def _migrate_connection(connection: Connection) -> None:
    """Upgrade an empty/versioned DB or stamp a verified pre-Alembic baseline."""
    config = _migration_config(connection)
    tables = set(inspect(connection).get_table_names())

    if "alembic_version" in tables:
        versions = (
            connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
        )
        if len(versions) > 1:
            raise RuntimeError(
                "Database has multiple Alembic heads; manual reconciliation is required."
            )
        if versions:
            command.upgrade(config, "head")
            return

    application_tables = tables - {"alembic_version", "sqlite_sequence"}
    if not application_tables:
        command.upgrade(config, "head")
        return
    if not _matches_initial_schema(connection):
        raise RuntimeError(
            "Database schema is not a recognized Jersey baseline. "
            "No migration was applied; take a backup and reconcile the schema first."
        )
    command.stamp(config, "0001_initial")
    command.upgrade(config, "head")


async def init_db() -> None:
    """Run Alembic migrations; never mutate an unrecognized legacy schema."""
    async with engine.begin() as connection:
        await connection.run_sync(_migrate_connection)
    if engine.dialect.name == "sqlite" and engine.url.database not in (None, ":memory:"):
        async with engine.connect() as connection:
            result = await connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            journal_mode = str(result.scalar_one()).lower()
            await connection.commit()
        if journal_mode != "wal":
            raise RuntimeError(f"Could not enable SQLite WAL mode (got {journal_mode!r}).")


@asynccontextmanager
async def get_session() -> AsyncIterator[AsyncSession]:
    async with async_session_factory() as session:
        yield session


async def close_db() -> None:
    await engine.dispose()
