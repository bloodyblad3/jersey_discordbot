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


def test_reminder_exposes_only_one_root_slash_command() -> None:
    commands = jersey.cogs.reminders.RemindersCog.__cog_app_commands__
    assert [command.name for command in commands] == ["remind"]
    assert isinstance(commands[0], app_commands.Command)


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


def test_planner_delivery_defaults_to_dm_and_uses_fixed_channel() -> None:
    from jersey.cogs.reminders import PlannerDeliverySelect, PlannerSetupView

    view = PlannerSetupView(None, 100, "reminder", "Test", "20m", "", "UTC", None)  # type: ignore[arg-type]
    assert view.delivery_mode == "dm"
    delivery = next(child for child in view.children if isinstance(child, PlannerDeliverySelect))
    assert [option.value for option in delivery.options] == ["dm", "channel", "both"]
    assert not hasattr(view, "channel_select")
    assert view.advance_select.min_values == 0
    assert all(not option.default for option in view.advance_select.options)
    assert view.advance_notice_seconds == 0
    assert view.repeat_select.row == 0
    assert view.advance_select.row == 1
    assert delivery.row == 2

    view.delivery_mode = "channel"
    assert "#напоминания" in (view.build_embed(preview=False).description or "")


@pytest.mark.asyncio
async def test_planner_channel_uses_persisted_discord_id(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    from jersey.cogs.reminders import is_reminders_channel
    from jersey.models import GuildChannelConfig

    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(cast(Any, GuildChannelConfig).__table__.create)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        session.add(
            GuildChannelConfig(
                guild_id=100,
                reminders_channel_id=200,
                polls_channel_id=300,
            )
        )
        await session.commit()

    @asynccontextmanager
    async def session_scope():
        async with factory() as session:
            yield session

    monkeypatch.setattr(jersey.cogs.reminders, "get_session", session_scope)
    assert await is_reminders_channel(100, 200)
    assert not await is_reminders_channel(100, 201)
    assert not await is_reminders_channel(101, 200)
    assert not await is_reminders_channel(None, 200)
    await engine.dispose()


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


def test_planner_parser_supports_notes_and_relative_timers() -> None:
    from jersey.cogs.reminders import parse_planner_schedule

    assert parse_planner_schedule("", "UTC", "note", "none") == (None, None)
    due, local = parse_planner_schedule("in 20m", "UTC", "timer", "none")
    assert due is not None and due.tzinfo is UTC
    assert local is not None and local.tzinfo is None
    with pytest.raises(ValueError):
        parse_planner_schedule("in 0m", "UTC", "timer", "none")
    with pytest.raises(ValueError):
        parse_planner_schedule("", "UTC", "note", "daily")


@pytest.mark.parametrize(
    ("recurrence", "expected"),
    [
        ("daily", datetime(2027, 1, 2, 9, 0)),
        ("weekly", datetime(2027, 1, 8, 9, 0)),
        ("monthly", datetime(2027, 2, 1, 9, 0)),
        ("yearly", datetime(2028, 1, 1, 9, 0)),
    ],
)
def test_planner_recurrence_keeps_local_wall_time(recurrence, expected) -> None:
    from jersey.cogs.reminders import next_planner_occurrence

    due, local = next_planner_occurrence(
        datetime(2027, 1, 1, 9, 0),
        "UTC",
        recurrence,
    )
    assert local == expected
    assert due == expected.replace(tzinfo=UTC)


@pytest.mark.asyncio
async def test_planner_due_claims_are_atomic_and_retryable(tmp_path) -> None:
    from jersey.cogs.reminders import _claim_due_planner_ids
    from jersey.models import PlannerItem

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'planner.sqlite3'}")
    async with engine.begin() as connection:
        await connection.run_sync(cast(Any, PlannerItem).__table__.create)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(UTC)
    async with factory() as session:
        session.add_all(
            [
                PlannerItem(
                    guild_id=1,
                    channel_id=2,
                    user_id=index,
                    kind="reminder",
                    title=f"Planner {index}",
                    scheduled_at=now - timedelta(seconds=1),
                    timezone="UTC",
                    local_datetime=now.isoformat(timespec="minutes"),
                )
                for index in range(3)
            ]
        )
        await session.commit()

    async def claim(worker: int) -> list[int]:
        async with factory() as session:
            return await _claim_due_planner_ids(
                session,
                now=now,
                lease_token=f"planner-{worker}",
                lease_until=now + timedelta(minutes=5),
                batch_size=2,
            )

    try:
        batches = await asyncio.gather(claim(1), claim(2))
        claimed = [item_id for batch in batches for item_id in batch]
        assert len(claimed) == 3
        assert len(set(claimed)) == 3
        assert await claim(3) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_planner_advance_notification_is_claimed_before_main_due(tmp_path) -> None:
    from jersey.cogs.reminders import _claim_due_planner_ids
    from jersey.models import PlannerItem

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'planner-advance.sqlite3'}")
    async with engine.begin() as connection:
        await connection.run_sync(cast(Any, PlannerItem).__table__.create)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(UTC)
    async with factory() as session:
        item = PlannerItem(
            guild_id=1,
            channel_id=2,
            user_id=3,
            kind="reminder",
            title="Advance notice",
            scheduled_at=now + timedelta(hours=1),
            advance_at=now - timedelta(seconds=1),
            advance_sent=False,
            timezone="UTC",
            local_datetime=(now + timedelta(hours=1)).isoformat(timespec="minutes"),
        )
        session.add(item)
        await session.commit()
        item_id = item.id

    try:
        async with factory() as session:
            claimed = await _claim_due_planner_ids(
                session,
                now=now,
                lease_token="advance-worker",
                lease_until=now + timedelta(minutes=5),
            )
        assert claimed == [item_id]
    finally:
        await engine.dispose()


