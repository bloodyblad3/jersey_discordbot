from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from discord import app_commands
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

import jersey.cogs.reminders


def test_reminder_time_parses_timezone_to_utc() -> None:
    due, local = jersey.cogs.reminders.parse_reminder_time(
        "2026-12-05 18:00",
        "Europe/Moscow",
        now=datetime(2026, 12, 4, 0, 0, tzinfo=UTC),
    )
    assert local == datetime(2026, 12, 5, 18, 0)
    assert due == datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    assert due.tzinfo is UTC


def test_yearly_reminder_moves_a_past_birthday_to_next_year() -> None:
    due, local = jersey.cogs.reminders.parse_reminder_time(
        "2026-05-10 09:30",
        "UTC",
        yearly=True,
        now=datetime(2026, 12, 4, 0, 0, tzinfo=UTC),
    )
    assert local == datetime(2027, 5, 10, 9, 30)
    assert due == datetime(2027, 5, 10, 9, 30, tzinfo=UTC)
    assert due.tzinfo is UTC


def test_reminder_rejects_invalid_date_and_timezone() -> None:
    with pytest.raises(ValueError):
        jersey.cogs.reminders.parse_reminder_time("not-a-date", "UTC")
    with pytest.raises(ValueError):
        jersey.cogs.reminders.parse_reminder_time("2026-12-05 18:00", "Mars/Olympus")


def test_yearly_reminder_handles_february_29() -> None:
    due, local = jersey.cogs.reminders.next_yearly_occurrence(
        datetime(2028, 2, 29, 12, 0),
        "UTC",
    )
    assert local == datetime(2029, 2, 28, 12, 0)
    assert due == datetime(2029, 2, 28, 12, 0, tzinfo=UTC)
    assert due.tzinfo is UTC


def test_reminder_group_exposes_create_list_and_cancel() -> None:
    group = next(
        command
        for command in jersey.cogs.reminders.RemindersCog.__cog_app_commands__
        if command.name == "remind"
    )
    assert isinstance(group, app_commands.Group)
    assert {command.name for command in group.commands} == {"create", "list", "cancel"}


def test_reminder_rejects_naive_comparison_datetime() -> None:
    with pytest.raises(ValueError, match="now"):
        jersey.cogs.reminders.parse_reminder_time(
            "2026-12-05 18:00",
            "UTC",
            now=datetime(2026, 12, 4, 0, 0),
        )


def test_next_yearly_occurrence_returns_timezone_aware_utc() -> None:
    due, _ = jersey.cogs.reminders.next_yearly_occurrence(
        datetime(2028, 2, 29, 12, 0),
        "Europe/Moscow",
    )
    assert due.tzinfo is UTC


def test_reminder_accepts_localized_date_only_with_nine_am_default() -> None:
    due, local = jersey.cogs.reminders.parse_reminder_time(
        "01.01.2027",
        "Europe/Moscow",
        now=datetime(2026, 12, 4, 0, 0, tzinfo=UTC),
    )
    assert local == datetime(2027, 1, 1, 9, 0)
    assert due == datetime(2027, 1, 1, 6, 0, tzinfo=UTC)


def test_reminder_accepts_localized_date_and_time() -> None:
    due, local = jersey.cogs.reminders.parse_reminder_time(
        "01.01.2027 18:45",
        "Europe/Moscow",
        now=datetime(2026, 12, 4, 0, 0, tzinfo=UTC),
    )
    assert local == datetime(2027, 1, 1, 18, 45)
    assert due == datetime(2027, 1, 1, 15, 45, tzinfo=UTC)


def test_reminder_accepts_iso_date_only_with_nine_am_default() -> None:
    due, local = jersey.cogs.reminders.parse_reminder_time(
        "2027-01-01",
        "UTC",
        now=datetime(2026, 12, 4, 0, 0, tzinfo=UTC),
    )
    assert local == datetime(2027, 1, 1, 9, 0)
    assert due == datetime(2027, 1, 1, 9, 0, tzinfo=UTC)


def test_reminder_design_uses_jersey_systems_branding() -> None:
    from pathlib import Path

    source = Path(jersey.cogs.reminders.__file__).read_text()
    assert "Jersey • Systems" in source
    assert "Твои напоминания" in source


@pytest.mark.asyncio
async def test_due_reminder_claims_are_atomic_across_workers(tmp_path) -> None:
    from jersey.cogs.reminders import _claim_due_reminder_ids
    from jersey.models import Reminder

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reminders.sqlite3'}")
    async with engine.begin() as connection:
        await connection.run_sync(cast(Any, Reminder).__table__.create)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(UTC)
    async with factory() as session:
        session.add_all(
            [
                Reminder(
                    guild_id=1,
                    channel_id=2,
                    user_id=index,
                    title=f"Reminder {index}",
                    remind_at=now - timedelta(seconds=1),
                    timezone="UTC",
                    local_datetime=now.isoformat(timespec="minutes"),
                )
                for index in range(3)
            ]
        )
        await session.commit()

    async def claim(worker: int) -> list[int]:
        async with factory() as session:
            return await _claim_due_reminder_ids(
                session,
                now=now,
                lease_token=f"worker-{worker}",
                lease_until=now + timedelta(minutes=5),
                batch_size=2,
            )

    try:
        batches = await asyncio.gather(claim(1), claim(2))
        claimed_ids = [reminder_id for batch in batches for reminder_id in batch]
        assert len(claimed_ids) == 3
        assert len(set(claimed_ids)) == 3
        assert await claim(3) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_expired_reminder_lease_can_be_reclaimed(tmp_path) -> None:
    from jersey.cogs.reminders import _claim_due_reminder_ids
    from jersey.models import Reminder

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reminders.sqlite3'}")
    async with engine.begin() as connection:
        await connection.run_sync(cast(Any, Reminder).__table__.create)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(UTC)
    async with factory() as session:
        session.add(
            Reminder(
                guild_id=1,
                channel_id=2,
                user_id=3,
                title="Recover me",
                remind_at=now - timedelta(seconds=1),
                timezone="UTC",
                local_datetime=now.isoformat(timespec="minutes"),
            )
        )
        await session.commit()

    try:
        async with factory() as session:
            first = await _claim_due_reminder_ids(
                session,
                now=now,
                lease_token="worker-before-crash",
                lease_until=now + timedelta(minutes=5),
            )
        async with factory() as session:
            reminder = (await session.exec(select(Reminder))).first()
            assert reminder is not None
            reminder.delivery_lease_until = now - timedelta(seconds=1)
            session.add(reminder)
            await session.commit()
        async with factory() as session:
            recovered = await _claim_due_reminder_ids(
                session,
                now=now,
                lease_token="worker-after-crash",
                lease_until=now + timedelta(minutes=5),
            )
        assert recovered == first
        async with factory() as session:
            reminder = (await session.exec(select(Reminder))).first()
            assert reminder is not None
            assert reminder.delivery_lease_token == "worker-after-crash"
            assert reminder.delivery_attempts == 2
    finally:
        await engine.dispose()
