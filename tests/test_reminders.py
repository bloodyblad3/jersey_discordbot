from __future__ import annotations

from datetime import UTC, datetime

import pytest
from discord import app_commands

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