def test_planner_modal_respects_discord_five_component_limit() -> None:
    from jersey.cogs.reminders import PlannerItemModal

    modal = PlannerItemModal(None, "reminder", "Europe/Moscow")  # type: ignore[arg-type]
    assert len(modal.children) == 3


def test_monthly_planner_recurrence_preserves_original_day_after_short_month() -> None:
    from jersey.cogs.reminders import next_planner_occurrence

    first_due, february = next_planner_occurrence(
        datetime(2027, 1, 31, 9, 0), "UTC", "monthly", anchor_day=31
    )
    assert february == datetime(2027, 2, 28, 9, 0)
    second_due, march = next_planner_occurrence(february, "UTC", "monthly", anchor_day=31)
    assert march == datetime(2027, 3, 31, 9, 0)
    assert first_due == february.replace(tzinfo=UTC)
    assert second_due == march.replace(tzinfo=UTC)


def test_yearly_planner_recurrence_preserves_leap_day_anchor() -> None:
    from jersey.cogs.reminders import next_planner_occurrence

    due, next_local = next_planner_occurrence(
        datetime(2028, 2, 29, 9, 0), "UTC", "yearly", anchor_day=29
    )
    assert next_local == datetime(2029, 2, 28, 9, 0)
    due_again, following = next_planner_occurrence(next_local, "UTC", "yearly", anchor_day=29)
    assert following == datetime(2030, 2, 28, 9, 0)
    assert due == next_local.replace(tzinfo=UTC)
    assert due_again == following.replace(tzinfo=UTC)


def test_planner_anchor_day_preserves_a_past_leap_day_input() -> None:
    from jersey.cogs.reminders import _planner_anchor_day

    assert _planner_anchor_day("29.02.2020 09:00", datetime(2027, 2, 28, 9, 0)) == 29


def test_planner_panel_has_kind_selector_and_two_actions() -> None:
    from jersey.cogs.reminders import PlannerPanelView

    view = PlannerPanelView(None, 100)  # type: ignore[arg-type]
    assert view.timeout == 300
    assert len(view.children) == 4
    selector = next(
        child
        for child in view.children
        if isinstance(child, jersey.cogs.reminders.discord.ui.Select)
    )
    assert {option.value for option in selector.options} == {
        "note",
        "timer",
        "reminder",
    }


def test_planner_accepts_quick_durations_and_russian_relative_words() -> None:
    from jersey.cogs.reminders import parse_planner_schedule

    due_hours, local_hours = parse_planner_schedule(
        "через 3 часа", "Europe/Moscow", "reminder", "interval"
    )
    due_minutes, local_minutes = parse_planner_schedule("in 20m", "Europe/Moscow", "timer", "none")
    due_one_hour, local_one_hour = parse_planner_schedule(
        "через час", "Europe/Moscow", "timer", "none"
    )
    assert due_hours is not None and local_hours is not None
    assert due_minutes is not None and local_minutes is not None
    assert due_one_hour is not None and local_one_hour is not None
    assert abs((due_hours - datetime.now(UTC)).total_seconds() - 10800) < 3
    assert abs((due_minutes - datetime.now(UTC)).total_seconds() - 1200) < 3
    assert abs((due_one_hour - datetime.now(UTC)).total_seconds() - 3600) < 3


def test_planner_repeat_parser_supports_custom_intervals_and_calendar_repeats() -> None:
    from jersey.cogs.reminders import parse_planner_repeat

    assert parse_planner_repeat("3h") == ("interval", 10800)
    assert parse_planner_repeat("через 20 минут") == ("interval", 1200)
    assert parse_planner_repeat("daily") == ("daily", None)
    assert parse_planner_repeat("none") == ("none", None)
    with pytest.raises(ValueError):
        parse_planner_repeat("whenever")


def test_planner_timezone_is_a_select_not_a_modal_text_field() -> None:
    from jersey.cogs.reminders import PLANNER_TIMEZONES, PlannerItemModal, PlannerPanelView

    panel = PlannerPanelView(None, 100)  # type: ignore[arg-type]
    timezone_select = next(
        child
        for child in panel.children
        if isinstance(child, jersey.cogs.reminders.discord.ui.Select)
        and child.placeholder == "Часовой пояс"
    )
    assert len(timezone_select.options) == 25
    assert any(option.value == "Europe/Moscow" for option in timezone_select.options)
    assert len(PLANNER_TIMEZONES) == 25
    modal = PlannerItemModal(None, "reminder", "Europe/Moscow")  # type: ignore[arg-type]
    text_inputs = [
        child
        for child in modal.children
        if isinstance(child, jersey.cogs.reminders.discord.ui.TextInput)
    ]
    assert len(text_inputs) == 3
    assert [item.max_length for item in text_inputs] == [180, 50, 1000]
    assert [item.required for item in text_inputs] == [True, True, False]
    assert text_inputs[1].placeholder == (
        "завтра 09:00 / 11.12.2026 20:00 / через час"
    )


def test_planner_uses_distinct_setup_views_and_kind_specific_controls() -> None:
    from jersey.cogs.reminders import (
        EventSetupView,
        ReminderSetupView,
        TimerSetupView,
    )

    reminder = ReminderSetupView(None, 100, "Reminder", "через час", "", "UTC", None)  # type: ignore[arg-type]
    timer = TimerSetupView(None, 100, "Timer", "20m", "", "UTC", None)  # type: ignore[arg-type]
    event = EventSetupView(None, 100, "Event", "11.12.2026 20:00", "", "UTC", None)  # type: ignore[arg-type]

    assert reminder.kind == "reminder"
    assert timer.kind == "timer"
    assert event.kind == "event"
    assert any(getattr(child, "placeholder", "") == "Повторять" for child in reminder.children)
    timer_repeat = next(
        child for child in timer.children if getattr(child, "placeholder", "") == "После сигнала"
    )
    timer_select = cast(jersey.cogs.reminders.discord.ui.Select, timer_repeat)
    assert [option.value for option in timer_select.options] == ["none", "timer"]
    assert not any(getattr(child, "placeholder", "") == "Повтор" for child in event.children)
    assert not any(getattr(child, "placeholder", "") == "Часовой пояс" for child in timer.children)


def test_planner_note_has_its_own_setup_view() -> None:
    from jersey.cogs.reminders import NoteSetupView

    view = NoteSetupView(None, 100, 1, 2, "Title", "Body", "UTC")  # type: ignore[arg-type]
    labels = {
        child.label
        for child in view.children
        if isinstance(child, jersey.cogs.reminders.discord.ui.Button)
    }
    assert {"👁️ Предпросмотр", "📝 Сохранить заметку"} <= labels


def test_planner_manager_exposes_edit_toggle_and_delete_actions() -> None:
    from jersey.cogs.reminders import PlannerManagerView
    from jersey.models import PlannerItem

    item = PlannerItem(
        id=7,
        guild_id=1,
        channel_id=2,
        user_id=100,
        kind="reminder",
        title="Game reset",
        scheduled_at=datetime.now(UTC) + timedelta(hours=3),
        timezone="Europe/Moscow",
        recurrence="interval",
        interval_seconds=10800,
    )
    view = PlannerManagerView(None, 100, [item])  # type: ignore[arg-type]
    labels = {
        child.label
        for child in view.children
        if isinstance(child, jersey.cogs.reminders.discord.ui.Button)
    }
    assert {"✏️ Изменить", "⏯️ Включить / выключить", "🗑️ Удалить"} <= labels
    timer = PlannerItem(
        id=8,
        guild_id=1,
        channel_id=2,
        user_id=100,
        kind="timer",
        title="Tea",
        scheduled_at=datetime.now(UTC) + timedelta(minutes=10),
        timezone="UTC",
        recurrence="none",
        interval_seconds=600,
    )
    timer_view = PlannerManagerView(None, 100, [timer])  # type: ignore[arg-type]
    timer_labels = {
        child.label
        for child in timer_view.children
        if isinstance(child, jersey.cogs.reminders.discord.ui.Button)
    }
    assert {"⏹️ Остановить таймер", "🔄 Перезапустить таймер"} <= timer_labels


def test_custom_planner_interval_skips_missed_notifications_without_drift() -> None:
    from jersey.cogs.reminders import next_planner_interval_occurrence

    first_due = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
    due, local = next_planner_interval_occurrence(
        first_due,
        3 * 60 * 60,
        "Europe/Moscow",
        now=first_due + timedelta(hours=7, minutes=20),
    )
    assert due == first_due + timedelta(hours=9)
    assert local == datetime(2027, 1, 1, 21, 0)


def test_timer_is_a_countdown_with_optional_auto_restart() -> None:
    from jersey.cogs.reminders import (
        next_timer_countdown,
        parse_planner_repeat,
        parse_planner_schedule,
    )

    recurrence, interval = parse_planner_repeat("timer")
    due, local = parse_planner_schedule("20m", "UTC", "timer", recurrence)
    assert recurrence == "timer"
    assert interval is None
    assert due is not None and local is not None

    now = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
    next_due, next_local = next_timer_countdown(600, "Europe/Moscow", now=now)
    assert next_due == now + timedelta(minutes=10)
    assert next_local == datetime(2027, 1, 1, 12, 10)

    with pytest.raises(ValueError, match="positive"):
        next_timer_countdown(0, "UTC", now=now)

    from jersey.cogs.reminders import _planner_timer_duration
    from jersey.models import PlannerItem

    legacy_timer = PlannerItem(
        guild_id=1,
        channel_id=2,
        user_id=100,
        kind="timer",
        title="Legacy",
        created_at=now,
        scheduled_at=now + timedelta(minutes=5),
    )
    assert _planner_timer_duration(legacy_timer) == 300


def test_planner_preview_uses_a_separate_action_view() -> None:
    from jersey.cogs.reminders import PlannerPreviewView, ReminderSetupView

    setup = ReminderSetupView(None, 100, "Test", "через час", "", "UTC", None)  # type: ignore[arg-type]
    preview = PlannerPreviewView(setup)
    labels = {
        child.label
        for child in preview.children
        if isinstance(child, jersey.cogs.reminders.discord.ui.Button)
    }
    assert labels == {"← Назад к настройкам", "✅ Сохранить / запланировать"}


def test_planner_item_select_tracks_the_current_selection_and_back_navigation() -> None:
    from jersey.cogs.reminders import PlannerManagerView, PlannerPanelView
    from jersey.models import PlannerItem

    root = PlannerPanelView(None, 100)  # type: ignore[arg-type]
    first = PlannerItem(
        id=10,
        guild_id=1,
        channel_id=2,
        user_id=100,
        kind="timer",
        title="Timer",
        scheduled_at=datetime.now(UTC) + timedelta(minutes=5),
        timezone="UTC",
        interval_seconds=300,
    )
    second = PlannerItem(
        id=11,
        guild_id=1,
        channel_id=2,
        user_id=100,
        kind="reminder",
        title="Reminder",
        scheduled_at=datetime.now(UTC) + timedelta(hours=1),
        timezone="UTC",
    )
    view = PlannerManagerView(None, 100, [first, second], back_view=root)  # type: ignore[arg-type]
    assert view.selected_item_id == 10
    view.item_select.sync_selection(11)
    assert [option.default for option in view.item_select.options] == [False, True]
    assert view.back_view is root
    labels = {
        child.label
        for child in view.children
        if isinstance(child, jersey.cogs.reminders.discord.ui.Button)
    }
    assert "← Назад к планировщику" in labels


def test_planner_creation_modal_keeps_root_panel_for_return_navigation() -> None:
    from jersey.cogs.reminders import PlannerItemModal, PlannerPanelView

    root = PlannerPanelView(None, 100)  # type: ignore[arg-type]
    modal = PlannerItemModal(None, "reminder", "UTC", root)  # type: ignore[arg-type]
    assert modal.back_view is root


@pytest.mark.asyncio
async def test_planner_delivery_targets_are_persisted_independently(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import asynccontextmanager

    from jersey.cogs.reminders import RemindersCog
    from jersey.models import PlannerItem

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'planner-delivery.sqlite3'}")
    async with engine.begin() as connection:
        await connection.run_sync(cast(Any, PlannerItem).__table__.create)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        item = PlannerItem(
            guild_id=10,
            channel_id=20,
            user_id=30,
            title="Delivery test",
            delivery_mode="both",
            kind="reminder",
            scheduled_at=datetime.now(UTC) - timedelta(seconds=1),
            timezone="UTC",
            status="active",
            delivery_lease_token="lease-1",
            delivery_lease_until=datetime.now(UTC) + timedelta(minutes=5),
        )
        session.add(item)
        await session.commit()
        await session.refresh(item)
        item_id = item.id
    assert item_id is not None

    @asynccontextmanager
    async def session_scope():
        async with factory() as session:
            yield session

    monkeypatch.setattr(jersey.cogs.reminders, "get_session", session_scope)
    cog = RemindersCog(None)  # type: ignore[arg-type]
    try:
        assert await cog._mark_planner_delivery(item_id, "lease-1", "channel")
        async with factory() as session:
            saved = await session.get(PlannerItem, item_id)
            assert saved is not None
            assert saved.channel_delivered is True
            assert saved.dm_delivered is False

        assert await cog._mark_planner_delivery(item_id, "lease-1", "dm")
        async with factory() as session:
            saved = await session.get(PlannerItem, item_id)
            assert saved is not None
            assert saved.channel_delivered is True
            assert saved.dm_delivered is True

        assert not await cog._mark_planner_delivery(item_id, "expired-lease", "dm")
    finally:
        await engine.dispose()


def test_planner_delivery_embed_formats_reminder_and_timer_titles_and_body() -> None:
    from jersey.cogs.reminders import _planner_delivery_embed

    reminder = _planner_delivery_embed(
        "dev_jersey", "Ежедневный сброс", "Первая строка\nВторая строка", "reminder"
    )
    assert reminder.title == "Напоминание • dev\\_jersey • Ежедневный сброс"
    assert reminder.description == "Первая строка\nВторая строка"
    assert reminder.footer.text == "Jersey • Systems"

    timer = _planner_delivery_embed("dev_jersey", "Чай", "", "timer")
    assert timer.title == "Таймер • dev\\_jersey • Чай"
    assert timer.description is None
