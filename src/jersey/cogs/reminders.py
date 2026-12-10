from __future__ import annotations

import calendar
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlmodel import col, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from jersey.database import get_session
from jersey.models import GuildChannelConfig, PlannerItem, Reminder
from jersey.permissions import is_guild_admin
from jersey.services.tasks import cancel_loop, continue_loop_on_error
from jersey.utils.embeds import create_embed, send_embed

log = logging.getLogger(__name__)


def parse_reminder_time(
    value: str,
    timezone_name: str,
    *,
    yearly: bool = False,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Return an aware UTC schedule and local wall time.

    Accepted forms: YYYY-MM-DD HH:MM, DD.MM.YYYY HH:MM, YYYY-MM-DD,
    and DD.MM.YYYY. Date-only values default to 09:00 in the selected timezone.
    """
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(
            "Неизвестный часовой пояс. Используй IANA, например Europe/Moscow."
        ) from exc
    raw_value = value.strip()
    local: datetime | None = None
    date_only_formats = ("%Y-%m-%d", "%d.%m.%Y")
    date_time_formats = ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M")

    for date_format in date_time_formats:
        try:
            local = datetime.strptime(raw_value, date_format)
            break
        except ValueError:
            continue

    if local is None:
        for date_format in date_only_formats:
            try:
                local = datetime.strptime(raw_value, date_format).replace(
                    hour=9,
                    minute=0,
                )
                break
            except ValueError:
                continue

    if local is None:
        raise ValueError(
            "Дата должна быть в формате DD.MM.YYYY или YYYY-MM-DD; "
            "также можно указать время: DD.MM.YYYY HH:MM."
        )

    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Параметр now должен содержать часовой пояс.")
    current = current.astimezone(UTC)

    def to_utc(local_value: datetime) -> datetime:
        aware = local_value.replace(tzinfo=zone)
        utc_value = aware.astimezone(UTC)
        round_trip = utc_value.astimezone(zone).replace(tzinfo=None)
        if round_trip != local_value:
            raise ValueError("Это местное время не существует из-за перехода на летнее время.")
        return utc_value

    due = to_utc(local)
    if yearly:
        while due <= current:
            year = local.year + 1
            day = min(local.day, calendar.monthrange(year, local.month)[1])
            local = local.replace(year=year, day=day)
            due = to_utc(local)
    elif due <= current:
        raise ValueError("Укажи дату и время в будущем.")
    return due, local


def next_yearly_occurrence(local_value: datetime, timezone_name: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone_name)
    year = local_value.year + 1
    day = min(local_value.day, calendar.monthrange(year, local_value.month)[1])
    next_local = local_value.replace(year=year, day=day)
    aware = next_local.replace(tzinfo=zone)
    due = aware.astimezone(UTC)
    if due.astimezone(zone).replace(tzinfo=None) != next_local:
        raise ValueError("Это местное время не существует из-за перехода на летнее время.")
    return due, next_local


async def _claim_due_reminder_ids(
    session: AsyncSession,
    *,
    now: datetime,
    lease_token: str,
    lease_until: datetime,
    batch_size: int = 50,
) -> list[int]:
    """Atomically claim a bounded set of due reminders for one worker."""
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    await session.exec(
        update(Reminder)
        .where(
            col(Reminder.delivery_attempts) >= 8,
            (col(Reminder.delivery_lease_until).is_(None))
            | (col(Reminder.delivery_lease_until) <= now),
            col(Reminder.delivery_failed).is_(False),
        )
        .values(
            delivery_failed=True,
            delivery_lease_token=None,
            delivery_lease_until=None,
            next_attempt_at=None,
        )
    )
    due_ids = (
        select(col(Reminder.id))
        .where(
            col(Reminder.remind_at) <= now,
            (col(Reminder.next_attempt_at).is_(None)) | (col(Reminder.next_attempt_at) <= now),
            (col(Reminder.delivery_lease_until).is_(None))
            | (col(Reminder.delivery_lease_until) <= now),
            col(Reminder.delivery_attempts) < 8,
            col(Reminder.delivery_failed).is_(False),
        )
        .order_by(col(Reminder.remind_at))
        .limit(min(batch_size, 100))
    )
    statement = (
        update(Reminder)
        .where(
            col(Reminder.id).in_(due_ids),
            (col(Reminder.delivery_lease_until).is_(None))
            | (col(Reminder.delivery_lease_until) <= now),
            col(Reminder.delivery_failed).is_(False),
        )
        .values(
            delivery_lease_token=lease_token,
            delivery_lease_until=lease_until,
            delivery_attempts=col(Reminder.delivery_attempts) + 1,
        )
        .returning(col(Reminder.id))
    )
    result = await session.exec(statement)
    claimed_ids = [int(reminder_id) for reminder_id in result.scalars().all()]
    await session.commit()
    return claimed_ids


async def _claim_due_planner_ids(
    session: AsyncSession,
    *,
    now: datetime,
    lease_token: str,
    lease_until: datetime,
    batch_size: int = 50,
) -> list[int]:
    """Atomically lease due planner rows; expired leases can be reclaimed after restart."""
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    await session.exec(
        update(PlannerItem)
        .where(
            col(PlannerItem.status) == "active",
            col(PlannerItem.delivery_attempts) >= 8,
            (col(PlannerItem.delivery_lease_until).is_(None))
            | (col(PlannerItem.delivery_lease_until) <= now),
        )
        .values(
            status="failed",
            delivery_lease_token=None,
            delivery_lease_until=None,
            next_attempt_at=None,
        )
    )
    due_ids = (
        select(col(PlannerItem.id))
        .where(
            col(PlannerItem.status) == "active",
            col(PlannerItem.scheduled_at).is_not(None),
            (col(PlannerItem.scheduled_at) <= now)
            | (
                col(PlannerItem.advance_at).is_not(None)
                & (col(PlannerItem.advance_at) <= now)
                & col(PlannerItem.advance_sent).is_(False)
            ),
            (col(PlannerItem.next_attempt_at).is_(None))
            | (col(PlannerItem.next_attempt_at) <= now),
            (col(PlannerItem.delivery_lease_until).is_(None))
            | (col(PlannerItem.delivery_lease_until) <= now),
            col(PlannerItem.delivery_attempts) < 8,
        )
        .order_by(col(PlannerItem.scheduled_at))
        .limit(min(batch_size, 100))
    )
    result = await session.exec(
        update(PlannerItem)
        .where(
            col(PlannerItem.id).in_(due_ids),
            col(PlannerItem.status) == "active",
            (col(PlannerItem.delivery_lease_until).is_(None))
            | (col(PlannerItem.delivery_lease_until) <= now),
        )
        .values(
            delivery_lease_token=lease_token,
            delivery_lease_until=lease_until,
            delivery_attempts=col(PlannerItem.delivery_attempts) + 1,
        )
        .returning(col(PlannerItem.id))
    )
    claimed = [int(item_id) for item_id in result.scalars().all()]
    await session.commit()
    return claimed


def _planner_timestamp(value: datetime) -> int:
    """Format SQLite's naive datetime values as UTC timestamps."""
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return int(aware.timestamp())


def _parse_duration_seconds(value: str) -> int | None:
    """Accept compact and conversational relative durations, e.g. 3h or через 3 часа."""
    raw = value.strip().casefold()
    raw = {
        "через секунду": "1s",
        "через минуту": "1m",
        "через час": "1h",
        "через день": "1d",
        "через неделю": "7d",
    }.get(raw, raw)
    match = re.fullmatch(
        r"(?:(?:in|через)\s*)?(\d{1,6})\s*([a-zа-я]+)",
        raw,
    )
    if match is None:
        return None
    amount, unit = int(match.group(1)), match.group(2)
    units = {
        "s": 1,
        "sec": 1,
        "secs": 1,
        "second": 1,
        "seconds": 1,
        "сек": 1,
        "секунда": 1,
        "секунды": 1,
        "секунд": 1,
        "m": 60,
        "min": 60,
        "mins": 60,
        "minute": 60,
        "minutes": 60,
        "мин": 60,
        "минута": 60,
        "минуты": 60,
        "минут": 60,
        "h": 3600,
        "hr": 3600,
        "hrs": 3600,
        "hour": 3600,
        "hours": 3600,
        "ч": 3600,
        "час": 3600,
        "часа": 3600,
        "часов": 3600,
        "d": 86400,
        "day": 86400,
        "days": 86400,
        "д": 86400,
        "день": 86400,
        "дня": 86400,
        "дней": 86400,
    }
    multiplier = units.get(unit)
    if multiplier is None:
        return None
    seconds = amount * multiplier
    if not 1 <= seconds <= 365 * 86400:
        raise ValueError("Интервал должен быть от одной секунды до 365 дней.")
    return seconds


def parse_planner_repeat(value: str) -> tuple[str, int | None]:
    raw = value.strip().casefold()
    if raw in {"", "none", "нет", "никогда", "без повтора", "один раз"}:
        return "none", None
    if raw in {"timer", "auto", "автоперезапуск", "перезапускать таймер"}:
        return "timer", None
    frequencies = {
        "daily": "daily",
        "ежедневно": "daily",
        "каждый день": "daily",
        "weekly": "weekly",
        "еженедельно": "weekly",
        "каждую неделю": "weekly",
        "monthly": "monthly",
        "ежемесячно": "monthly",
        "каждый месяц": "monthly",
        "yearly": "yearly",
        "ежегодно": "yearly",
        "каждый год": "yearly",
    }
    if raw in frequencies:
        return frequencies[raw], None
    seconds = _parse_duration_seconds(raw)
    if seconds is not None:
        return "interval", seconds
    raise ValueError("Повтор: none, 3h, daily, weekly, monthly или yearly.")


def _format_interval(seconds: int | None) -> str:
    if seconds is None or seconds <= 0:
        return "none"
    for suffix, unit in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds % unit == 0:
            return f"{seconds // unit}{suffix}"
    return f"{seconds}s"


def parse_planner_schedule(
    value: str, timezone_name: str, kind: str, recurrence: str
) -> tuple[datetime | None, datetime | None]:
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Выбери корректный часовой пояс.") from exc
    if kind == "note":
        if value.strip() or recurrence != "none":
            raise ValueError("Для заметки не нужны дата и повтор.")
        return None, None
    if kind not in {"reminder", "timer", "event"}:
        raise ValueError("Неизвестный тип записи.")
    allowed_recurrences = (
        {"none", "timer"}
        if kind == "timer"
        else {"none", "daily", "weekly", "monthly", "yearly", "interval"}
    )
    if recurrence not in allowed_recurrences:
        raise ValueError(
            "Для таймера доступен только автоперезапуск; для напоминаний — календарный повтор."
        )
    raw = value.strip()
    seconds = _parse_duration_seconds(raw)
    if seconds is not None:
        due = datetime.now(UTC) + timedelta(seconds=seconds)
        return due, due.astimezone(zone).replace(tzinfo=None)
    if kind == "timer":
        raise ValueError("Для таймера укажи интервал, например 20m, 3h или 1d.")
    lowered = raw.casefold()
    if lowered.startswith(("завтра ", "tomorrow ")):
        clock = raw.split(maxsplit=1)[1]
        tomorrow = datetime.now(UTC).astimezone(zone).date() + timedelta(days=1)
        raw = f"{tomorrow:%d.%m.%Y} {clock}"
    elif lowered.startswith(("сегодня ", "today ")):
        clock = raw.split(maxsplit=1)[1]
        today = datetime.now(UTC).astimezone(zone).date()
        raw = f"{today:%d.%m.%Y} {clock}"
    return parse_reminder_time(raw, timezone_name, yearly=recurrence == "yearly")


def _planner_anchor_day(value: str, local: datetime | None) -> int | None:
    for date_format in ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value.strip(), date_format).day
        except ValueError:
            continue
    return local.day if local is not None else None


def next_timer_countdown(
    duration_seconds: int,
    timezone_name: str,
    *,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Start a fresh countdown from now; never catch up missed timer cycles."""
    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive")
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    due = current.astimezone(UTC) + timedelta(seconds=duration_seconds)
    local = due.astimezone(ZoneInfo(timezone_name)).replace(tzinfo=None)
    return due, local


def next_planner_interval_occurrence(
    scheduled_at: datetime,
    interval_seconds: int,
    timezone_name: str,
    *,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    due = (
        scheduled_at.replace(tzinfo=UTC)
        if scheduled_at.tzinfo is None
        else scheduled_at.astimezone(UTC)
    )
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    current = current.astimezone(UTC)
    missed = max(1, int((current - due).total_seconds() // interval_seconds) + 1)
    next_due = due + timedelta(seconds=interval_seconds * missed)
    next_local = next_due.astimezone(ZoneInfo(timezone_name)).replace(tzinfo=None)
    return next_due, next_local


def next_planner_occurrence(
    local_value: datetime,
    timezone_name: str,
    recurrence: str,
    anchor_day: int | None = None,
) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone_name)
    if recurrence == "daily":
        local = local_value + timedelta(days=1)
    elif recurrence == "weekly":
        local = local_value + timedelta(weeks=1)
    elif recurrence == "monthly":
        year = local_value.year + local_value.month // 12
        month = local_value.month % 12 + 1
        local = local_value.replace(
            year=year,
            month=month,
            day=min(anchor_day or local_value.day, calendar.monthrange(year, month)[1]),
        )
    elif recurrence == "yearly":
        year = local_value.year + 1
        local = local_value.replace(
            year=year,
            day=min(anchor_day or local_value.day, calendar.monthrange(year, local_value.month)[1]),
        )
    else:
        raise ValueError("Unknown calendar recurrence")
    due = local.replace(tzinfo=zone).astimezone(UTC)
    if due.astimezone(zone).replace(tzinfo=None) != local:
        raise ValueError("Следующее местное время не существует из-за перехода на летнее время.")
    return due, local


async def is_reminders_channel(guild_id: int | None, channel_id: int | None) -> bool:
    """Check the dedicated reminders channel using its persisted Discord ID."""
    if guild_id is None or channel_id is None:
        return False
    async with get_session() as session:
        config = await session.get(GuildChannelConfig, guild_id)
        return config is not None and config.reminders_channel_id == channel_id


PLANNER_TIMEZONES: tuple[tuple[str, str], ...] = (
    ("Europe/Moscow", "Москва"),
    ("UTC", "UTC"),
    ("Europe/London", "Лондон"),
    ("Europe/Berlin", "Берлин"),
    ("Europe/Paris", "Париж"),
    ("Europe/Kyiv", "Киев"),
    ("Europe/Istanbul", "Стамбул"),
    ("America/New_York", "Нью-Йорк"),
    ("America/Chicago", "Чикаго"),
    ("America/Denver", "Денвер"),
    ("America/Los_Angeles", "Лос-Анджелес"),
    ("America/Toronto", "Торонто"),
    ("America/Vancouver", "Ванкувер"),
    ("America/Sao_Paulo", "Сан-Паулу"),
    ("Asia/Dubai", "Дубай"),
    ("Asia/Kolkata", "Калькутта"),
    ("Asia/Almaty", "Алматы"),
    ("Asia/Bangkok", "Бангкок"),
    ("Asia/Singapore", "Сингапур"),
    ("Asia/Shanghai", "Шанхай"),
    ("Asia/Tokyo", "Токио"),
    ("Asia/Seoul", "Сеул"),
    ("Australia/Perth", "Перт"),
    ("Australia/Sydney", "Сидней"),
    ("Pacific/Auckland", "Окленд"),
)


class PlannerTimezoneSelect(discord.ui.Select):
    def __init__(
        self,
        view: Any,
        current_timezone: str = "Europe/Moscow",
    ) -> None:
        self.planner_view = view
        options = [
            discord.SelectOption(label=label, value=zone, default=zone == current_timezone)
            for zone, label in PLANNER_TIMEZONES
        ]
        super().__init__(
            placeholder="Часовой пояс",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selected = self.values
        if not selected:
            await send_embed(
                interaction, self.planner_view.cog.bot, "Не удалось прочитать часовой пояс."
            )
            return
        timezone_name = selected[0]
        self.planner_view.selected_timezone = timezone_name  # type: ignore[attr-defined]
        for option in self.options:
            option.default = option.value == timezone_name
        await interaction.response.edit_message(view=self.view)


class LegacyPlannerItemModal(discord.ui.Modal, title="Новая запись"):
    title_input = discord.ui.TextInput(label="Название", max_length=180)
    schedule = discord.ui.TextInput(
        label="Дата / время или длительность",
        required=False,
        max_length=50,
    )
    repeat = discord.ui.TextInput(
        label="Повтор / действие после сигнала",
        default="none",
        required=False,
        max_length=30,
    )
    body = discord.ui.TextInput(
        label="Описание",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=1000,
    )

    def __init__(
        self,
        cog: RemindersCog,
        kind: str,
        timezone_name: str,
        back_view: PlannerPanelView | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.kind = kind
        self.timezone_name = timezone_name
        self.back_view = back_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild, channel = interaction.guild, interaction.channel
        if guild is None or not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await send_embed(
                interaction, self.cog.bot, "Планировщик доступен в текстовом канале сервера."
            )
            return
        title = str(self.title_input.value).strip()
        if not title:
            await send_embed(interaction, self.cog.bot, "Название не может быть пустым.")
            return
        try:
            recurrence, interval_seconds = parse_planner_repeat(str(self.repeat.value))
            due, local = parse_planner_schedule(
                str(self.schedule.value), self.timezone_name, self.kind, recurrence
            )
        except (ValueError, ZoneInfoNotFoundError) as exc:
            await send_embed(interaction, self.cog.bot, f"❌ {exc}")
            return
        item = PlannerItem(
            guild_id=guild.id,
            channel_id=channel.id,
            delivery_mode="dm",
            user_id=interaction.user.id,
            kind=self.kind,
            title=title,
            body=str(self.body.value).strip(),
            scheduled_at=due,
            timezone=self.timezone_name,
            local_datetime=local.isoformat(timespec="minutes") if local else None,
            recurrence=recurrence,
            interval_seconds=interval_seconds,
            recurrence_anchor_day=_planner_anchor_day(str(self.schedule.value), local),
        )
        async with get_session() as session:
            session.add(item)
            await session.commit()
            item_id = item.id
        due_text = f"\nСрок: <t:{_planner_timestamp(due)}:F>" if due else ""
        repeat_text = (
            f"\nПовтор: {_format_interval(interval_seconds) if interval_seconds else recurrence}"
            if recurrence != "none"
            else ""
        )
        await send_embed(
            interaction,
            self.cog.bot,
            f"✅ Запись #{item_id} сохранена.{due_text}{repeat_text}",
        )


class PlannerEditModal(discord.ui.Modal, title="Изменить запись"):
    def __init__(self, cog: RemindersCog, item: PlannerItem, timezone_name: str) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.item_id = int(item.id or 0)
        self.item_kind = item.kind
        self.timezone_name = timezone_name
        local_schedule = ""
        if item.scheduled_at is not None:
            if item.kind == "timer":
                due_utc = (
                    item.scheduled_at.replace(tzinfo=UTC)
                    if item.scheduled_at.tzinfo is None
                    else item.scheduled_at.astimezone(UTC)
                )
                remaining = max(1, int((due_utc - datetime.now(UTC)).total_seconds()))
                local_schedule = f"{remaining}s"
            elif item.local_datetime:
                stored_local = datetime.fromisoformat(item.local_datetime)
                stored_zone = ZoneInfo(item.timezone)
                aware = stored_local.replace(tzinfo=stored_zone)
                local_schedule = aware.astimezone(ZoneInfo(timezone_name)).strftime(
                    "%d.%m.%Y %H:%M"
                )
            else:
                local_schedule = (
                    item.scheduled_at.replace(tzinfo=UTC)
                    .astimezone(ZoneInfo(timezone_name))
                    .strftime("%d.%m.%Y %H:%M")
                )
        repeat_value = (
            "timer"
            if item.kind == "timer" and item.recurrence in {"timer", "interval"}
            else "none"
            if item.kind == "timer"
            else _format_interval(item.interval_seconds)
            if item.recurrence == "interval"
            else item.recurrence
        )
        self.title_input = discord.ui.TextInput(
            label="Название", default=item.title[:180], max_length=180
        )
        self.schedule = discord.ui.TextInput(
            label=(
                "Дата и время первого напоминания"
                if item.kind == "reminder"
                else "Длительность таймера"
            ),
            default=local_schedule[:50],
            required=item.kind != "note",
            max_length=50,
        )
        self.repeat = discord.ui.TextInput(
            label="Повтор: none / 3h / daily / weekly",
            default=repeat_value[:30],
            required=False,
            max_length=30,
        )
        self.body = discord.ui.TextInput(
            label="Описание",
            default=item.body[:1000],
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000,
        )
        self.add_item(self.title_input)
        self.add_item(self.schedule)
        self.add_item(self.repeat)
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await send_embed(interaction, self.cog.bot, "Планировщик доступен только на сервере.")
            return
        title = str(self.title_input.value).strip()
        if not title:
            await send_embed(interaction, self.cog.bot, "Название не может быть пустым.")
            return
        try:
            recurrence, interval_seconds = parse_planner_repeat(str(self.repeat.value))
            due, local = parse_planner_schedule(
                str(self.schedule.value), self.timezone_name, self.item_kind, recurrence
            )
            if self.item_kind == "timer":
                interval_seconds = _parse_duration_seconds(str(self.schedule.value))
        except (ValueError, ZoneInfoNotFoundError) as exc:
            await send_embed(interaction, self.cog.bot, f"❌ {exc}")
            return
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == self.item_id,
                        PlannerItem.guild_id == interaction.guild_id,
                        PlannerItem.user_id == interaction.user.id,
                    )
                )
            ).first()
            if item is None:
                await send_embed(interaction, self.cog.bot, "Запись не найдена.")
                return
            if item.status not in {"active", "paused", "failed", "cancelled"}:
                await send_embed(interaction, self.cog.bot, "Завершённую запись нельзя изменить.")
                return
            advance_seconds = (
                int((item.scheduled_at - item.advance_at).total_seconds())
                if item.kind == "reminder"
                and item.scheduled_at is not None
                and item.advance_at is not None
                else 0
            )
            item.title = title
            item.body = str(self.body.value).strip()[:1000]
            item.timezone = self.timezone_name
            item.scheduled_at = due
            item.advance_at = (
                due - timedelta(seconds=advance_seconds)
                if due is not None and advance_seconds
                else None
            )
            item.advance_sent = False
            item.channel_delivered = False
            item.dm_delivered = False
            item.local_datetime = local.isoformat(timespec="minutes") if local else None
            item.recurrence = recurrence
            item.interval_seconds = interval_seconds
            item.recurrence_anchor_day = _planner_anchor_day(str(self.schedule.value), local)
            if item.status in {"failed", "cancelled"}:
                item.status = "active"
            item.delivery_attempts = 0
            item.next_attempt_at = None
            item.delivery_lease_token = None
            item.delivery_lease_until = None
            session.add(item)
            await session.commit()
        await send_embed(
            interaction, self.cog.bot, f"✅ Запись #{self.item_id} обновлена и включена."
        )


class PlannerKindSelect(discord.ui.Select):
    def __init__(self, view: discord.ui.View) -> None:
        self.planner_view = view
        super().__init__(
            placeholder="Что нужно создать?",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label="Напоминание", value="reminder", emoji="⏰", default=True
                ),
                discord.SelectOption(label="Таймер", value="timer", emoji="⏱️"),
                discord.SelectOption(label="Заметка", value="note", emoji="📝"),
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.planner_view.selected_kind = self.values[0]  # type: ignore[attr-defined]
        for option in self.options:
            option.default = option.value == self.values[0]
        await interaction.response.edit_message(view=self.view)


def _planner_timer_duration(item: PlannerItem) -> int | None:
    if item.interval_seconds is not None and item.interval_seconds > 0:
        return item.interval_seconds
    if item.kind == "timer" and item.scheduled_at is not None:
        scheduled = (
            item.scheduled_at.replace(tzinfo=UTC)
            if item.scheduled_at.tzinfo is None
            else item.scheduled_at.astimezone(UTC)
        )
        created = (
            item.created_at.replace(tzinfo=UTC)
            if item.created_at.tzinfo is None
            else item.created_at.astimezone(UTC)
        )
        return max(1, int((scheduled - created).total_seconds()))
    return None


def _planner_delivery_embed(
    display_name: str,
    title: str,
    body: str,
    kind: str,
) -> discord.Embed:
    """Build an embed with a readable name; the actual ping is sent in message content."""
    heading = {"timer": "Таймер", "event": "Событие"}.get(kind, "Напоминание")
    safe_name = discord.utils.escape_markdown(display_name)
    embed = create_embed(
        title=f"{heading} • {safe_name} • {discord.utils.escape_markdown(title)[:180]}",
        description=body.strip()[:4096] or None,
    )
    embed.set_footer(text="Jersey • Systems")
    return embed


async def _planner_display_name(
    bot: commands.Bot,
    user_id: int,
    guild: discord.Guild | None = None,
) -> str:
    """Prefer the guild nickname, then the user's global display name."""
    member = guild.get_member(user_id) if guild is not None else None
    if member is not None:
        return member.display_name
    user = bot.get_user(user_id)
    if user is None:
        user = await bot.fetch_user(user_id)
    return user.display_name


def _planner_item_embed(item: PlannerItem, timezone_name: str | None = None) -> discord.Embed:
    zone_name = timezone_name or item.timezone
    lines = [
        f"**Тип:** {item.kind}",
        f"**Статус:** {item.status}",
    ]
    if item.kind == "reminder":
        lines.append(f"**Часовой пояс:** {zone_name}")
    if item.scheduled_at is not None:
        timestamp = _planner_timestamp(item.scheduled_at)
        if item.kind == "timer":
            lines.append(f"**Осталось:** <t:{timestamp}:R>")
            duration = _planner_timer_duration(item)
            if duration:
                lines.append(f"**Длительность:** {_format_interval(duration)}")
        else:
            lines.append(f"**Первое срабатывание:** <t:{timestamp}:F> · <t:{timestamp}:R>")
    if item.kind == "timer" and item.recurrence == "timer":
        lines.append("**После сигнала:** автоперезапуск")
    elif item.recurrence == "interval":
        lines.append(f"**Повтор:** каждые {_format_interval(item.interval_seconds)}")
    elif item.recurrence != "none":
        lines.append(f"**Повтор:** {item.recurrence}")
    if item.body:
        lines.append(f"\n{discord.utils.escape_markdown(item.body)[:1000]}")
    embed = create_embed(
        title=f"🗓️  #{item.id} · {discord.utils.escape_markdown(item.title)}",
        description="\n".join(lines),
    )
    embed.set_footer(text="Jersey • Systems")
    return embed


class PlannerItemSelect(discord.ui.Select):
    def __init__(self, view: PlannerManagerView, items: list[PlannerItem]) -> None:
        self.manager_view = view
        options = [
            discord.SelectOption(
                label=f"#{item.id} · {item.title}"[:100],
                value=str(item.id),
                description=f"{item.kind} · {item.status}"[:100],
                default=item.id == view.selected_item_id,
            )
            for item in items[:25]
            if item.id is not None
        ]
        super().__init__(
            placeholder="Выбери запись для управления",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    def sync_selection(self, selected_item_id: int) -> None:
        for option in self.options:
            option.default = option.value == str(selected_item_id)
        selected = self.manager_view.items.get(selected_item_id)
        if selected is not None:
            self.placeholder = f"Выбрано: #{selected_item_id} · {selected.title}"[:150]

    async def callback(self, interaction: discord.Interaction) -> None:
        self.manager_view.selected_item_id = int(self.values[0])
        self.sync_selection(self.manager_view.selected_item_id)
        item = self.manager_view.items.get(self.manager_view.selected_item_id)
        if item is not None:
            self.manager_view.selected_timezone = item.timezone
            for option in self.manager_view.timezone_select.options:
                option.default = option.value == item.timezone
        self.manager_view._refresh_action_buttons()
        await interaction.response.edit_message(
            embed=_planner_item_embed(item, self.manager_view.selected_timezone)
            if item is not None
            else create_embed(title="Запись не найдена", description="Обнови список записей."),
            view=self.view,
        )


class PlannerManagerView(discord.ui.View):
    def __init__(
        self,
        cog: RemindersCog,
        owner_id: int,
        items: list[PlannerItem],
        back_view: PlannerPanelView | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id
        self.back_view = back_view or PlannerPanelView(cog, owner_id)
        self.items = {int(item.id): item for item in items if item.id is not None}
        self.selected_item_id = next(iter(self.items), None)
        selected = self.items.get(self.selected_item_id) if self.selected_item_id else None
        self.selected_timezone = selected.timezone if selected else "Europe/Moscow"
        self.item_select = PlannerItemSelect(self, items)
        self.timezone_select = PlannerTimezoneSelect(self, self.selected_timezone)
        self.add_item(self.item_select)
        self.add_item(self.timezone_select)
        self._refresh_action_buttons()

    def _refresh_action_buttons(self) -> None:
        selected = self.items.get(self.selected_item_id) if self.selected_item_id else None
        is_timer = selected is not None and selected.kind == "timer"
        for child in self.children:
            if not isinstance(child, discord.ui.Button):
                continue
            if child.label == "⏯️ Включить / выключить":
                child.disabled = is_timer
            elif child.label in {"⏹️ Остановить таймер", "🔄 Перезапустить таймер"}:
                child.disabled = not is_timer
            if child.label == "🔄 Перезапустить таймер" and is_timer:
                child.disabled = selected is None or _planner_timer_duration(selected) is None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.cog.bot, "Эта панель принадлежит другому участнику.")
        return False

    async def _selected_item(self, interaction: discord.Interaction) -> PlannerItem | None:
        if interaction.guild_id is None or self.selected_item_id is None:
            await send_embed(interaction, self.cog.bot, "Сначала выбери запись.")
            return None
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == self.selected_item_id,
                        PlannerItem.guild_id == interaction.guild_id,
                        PlannerItem.user_id == interaction.user.id,
                    )
                )
            ).first()
        if item is None:
            await send_embed(interaction, self.cog.bot, "Запись не найдена. Обнови список.")
        return item

    @discord.ui.button(label="✏️ Изменить", style=discord.ButtonStyle.primary, row=2)
    async def edit_item(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        item = await self._selected_item(interaction)
        if item is None:
            return
        if item.status == "completed":
            await send_embed(interaction, self.cog.bot, "Завершённую запись нельзя редактировать.")
            return
        await interaction.response.send_modal(
            PlannerEditModal(self.cog, item, self.selected_timezone)
        )

    @discord.ui.button(label="← Назад к планировщику", style=discord.ButtonStyle.secondary, row=3)
    async def back_to_planner(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.edit_message(
            embed=self.back_view.build_embed(), view=self.back_view
        )

    @discord.ui.button(label="⏯️ Включить / выключить", style=discord.ButtonStyle.secondary, row=3)
    async def toggle_item(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        item = await self._selected_item(interaction)
        if item is None:
            return
        if item.status == "completed":
            await send_embed(
                interaction,
                self.cog.bot,
                "Одноразовая запись уже выполнена. Создай новую или измени будущую запись.",
            )
            return
        item.status = "paused" if item.status == "active" else "active"
        item.delivery_lease_token = None
        item.delivery_lease_until = None
        item.next_attempt_at = None
        if item.status == "active":
            item.delivery_attempts = 0
        async with get_session() as session:
            session.add(item)
            await session.commit()
        await interaction.response.edit_message(
            embed=_planner_item_embed(item, self.selected_timezone),
            view=self,
        )

    @discord.ui.button(label="⏹️ Остановить таймер", style=discord.ButtonStyle.danger, row=4)
    async def stop_timer(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        item = await self._selected_item(interaction)
        if item is None:
            return
        if item.kind != "timer" or item.status != "active":
            await send_embed(interaction, self.cog.bot, "Нет активного таймера для остановки.")
            return
        item.status = "cancelled"
        item.delivery_lease_token = None
        item.delivery_lease_until = None
        item.next_attempt_at = None
        async with get_session() as session:
            session.add(item)
            await session.commit()
        await interaction.response.edit_message(
            embed=_planner_item_embed(item, self.selected_timezone), view=self
        )

    @discord.ui.button(label="🔄 Перезапустить таймер", style=discord.ButtonStyle.success, row=4)
    async def restart_timer(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        item = await self._selected_item(interaction)
        if item is None:
            return
        duration = _planner_timer_duration(item)
        if item.kind != "timer" or duration is None:
            await send_embed(
                interaction, self.cog.bot, "У этой записи нет сохранённой длительности таймера."
            )
            return
        try:
            due, local = next_timer_countdown(duration, item.timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            await send_embed(interaction, self.cog.bot, f"Не удалось запустить таймер: {exc}")
            return
        item.scheduled_at = due
        item.local_datetime = local.isoformat(timespec="seconds")
        item.channel_delivered = False
        item.dm_delivered = False
        item.status = "active"
        item.completed_at = None
        item.delivery_attempts = 0
        item.next_attempt_at = None
        item.delivery_lease_token = None
        item.delivery_lease_until = None
        async with get_session() as session:
            session.add(item)
            await session.commit()
        await interaction.response.edit_message(
            embed=_planner_item_embed(item, self.selected_timezone), view=self
        )

    @discord.ui.button(label="🗑️ Удалить", style=discord.ButtonStyle.danger, row=4)
    async def delete_item(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        item = await self._selected_item(interaction)
        if item is None:
            return
        async with get_session() as session:
            await session.delete(item)
            await session.commit()
        deleted_embed = create_embed(
            title="🗑️  Запись удалена",
            description=f"Запись #{self.selected_item_id} больше не будет отправляться.",
        )
        deleted_embed.set_footer(text="Jersey • Systems")
        await interaction.response.edit_message(embed=deleted_embed, view=self.back_view)


class LegacyPlannerPanelView(discord.ui.View):
    def __init__(self, cog: RemindersCog, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id
        self.selected_kind = "reminder"
        self.selected_timezone = "Europe/Moscow"
        self.add_item(PlannerKindSelect(self))
        self.add_item(PlannerTimezoneSelect(self, self.selected_timezone))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.cog.bot, "Эта панель принадлежит другому участнику.")
        return False

    @discord.ui.button(label="＋ Создать", style=discord.ButtonStyle.primary, row=2)
    async def create_item(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(
            PlannerItemModal(
                self.cog,
                self.selected_kind,
                self.selected_timezone,
                PlannerPanelView(self.cog, self.owner_id),
            )
        )

    @discord.ui.button(label="Мои записи", style=discord.ButtonStyle.secondary, row=2)
    async def list_items(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild_id is None:
            await send_embed(interaction, self.cog.bot, "Планировщик доступен только на сервере.")
            return
        async with get_session() as session:
            items = (
                await session.exec(
                    select(PlannerItem)
                    .where(
                        PlannerItem.guild_id == interaction.guild_id,
                        PlannerItem.user_id == interaction.user.id,
                    )
                    .order_by(col(PlannerItem.created_at).desc())
                    .limit(25)
                )
            ).all()
        if not items:
            await send_embed(interaction, self.cog.bot, "У тебя пока нет записей планировщика.")
            return
        view = PlannerManagerView(
            self.cog,
            interaction.user.id,
            list(items),
            back_view=PlannerPanelView(self.cog, self.owner_id),
        )
        await interaction.response.edit_message(
            embed=_planner_item_embed(items[0]),
            view=view,
        )


class RemindersCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.dispatch_due_reminders.start()
        self.dispatch_due_planner_items.start()

    async def cog_unload(self) -> None:
        await cancel_loop(self.dispatch_due_reminders)
        await cancel_loop(self.dispatch_due_planner_items)

    @app_commands.command(name="remind", description="Открыть планировщик напоминаний")
    @app_commands.guild_only()
    async def planner_panel(self, interaction: discord.Interaction) -> None:
        if not await is_reminders_channel(interaction.guild_id, interaction.channel_id):
            await send_embed(
                interaction,
                self.bot,
                "⛔ Канал планировщика не настроен. Администратор может выбрать его в `/admin` → Reminders.",
            )
            return
        embed = create_embed(
            title="🗓️  Планировщик Jersey",
            description=(
                "Создавай заметки, таймеры и напоминания / события прямо здесь. "
                "Команда доступна только в этом канале, а доставка «Канал» всегда ведёт сюда.\n\n"
                "Таймер отсчитывает заданную длительность (например, 10m), отправляет сигнал "
                "по завершении и по умолчанию запускается один раз. При желании включи "
                "автоперезапуск после каждого сигнала.\n\n"
                "Напоминания задаются датой или временем и могут повторяться по расписанию."
            ),
        )
        embed.set_footer(text="Jersey • Systems")
        await interaction.response.send_message(
            embed=embed, view=PlannerPanelView(self, interaction.user.id), ephemeral=True
        )

    async def planner_cancel(self, interaction: discord.Interaction, item_id: int) -> None:
        if interaction.guild_id is None:
            return
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == item_id, PlannerItem.guild_id == interaction.guild_id
                    )
                )
            ).first()
            if item is None:
                await send_embed(interaction, self.bot, "Запись не найдена.")
                return
            is_admin = isinstance(interaction.user, discord.Member) and is_guild_admin(interaction)
            if item.user_id != interaction.user.id and not is_admin:
                await send_embed(
                    interaction, self.bot, "Отменить чужую запись может только администратор."
                )
                return
            if item.status != "active":
                await send_embed(interaction, self.bot, "Эта запись уже завершена или отменена.")
                return
            item.status = "cancelled"
            item.delivery_lease_token = None
            item.delivery_lease_until = None
            session.add(item)
            await session.commit()
        await send_embed(interaction, self.bot, f"✅ Запись #{item_id} отменена.")

    async def planner_edit(
        self,
        interaction: discord.Interaction,
        item_id: int,
        title: str | None = None,
        when: str | None = None,
        repeat: str | None = None,
        body: str | None = None,
    ) -> None:
        if interaction.guild_id is None:
            return
        if all(value is None for value in (title, when, repeat, body)):
            await send_embed(interaction, self.bot, "Укажи хотя бы одно поле для изменения.")
            return
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == item_id,
                        PlannerItem.guild_id == interaction.guild_id,
                    )
                )
            ).first()
            if item is None:
                await send_embed(interaction, self.bot, "Запись не найдена.")
                return
            is_admin = isinstance(interaction.user, discord.Member) and is_guild_admin(interaction)
            if item.user_id != interaction.user.id and not is_admin:
                await send_embed(
                    interaction, self.bot, "Изменять чужие записи может только администратор."
                )
                return
            if item.status == "completed":
                await send_embed(interaction, self.bot, "Завершённую запись нельзя изменить.")
                return
            if title is not None:
                clean_title = title.strip()
                if not clean_title or len(clean_title) > 180:
                    await send_embed(
                        interaction, self.bot, "Название должно содержать от 1 до 180 символов."
                    )
                    return
                item.title = clean_title
            if body is not None:
                item.body = body.strip()[:1000]
            if repeat is not None:
                try:
                    recurrence, interval_seconds = parse_planner_repeat(repeat)
                    if item.kind == "timer" and recurrence != "none":
                        raise ValueError("Таймеры одноразовые. Для повтора выбери напоминание.")
                    if item.kind == "note" and recurrence != "none":
                        raise ValueError("Заметки не могут повторяться.")
                    item.recurrence = recurrence
                    item.interval_seconds = interval_seconds
                except ValueError as exc:
                    await send_embed(interaction, self.bot, f"❌ {exc}")
                    return
            if when is not None:
                try:
                    due, local = parse_planner_schedule(
                        when, item.timezone, item.kind, item.recurrence
                    )
                except (ValueError, ZoneInfoNotFoundError) as exc:
                    await send_embed(interaction, self.bot, f"❌ {exc}")
                    return
                item.scheduled_at = due
                item.local_datetime = local.isoformat(timespec="minutes") if local else None
                item.recurrence_anchor_day = _planner_anchor_day(when, local)
                item.channel_delivered = False
                item.dm_delivered = False
            if item.status in {"failed", "cancelled"}:
                item.status = "active"
            item.delivery_attempts = 0
            item.next_attempt_at = None
            item.delivery_lease_token = None
            item.delivery_lease_until = None
            session.add(item)
            await session.commit()
        await send_embed(interaction, self.bot, f"✅ Запись #{item_id} обновлена.")

    async def planner_toggle(self, interaction: discord.Interaction, item_id: int) -> None:
        if interaction.guild_id is None:
            return
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == item_id,
                        PlannerItem.guild_id == interaction.guild_id,
                    )
                )
            ).first()
            if item is None:
                await send_embed(interaction, self.bot, "Запись не найдена.")
                return
            is_admin = isinstance(interaction.user, discord.Member) and is_guild_admin(interaction)
            if item.user_id != interaction.user.id and not is_admin:
                await send_embed(
                    interaction, self.bot, "Изменять чужие записи может только администратор."
                )
                return
            if item.status == "completed":
                await send_embed(interaction, self.bot, "Одноразовая запись уже выполнена.")
                return
            item.status = "paused" if item.status == "active" else "active"
            item.delivery_lease_token = None
            item.delivery_lease_until = None
            item.next_attempt_at = None
            if item.status == "active":
                item.delivery_attempts = 0
            session.add(item)
            await session.commit()
        label = "включена" if item.status == "active" else "отключена"
        await send_embed(interaction, self.bot, f"✅ Запись #{item_id} {label}.")

    async def planner_delete(self, interaction: discord.Interaction, item_id: int) -> None:
        if interaction.guild_id is None:
            return
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == item_id,
                        PlannerItem.guild_id == interaction.guild_id,
                    )
                )
            ).first()
            if item is None:
                await send_embed(interaction, self.bot, "Запись не найдена.")
                return
            is_admin = isinstance(interaction.user, discord.Member) and is_guild_admin(interaction)
            if item.user_id != interaction.user.id and not is_admin:
                await send_embed(
                    interaction, self.bot, "Удалять чужие записи может только администратор."
                )
                return
            await session.delete(item)
            await session.commit()
        await send_embed(interaction, self.bot, f"🗑️ Запись #{item_id} удалена.")

    async def create_reminder(
        self,
        interaction: discord.Interaction,
        title: str,
        when: str,
        timezone: app_commands.Choice[str],
        channel: discord.TextChannel | None = None,
        yearly: bool = False,
    ) -> None:
        guild = interaction.guild
        target = channel or interaction.channel
        if guild is None:
            await send_embed(interaction, self.bot, "Напоминания доступны только на сервере.")
            return
        if (
            not isinstance(target, (discord.TextChannel, discord.Thread))
            or target.guild.id != guild.id
        ):
            await send_embed(interaction, self.bot, "Выбери текстовый канал этого сервера.")
            return
        clean_title = title.strip()
        if not clean_title or len(clean_title) > 180:
            await send_embed(
                interaction, self.bot, "Название должно содержать от 1 до 180 символов."
            )
            return
        try:
            due, local = parse_reminder_time(when, timezone.value, yearly=yearly)
        except ValueError as exc:
            await send_embed(interaction, self.bot, f"❌ {exc}")
            return

        reminder = Reminder(
            guild_id=guild.id,
            channel_id=target.id,
            user_id=interaction.user.id,
            title=clean_title,
            remind_at=due,
            timezone=timezone.value,
            local_datetime=local.isoformat(timespec="minutes"),
            repeat_yearly=yearly,
        )
        async with get_session() as session:
            session.add(reminder)
            await session.commit()
            reminder_id = reminder.id

        timestamp = int(due.timestamp())
        repeat_text = " Повторяется каждый год." if yearly else ""
        await send_embed(
            interaction,
            self.bot,
            f"✅ Напоминание `#{reminder_id}` создано: <t:{timestamp}:F>. "
            f"Канал: {target.mention}.{repeat_text}",
        )

    async def list_reminders(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        async with get_session() as session:
            reminders = (
                await session.exec(
                    select(Reminder)
                    .where(
                        Reminder.guild_id == guild.id,
                        Reminder.user_id == interaction.user.id,
                    )
                    .order_by(col(Reminder.remind_at))
                    .limit(20)
                )
            ).all()
        if not reminders:
            await send_embed(interaction, self.bot, "У тебя пока нет активных напоминаний.")
            return
        lines: list[str] = []
        for reminder in reminders:
            timestamp = int(reminder.remind_at.timestamp())
            repeat = "  ·  🔁 Ежегодно" if reminder.repeat_yearly else ""
            lines.append(
                f"**#{reminder.id}  ·  {discord.utils.escape_markdown(reminder.title)}**\n"
                f"🗓️ <t:{timestamp}:F>  ·  <t:{timestamp}:R>{repeat}\n"
                f"📍 <#{reminder.channel_id}>"
                + (
                    "\n⚠️ Не удалось доставить после нескольких попыток"
                    if reminder.delivery_failed
                    else ""
                )
            )
        embed = create_embed(
            title="⏰  Твои напоминания",
            description=f"У тебя **{len(reminders)}** ближайших напоминаний.\n\n"
            + "\n\n".join(lines),
        )
        embed.set_footer(text="Jersey • Systems")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def cancel_reminder(self, interaction: discord.Interaction, reminder_id: int) -> None:
        guild = interaction.guild
        if guild is None:
            return
        async with get_session() as session:
            reminder = (
                await session.exec(
                    select(Reminder).where(
                        Reminder.id == reminder_id,
                        Reminder.guild_id == guild.id,
                    )
                )
            ).first()
            if reminder is None:
                await send_embed(interaction, self.bot, "Напоминание не найдено.")
                return
            is_admin = isinstance(interaction.user, discord.Member) and (
                is_guild_admin(interaction)
            )
            if reminder.user_id != interaction.user.id and not is_admin:
                await send_embed(
                    interaction, self.bot, "Отменить чужое напоминание может только администратор."
                )
                return
            await session.delete(reminder)
            await session.commit()
        await send_embed(interaction, self.bot, f"✅ Напоминание `#{reminder_id}` отменено.")

    @tasks.loop(seconds=30)
    @continue_loop_on_error(log, "Legacy reminder delivery loop")
    async def dispatch_due_reminders(self) -> None:
        now = datetime.now(UTC)
        lease_token = uuid.uuid4().hex
        lease_until = now + timedelta(minutes=5)
        async with get_session() as session:
            reminder_ids = await _claim_due_reminder_ids(
                session,
                now=now,
                lease_token=lease_token,
                lease_until=lease_until,
                batch_size=50,
            )
        for reminder_id in reminder_ids:
            await self._dispatch_one(reminder_id, lease_token)

    async def _dispatch_one(self, reminder_id: int, lease_token: str) -> None:
        async with get_session() as session:
            reminder = (
                await session.exec(
                    select(Reminder).where(
                        Reminder.id == reminder_id,
                        Reminder.delivery_lease_token == lease_token,
                    )
                )
            ).first()
            if reminder is None:
                return
            channel_id = reminder.channel_id
            user_id = reminder.user_id
            title = reminder.title
            timezone_name = reminder.timezone
            local_value = datetime.fromisoformat(reminder.local_datetime)
            repeat_yearly = reminder.repeat_yearly

        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.NotFound:
                await self._delete_reminder(reminder_id, lease_token)
                log.warning("Removed reminder %s because its channel no longer exists", reminder_id)
                return
            except discord.Forbidden:
                await self._retry_reminder(reminder_id, lease_token)
                return
            except discord.HTTPException:
                log.exception("Could not fetch reminder channel %s", channel_id)
                await self._retry_reminder(reminder_id, lease_token)
                return

        display_name = await _planner_display_name(
            self.bot,
            user_id,
            getattr(channel, "guild", None),
        )
        embed = _planner_delivery_embed(display_name, title, "", "reminder")
        try:
            send = getattr(channel, "send", None)
            if send is None:
                await self._delete_reminder(reminder_id, lease_token)
                return
            await send(
                content=f"<@{user_id}>",
                embed=embed,
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=user_id)]),
            )
        except discord.NotFound:
            await self._delete_reminder(reminder_id, lease_token)
            return
        except (discord.Forbidden, discord.HTTPException):
            log.exception("Could not deliver reminder %s", reminder_id)
            await self._retry_reminder(reminder_id, lease_token)
            return

        if repeat_yearly:
            try:
                next_due, next_local = next_yearly_occurrence(local_value, timezone_name)
            except (ValueError, ZoneInfoNotFoundError):
                log.exception("Could not calculate next yearly reminder %s", reminder_id)
                await self._delete_reminder(reminder_id, lease_token)
                return
            async with get_session() as session:
                reminder = (
                    await session.exec(
                        select(Reminder).where(
                            Reminder.id == reminder_id,
                            Reminder.delivery_lease_token == lease_token,
                        )
                    )
                ).first()
                if reminder is not None:
                    reminder.remind_at = next_due
                    reminder.local_datetime = next_local.isoformat(timespec="minutes")
                    reminder.delivery_lease_token = None
                    reminder.delivery_lease_until = None
                    reminder.next_attempt_at = None
                    reminder.delivery_attempts = 0
                    reminder.delivery_failed = False
                    session.add(reminder)
                    await session.commit()
        else:
            await self._delete_reminder(reminder_id, lease_token)

    async def _delete_reminder(self, reminder_id: int, lease_token: str) -> None:
        async with get_session() as session:
            reminder = (
                await session.exec(
                    select(Reminder).where(
                        Reminder.id == reminder_id,
                        Reminder.delivery_lease_token == lease_token,
                    )
                )
            ).first()
            if reminder is not None:
                await session.delete(reminder)
                await session.commit()

    async def _retry_reminder(self, reminder_id: int, lease_token: str) -> None:
        now = datetime.now(UTC)
        async with get_session() as session:
            reminder = (
                await session.exec(
                    select(Reminder).where(
                        Reminder.id == reminder_id,
                        Reminder.delivery_lease_token == lease_token,
                    )
                )
            ).first()
            if reminder is None:
                return
            attempts = reminder.delivery_attempts
            reminder.delivery_lease_token = None
            reminder.delivery_lease_until = None
            if attempts >= 8:
                reminder.delivery_failed = True
                reminder.next_attempt_at = None
                log.error(
                    "Reminder %s exhausted delivery retries and was retained for manual review",
                    reminder_id,
                )
            else:
                delay = min(30 * (2 ** (attempts - 1)), 3600)
                reminder.next_attempt_at = now + timedelta(seconds=delay)
            session.add(reminder)
            await session.commit()

    @tasks.loop(seconds=30)
    @continue_loop_on_error(log, "Planner delivery loop")
    async def dispatch_due_planner_items(self) -> None:
        now = datetime.now(UTC)
        token = uuid.uuid4().hex
        async with get_session() as session:
            item_ids = await _claim_due_planner_ids(
                session,
                now=now,
                lease_token=token,
                lease_until=now + timedelta(minutes=5),
                batch_size=50,
            )
        for item_id in item_ids:
            await self._dispatch_planner_item(item_id, token)

    async def _mark_planner_delivery(self, item_id: int, token: str, target: str) -> bool:
        """Persist one successful delivery before attempting another target."""
        if target not in {"channel", "dm"}:
            raise ValueError("Unknown planner delivery target")
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == item_id,
                        PlannerItem.delivery_lease_token == token,
                    )
                )
            ).first()
            if item is None:
                return False
            if target == "channel":
                item.channel_delivered = True
            else:
                item.dm_delivered = True
            session.add(item)
            await session.commit()
            return True

    async def _dispatch_planner_item(self, item_id: int, token: str) -> None:
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == item_id, PlannerItem.delivery_lease_token == token
                    )
                )
            ).first()
            if item is None:
                return
            channel_id, user_id = item.channel_id, item.user_id
            delivery_mode = item.delivery_mode
            channel_delivered, dm_delivered = item.channel_delivered, item.dm_delivered
            title, body, kind = item.title, item.body, item.kind
            advance_at, advance_sent = item.advance_at, item.advance_sent
            advance_notice_seconds = (
                int((item.scheduled_at - item.advance_at).total_seconds())
                if item.scheduled_at is not None and item.advance_at is not None
                else 0
            )
            timezone_name, local_text, recurrence, anchor_day = (
                item.timezone,
                item.local_datetime,
                item.recurrence,
                item.recurrence_anchor_day,
            )
            interval_seconds = item.interval_seconds
            scheduled_at = item.scheduled_at
        if delivery_mode not in {"channel", "dm", "both"}:
            log.error("Planner item %s has invalid delivery mode %r", item_id, delivery_mode)
            await self._finish_planner_item(item_id, token, "failed")
            return

        channel = None
        if delivery_mode in {"channel", "both"} and not channel_delivered:
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except discord.NotFound:
                    await self._finish_planner_item(item_id, token, "cancelled")
                    return
                except (discord.Forbidden, discord.HTTPException):
                    await self._retry_planner_item(item_id, token)
                    return
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                await self._finish_planner_item(item_id, token, "cancelled")
                return

        now = datetime.now(UTC)
        is_advance = (
            kind == "reminder"
            and advance_at is not None
            and not advance_sent
            and scheduled_at is not None
            and advance_at <= now < scheduled_at
        )
        display_name = await _planner_display_name(
            self.bot,
            user_id,
            getattr(channel, "guild", None),
        )
        embed = _planner_delivery_embed(display_name, title, body, kind)
        mention = f"<@{user_id}>"
        allowed_mentions = discord.AllowedMentions(users=[discord.Object(id=user_id)])
        try:
            if delivery_mode in {"channel", "both"} and not channel_delivered:
                if channel is None:
                    raise RuntimeError("Planner channel target was not resolved")
                await channel.send(
                    content=mention,
                    embed=embed,
                    allowed_mentions=allowed_mentions,
                )
                if not await self._mark_planner_delivery(item_id, token, "channel"):
                    return
                channel_delivered = True

            if delivery_mode in {"dm", "both"} and not dm_delivered:
                user = self.bot.get_user(user_id)
                if user is None:
                    user = await self.bot.fetch_user(user_id)
                await user.send(
                    content=mention,
                    embed=embed,
                    allowed_mentions=allowed_mentions,
                )
                if not await self._mark_planner_delivery(item_id, token, "dm"):
                    return
                dm_delivered = True
        except discord.Forbidden:
            log.warning(
                "Planner item %s delivery target rejected the message; successful targets "
                "will be skipped on retry",
                item_id,
            )
            await self._retry_planner_item(item_id, token)
            return
        except (discord.NotFound, discord.HTTPException):
            log.exception("Could not deliver planner item %s", item_id)
            await self._retry_planner_item(item_id, token)
            return

        if is_advance:
            async with get_session() as session:
                current = (
                    await session.exec(
                        select(PlannerItem).where(
                            PlannerItem.id == item_id,
                            PlannerItem.delivery_lease_token == token,
                        )
                    )
                ).first()
                if current is not None:
                    current.advance_sent = True
                    current.channel_delivered = False
                    current.dm_delivered = False
                    current.delivery_lease_token = None
                    current.delivery_lease_until = None
                    current.next_attempt_at = None
                    current.delivery_attempts = 0
                    session.add(current)
                    await session.commit()
            return

        if kind == "timer" and recurrence in {"timer", "interval"}:
            if interval_seconds is None or interval_seconds <= 0:
                await self._finish_planner_item(item_id, token, "failed")
                return
            try:
                next_due, next_local = next_timer_countdown(interval_seconds, timezone_name)
            except (ValueError, ZoneInfoNotFoundError):
                log.exception("Could not restart timer %s", item_id)
                await self._finish_planner_item(item_id, token, "failed")
                return
            async with get_session() as session:
                item = (
                    await session.exec(
                        select(PlannerItem).where(
                            PlannerItem.id == item_id, PlannerItem.delivery_lease_token == token
                        )
                    )
                ).first()
                if item is not None:
                    item.scheduled_at = next_due
                    item.advance_at = None
                    item.advance_sent = False
                    item.local_datetime = next_local.isoformat(timespec="seconds")
                    item.channel_delivered = False
                    item.dm_delivered = False
                    item.delivery_lease_token = None
                    item.delivery_lease_until = None
                    item.next_attempt_at = None
                    item.delivery_attempts = 0
                    item.completed_at = None
                    session.add(item)
                    await session.commit()
            return

        if recurrence != "none" and local_text:
            try:
                if recurrence == "interval":
                    if interval_seconds is None or scheduled_at is None or interval_seconds <= 0:
                        raise ValueError(
                            "Custom repeat is missing its interval or initial schedule."
                        )
                    next_due, next_local = next_planner_interval_occurrence(
                        scheduled_at,
                        interval_seconds,
                        timezone_name,
                    )
                else:
                    next_due, next_local = next_planner_occurrence(
                        datetime.fromisoformat(local_text), timezone_name, recurrence, anchor_day
                    )
            except (ValueError, ZoneInfoNotFoundError):
                log.exception("Could not calculate recurrence for planner item %s", item_id)
                await self._finish_planner_item(item_id, token, "failed")
                return
            async with get_session() as session:
                item = (
                    await session.exec(
                        select(PlannerItem).where(
                            PlannerItem.id == item_id, PlannerItem.delivery_lease_token == token
                        )
                    )
                ).first()
                if item is not None:
                    item.scheduled_at = next_due
                    item.advance_at = (
                        next_due - timedelta(seconds=advance_notice_seconds)
                        if advance_notice_seconds
                        else None
                    )
                    item.advance_sent = False
                    item.local_datetime = next_local.isoformat(timespec="minutes")
                    item.channel_delivered = False
                    item.dm_delivered = False
                    item.delivery_lease_token = None
                    item.delivery_lease_until = None
                    item.next_attempt_at = None
                    item.delivery_attempts = 0
                    session.add(item)
                    await session.commit()
        else:
            await self._finish_planner_item(item_id, token, "completed")

    async def _finish_planner_item(self, item_id: int, token: str, status: str) -> None:
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == item_id, PlannerItem.delivery_lease_token == token
                    )
                )
            ).first()
            if item is not None:
                item.status = status
                item.completed_at = datetime.now(UTC)
                item.delivery_lease_token = None
                item.delivery_lease_until = None
                session.add(item)
                await session.commit()

    async def _retry_planner_item(self, item_id: int, token: str) -> None:
        now = datetime.now(UTC)
        async with get_session() as session:
            item = (
                await session.exec(
                    select(PlannerItem).where(
                        PlannerItem.id == item_id, PlannerItem.delivery_lease_token == token
                    )
                )
            ).first()
            if item is None:
                return
            attempts = item.delivery_attempts
            item.delivery_lease_token = None
            item.delivery_lease_until = None
            if attempts >= 8:
                item.status = "failed"
                item.next_attempt_at = None
            else:
                item.next_attempt_at = now + timedelta(
                    seconds=min(30 * (2 ** (attempts - 1)), 3600)
                )
            session.add(item)
            await session.commit()

    @dispatch_due_planner_items.before_loop
    async def before_dispatch_due_planner_items(self) -> None:
        await self.bot.wait_until_ready()

    @dispatch_due_reminders.before_loop
    async def before_dispatch_due_reminders(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RemindersCog(bot))


# Guided reminder flow: details -> schedule settings -> private preview -> save.
class PlannerScheduleEditModal(discord.ui.Modal):
    def __init__(self, view: PlannerSetupView) -> None:
        super().__init__(
            title=("Дата и описание" if view.kind == "reminder" else "Длительность и описание"),
            timeout=300,
        )
        self.setup_view = view
        self.schedule = discord.ui.TextInput(
            label=(
                "Дата и время первого напоминания"
                if view.kind == "reminder"
                else "Длительность таймера"
            ),
            default=view.schedule_text[:50],
            required=view.kind != "note",
            max_length=50,
        )
        self.body = discord.ui.TextInput(
            label="Описание",
            default=view.body[:1000],
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000,
        )
        self.add_item(self.schedule)
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        self.setup_view.schedule_text = str(self.schedule.value).strip()
        self.setup_view.body = str(self.body.value).strip()
        await interaction.response.edit_message(
            embed=self.setup_view.build_embed(preview=False), view=self.setup_view
        )


class PlannerCreatedView(discord.ui.View):
    def __init__(self, cog: RemindersCog, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.cog.bot, "Эта панель принадлежит другому участнику.")
        return False

    @discord.ui.button(label="← Назад к планировщику", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        view = PlannerPanelView(self.cog, self.owner_id)
        await interaction.response.edit_message(embed=view.build_embed(), view=view)


class PlannerPreviewView(discord.ui.View):
    def __init__(self, setup_view: PlannerSetupView) -> None:
        super().__init__(timeout=600)
        self.setup_view = setup_view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.setup_view.owner_id:
            return True
        await send_embed(
            interaction, self.setup_view.cog.bot, "Эта настройка принадлежит другому участнику."
        )
        return False

    @discord.ui.button(label="← Назад к настройкам", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(
            embed=self.setup_view.build_embed(preview=False), view=self.setup_view
        )

    @discord.ui.button(label="✅ Сохранить / запланировать", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.setup_view._schedule(interaction)


class PlannerDeliverySelect(discord.ui.Select):
    def __init__(self, setup_view: PlannerSetupView) -> None:
        self.setup_view = setup_view
        super().__init__(
            placeholder="Куда доставлять?",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label="Личные сообщения", value="dm", emoji="💬", default=True
                ),
                discord.SelectOption(label="Канал сервера", value="channel", emoji="📢"),
                discord.SelectOption(label="Личные сообщения и канал", value="both", emoji="🔔"),
            ],
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.setup_view.delivery_mode = self.values[0]
        for option in self.options:
            option.default = option.value == self.setup_view.delivery_mode
        await interaction.response.edit_message(
            embed=self.setup_view.build_embed(preview=False), view=self.view
        )


class PlannerSetupView(discord.ui.View):
    def __init__(
        self,
        cog: RemindersCog,
        owner_id: int,
        kind: str,
        title: str,
        schedule_text: str,
        body: str,
        timezone_name: str,
        default_channel: discord.TextChannel | None,
        back_view: PlannerPanelView | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.owner_id = owner_id
        self.back_view = back_view or PlannerPanelView(cog, owner_id)
        self.kind = kind
        self.title = title
        self.schedule_text = schedule_text
        self.body = body
        self.selected_timezone = timezone_name
        self.channel_id: int | None = default_channel.id if default_channel else None
        self.delivery_mode = "dm"
        self.recurrence_value = "none"
        self.advance_notice_seconds = 0
        self.preview_mode = False
        self.delivery_select = PlannerDeliverySelect(self)
        self.delivery_select.row = 2
        self.add_item(self.delivery_select)
        self.timezone_select = PlannerTimezoneSelect(self, timezone_name)
        self.timezone_select.row = 4
        # The timezone is selected on the planner home panel.
        repeat_options = (
            [
                discord.SelectOption(label="Один отсчёт", value="none", default=True),
                discord.SelectOption(
                    label="Автоматически перезапускать после сигнала",
                    value="timer",
                ),
            ]
            if kind == "timer"
            else [
                discord.SelectOption(label="Один раз", value="none", default=True),
                discord.SelectOption(label="Каждые 30 минут", value="30m"),
                discord.SelectOption(label="Каждый час", value="1h"),
                discord.SelectOption(label="Каждые 3 часа", value="3h"),
                discord.SelectOption(label="Каждые 6 часов", value="6h"),
                discord.SelectOption(label="Каждые 12 часов", value="12h"),
                discord.SelectOption(label="Ежедневно", value="daily"),
                discord.SelectOption(label="Еженедельно", value="weekly"),
                discord.SelectOption(label="Ежемесячно", value="monthly"),
            ]
        )
        self.repeat_select = discord.ui.Select(
            placeholder="После сигнала" if kind == "timer" else "Повторять",
            min_values=1,
            max_values=1,
            options=repeat_options,
            row=0,
        )
        self.repeat_select.callback = self._repeat_changed
        if kind in {"reminder", "timer"}:
            self.add_item(self.repeat_select)
        if kind == "reminder":
            self.advance_select = discord.ui.Select(
                placeholder="Напомнить заранее",
                min_values=0,
                max_values=1,
                options=[
                    discord.SelectOption(label="Без предварительного напоминания", value="0"),
                    discord.SelectOption(label="За 5 минут", value="300"),
                    discord.SelectOption(label="За 15 минут", value="900"),
                    discord.SelectOption(label="За 30 минут", value="1800"),
                    discord.SelectOption(label="За 1 час", value="3600"),
                    discord.SelectOption(label="За 1 день", value="86400"),
                    discord.SelectOption(label="За 1 неделю", value="604800"),
                ],
                row=1,
            )
            self.advance_select.callback = self._advance_changed
            self.add_item(self.advance_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.cog.bot, "Эта настройка принадлежит другому участнику.")
        return False

    async def _advance_changed(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values") if interaction.data else None
        if not isinstance(values, list):
            await send_embed(
                interaction, self.cog.bot, "Не удалось прочитать предварительное напоминание."
            )
            return
        self.advance_notice_seconds = int(values[0]) if values else 0
        for option in self.advance_select.options:
            option.default = bool(values) and option.value == values[0]
        await interaction.response.edit_message(embed=self.build_embed(preview=False), view=self)

    async def _repeat_changed(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values") if interaction.data else None
        if not isinstance(values, list) or not values or not isinstance(values[0], str):
            await send_embed(interaction, self.cog.bot, "Не удалось прочитать повторение.")
            return
        self.recurrence_value = values[0]
        for option in self.repeat_select.options:
            option.default = option.value == self.recurrence_value
        await interaction.response.edit_message(embed=self.build_embed(preview=False), view=self)

    def build_embed(self, *, preview: bool) -> discord.Embed:
        try:
            recurrence, interval = parse_planner_repeat(self.recurrence_value)
            due, _ = parse_planner_schedule(
                self.schedule_text, self.selected_timezone, self.kind, recurrence
            )
            due_text = (
                f"<t:{_planner_timestamp(due)}:F> · <t:{_planner_timestamp(due)}:R>"
                if due
                else "Без даты"
            )
            if self.kind == "timer":
                duration = _parse_duration_seconds(self.schedule_text)
                due_text = (
                    f"{_format_interval(duration)} · завершение <t:{_planner_timestamp(due)}:R>"
                    if duration and due
                    else due_text
                )
                repeat_text = (
                    "автоперезапуск после сигнала" if recurrence == "timer" else "один отсчёт"
                )
            elif interval:
                repeat_text = f"каждые {_format_interval(interval)}"
            elif recurrence == "none":
                repeat_text = "один раз"
            else:
                repeat_text = recurrence
        except (ValueError, ZoneInfoNotFoundError) as exc:
            due_text = f"⚠️ {exc}"
            repeat_text = self.recurrence_value
        channel_text = f"<#{self.channel_id}>" if self.channel_id else "#напоминания"
        delivery_text = {
            "dm": "💬 Личные сообщения",
            "channel": f"📢 Канал сервера · {channel_text}",
            "both": f"🔔 Личные сообщения и канал · {channel_text}",
        }.get(self.delivery_mode, "💬 Личные сообщения")
        kind_title = {
            "reminder": "Напоминание",
            "timer": "Таймер",
            "event": "Событие",
            "note": "Заметка",
        }.get(self.kind, "Запись")
        description_lines = [
            f"**{'Длительность' if self.kind == 'timer' else 'Первое срабатывание'}:** {due_text}"
        ]
        if self.kind == "reminder":
            description_lines.append(f"**Часовой пояс:** {self.selected_timezone}")
        if self.kind in {"reminder", "timer"}:
            description_lines.append(
                f"**{'После сигнала' if self.kind == 'timer' else 'Повторять'}:** {repeat_text}"
            )
        if self.kind == "reminder":
            advance_text = (
                _format_interval(self.advance_notice_seconds)
                if self.advance_notice_seconds
                else "выключено"
            )
            description_lines.append(f"**Заранее:** {advance_text}")
        description_lines.append(f"**Доставка:** {delivery_text}")
        description = "\n".join(description_lines)
        if self.body:
            description += f"\n\n{discord.utils.escape_markdown(self.body)[:700]}"
        embed = create_embed(
            title=f"{'👁️  Предпросмотр' if preview else '🗓️  Расписание'} · {kind_title}",
            description=f"**{discord.utils.escape_markdown(self.title)}**\n{description}",
        )
        embed.set_footer(text="Jersey • Systems")
        return embed

    @discord.ui.button(label="← Назад к планировщику", style=discord.ButtonStyle.secondary, row=4)
    async def back_to_planner(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.edit_message(
            embed=self.back_view.build_embed(), view=self.back_view
        )

    @discord.ui.button(label="✏️ Текст / дата", style=discord.ButtonStyle.secondary, row=4)
    async def edit_text(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(PlannerScheduleEditModal(self))

    @discord.ui.button(label="👁️ Предпросмотр", style=discord.ButtonStyle.secondary, row=4)
    async def preview(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        # Preview the exact notification embed, not another copy of the settings summary.
        embed = _planner_delivery_embed(
            interaction.user.display_name,
            self.title,
            self.body,
            self.kind,
        )
        await interaction.response.edit_message(
            content=None,
            embed=embed,
            view=PlannerPreviewView(self),
        )

    async def _schedule(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await send_embed(interaction, self.cog.bot, "Планировщик доступен только на сервере.")
            return
        guild = interaction.guild
        if guild is None:
            await send_embed(interaction, self.cog.bot, "Планировщик доступен только на сервере.")
            return
        channel = None
        if self.delivery_mode in {"channel", "both"}:
            channel = guild.get_channel_or_thread(self.channel_id) if self.channel_id else None
            if channel is None and self.channel_id:
                try:
                    channel = await interaction.client.fetch_channel(self.channel_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    channel = None
            if (
                not isinstance(channel, discord.TextChannel)
                or channel.guild.id != guild.id
                or not await is_reminders_channel(guild.id, channel.id)
            ):
                await send_embed(
                    interaction,
                    self.cog.bot,
                    "Не удалось определить канал напоминаний, настроенный администратором через `/admin`. "
                    "Создавай записи через команду в этом канале.",
                )
                return
        try:
            recurrence, interval_seconds = parse_planner_repeat(self.recurrence_value)
            due, local = parse_planner_schedule(
                self.schedule_text, self.selected_timezone, self.kind, recurrence
            )
        except (ValueError, ZoneInfoNotFoundError) as exc:
            await send_embed(interaction, self.cog.bot, f"❌ {exc}")
            return
        item = PlannerItem(
            guild_id=interaction.guild_id,
            channel_id=self.channel_id or interaction.channel_id or 0,
            delivery_mode=self.delivery_mode,
            user_id=interaction.user.id,
            kind=self.kind,
            title=self.title,
            body=self.body,
            scheduled_at=due,
            advance_at=(due - timedelta(seconds=self.advance_notice_seconds))
            if due is not None and self.kind == "reminder" and self.advance_notice_seconds
            else None,
            advance_sent=False,
            timezone=self.selected_timezone,
            local_datetime=local.isoformat(timespec="minutes") if local else None,
            recurrence=recurrence,
            interval_seconds=(
                _parse_duration_seconds(self.schedule_text)
                if self.kind == "timer"
                else interval_seconds
            ),
            recurrence_anchor_day=_planner_anchor_day(self.schedule_text, local),
        )
        await interaction.response.defer()
        async with get_session() as session:
            session.add(item)
            await session.commit()
        delivery_channel = channel.mention if channel is not None else f"<#{self.channel_id}>"
        delivery_text = {
            "dm": "личные сообщения",
            "channel": delivery_channel,
            "both": f"личные сообщения и {delivery_channel}",
        }[self.delivery_mode]
        success_embed = create_embed(
            title="⏱️  Таймер запущен" if self.kind == "timer" else "✅  Запись запланирована",
            description=f"**Напоминание • <@{interaction.user.id}>**\n"
            f"**{discord.utils.escape_markdown(self.title)}**\n"
            f"Доставка: {delivery_text}\n"
            + (f"Следующее срабатывание: <t:{_planner_timestamp(due)}:F>" if due else "Сохранено"),
        )
        success_embed.set_footer(text="Jersey • Systems")
        await interaction.edit_original_response(
            embed=success_embed, view=PlannerCreatedView(self.cog, self.owner_id)
        )
        self.stop()

    @discord.ui.button(label="📅 Запланировать", style=discord.ButtonStyle.primary, row=4)
    async def schedule(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._schedule(interaction)


class ReminderSetupView(PlannerSetupView):
    def __init__(
        self,
        cog: RemindersCog,
        owner_id: int,
        title: str,
        schedule_text: str,
        body: str,
        timezone_name: str,
        default_channel: discord.TextChannel | None,
        back_view: PlannerPanelView | None = None,
    ) -> None:
        super().__init__(
            cog,
            owner_id,
            "reminder",
            title,
            schedule_text,
            body,
            timezone_name,
            default_channel,
            back_view,
        )


class TimerSetupView(PlannerSetupView):
    def __init__(
        self,
        cog: RemindersCog,
        owner_id: int,
        title: str,
        schedule_text: str,
        body: str,
        timezone_name: str,
        default_channel: discord.TextChannel | None,
        back_view: PlannerPanelView | None = None,
    ) -> None:
        super().__init__(
            cog,
            owner_id,
            "timer",
            title,
            schedule_text,
            body,
            timezone_name,
            default_channel,
            back_view,
        )


class EventSetupView(PlannerSetupView):
    def __init__(
        self,
        cog: RemindersCog,
        owner_id: int,
        title: str,
        schedule_text: str,
        body: str,
        timezone_name: str,
        default_channel: discord.TextChannel | None,
    ) -> None:
        super().__init__(
            cog, owner_id, "event", title, schedule_text, body, timezone_name, default_channel
        )


class NoteSetupView(discord.ui.View):
    def __init__(
        self,
        cog: RemindersCog,
        owner_id: int,
        guild_id: int,
        channel_id: int,
        title: str,
        body: str,
        timezone_name: str,
        back_view: PlannerPanelView | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id
        self.back_view = back_view or PlannerPanelView(cog, owner_id)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.title = title
        self.body = body
        self.timezone_name = timezone_name

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.cog.bot, "Эта заметка принадлежит другому участнику.")
        return False

    def build_embed(self, *, preview: bool = False) -> discord.Embed:
        description = f"**{discord.utils.escape_markdown(self.title)}**"
        if self.body:
            description += f"\n\n{discord.utils.escape_markdown(self.body)[:1000]}"
        embed = create_embed(
            title="👁️ Предпросмотр заметки" if preview else "📝 Новая заметка",
            description=description,
        )
        embed.set_footer(text="Jersey • Systems")
        return embed

    @discord.ui.button(label="← Назад к планировщику", style=discord.ButtonStyle.secondary)
    async def back_to_planner(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.edit_message(
            embed=self.back_view.build_embed(), view=self.back_view
        )

    @discord.ui.button(label="👁️ Предпросмотр", style=discord.ButtonStyle.secondary)
    async def preview(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(embed=self.build_embed(preview=True), view=self)

    @discord.ui.button(label="📝 Сохранить заметку", style=discord.ButtonStyle.primary)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        item = PlannerItem(
            guild_id=self.guild_id,
            channel_id=self.channel_id,
            user_id=interaction.user.id,
            kind="note",
            title=self.title,
            body=self.body,
            scheduled_at=None,
            timezone=self.timezone_name,
            recurrence="none",
        )
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with get_session() as session:
            session.add(item)
            await session.commit()
            item_id = item.id
        success = create_embed(title="📝 Заметка сохранена", description=f"Запись #{item_id}")
        success.set_footer(text="Jersey • Systems")
        await interaction.edit_original_response(
            embed=success, view=PlannerCreatedView(self.cog, self.owner_id)
        )
        self.stop()


class PlannerItemModal(discord.ui.Modal, title="Новое напоминание"):
    def __init__(
        self,
        cog: RemindersCog,
        kind: str,
        timezone_name: str,
        back_view: PlannerPanelView | None = None,
    ) -> None:
        modal_titles = {
            "reminder": "Новое напоминание / событие",
            "timer": "Новый таймер",
            "note": "Новая заметка",
        }
        super().__init__(title=modal_titles.get(kind, "Новая запись"), timeout=300)
        self.cog = cog
        self.kind = kind
        self.timezone_name = timezone_name
        self.back_view = back_view
        title_labels = {
            "reminder": "Название напоминания / события",
            "timer": "Название таймера",
            "note": "Название заметки",
        }
        self.title_input = discord.ui.TextInput(
            label=title_labels.get(kind, "Название"), max_length=180
        )
        schedule_labels = {
            "reminder": (
                "Дата и время первого напоминания",
                "завтра 09:00 / 11.12.2026 20:00 / через час",
            ),
            "timer": ("Длительность таймера", "20m / 3h / 1d"),
        }
        if kind != "note":
            label, placeholder = schedule_labels.get(kind, schedule_labels["reminder"])
            self.schedule = discord.ui.TextInput(
                label=label,
                placeholder=placeholder,
                required=True,
                max_length=50,
            )
        self.body = discord.ui.TextInput(
            label="Описание — необязательно",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000,
        )
        self.add_item(self.title_input)
        if kind != "note":
            self.add_item(self.schedule)
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        title = str(self.title_input.value).strip()
        if not title:
            await send_embed(interaction, self.cog.bot, "Текст напоминания не может быть пустым.")
            return
        guild = interaction.guild
        context_channel = interaction.channel
        if (
            guild is None
            or not isinstance(context_channel, discord.TextChannel)
            or not await is_reminders_channel(guild.id, context_channel.id)
        ):
            await send_embed(
                interaction,
                self.cog.bot,
                "Планировщик доступен только в канале, настроенном администратором через `/admin`.",
            )
            return
        schedule_text = str(self.schedule.value).strip() if self.kind != "note" else ""
        body = str(self.body.value).strip()
        if self.kind == "note":
            view = NoteSetupView(
                self.cog,
                interaction.user.id,
                guild.id,
                context_channel.id,
                title,
                body,
                self.timezone_name,
                self.back_view,
            )
            await interaction.response.edit_message(embed=view.build_embed(), view=view)
            return
        default_channel = (
            context_channel if isinstance(context_channel, discord.TextChannel) else None
        )
        view_types = {
            "reminder": ReminderSetupView,
            "timer": TimerSetupView,
        }
        view_type = view_types[self.kind]
        view = view_type(
            self.cog,
            interaction.user.id,
            title,
            schedule_text,
            body,
            self.timezone_name,
            default_channel,
            self.back_view,
        )
        await interaction.response.edit_message(embed=view.build_embed(preview=False), view=view)


class PlannerPanelView(discord.ui.View):
    def build_embed(self) -> discord.Embed:
        embed = create_embed(
            title="🗓️  Планировщик Jersey",
            description=(
                "Создавай заметки, таймеры и напоминания / события. "
                "Таймер отсчитывает заданную длительность (например, 10m), отправляет сигнал "
                "по завершении и по умолчанию запускается один раз. При желании включи "
                "автоперезапуск после каждого сигнала.\n\n"
                "Напоминания задаются датой или временем и могут повторяться по расписанию."
            ),
        )
        embed.set_footer(text="Jersey • Systems")
        return embed

    def __init__(self, cog: RemindersCog, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id
        self.selected_kind = "reminder"
        self.selected_timezone = "Europe/Moscow"
        self.kind_select = PlannerKindSelect(self)
        self.timezone_select = PlannerTimezoneSelect(self, self.selected_timezone)
        self.kind_select.row = 0
        self.timezone_select.row = 1
        self.add_item(self.kind_select)
        self.add_item(self.timezone_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.cog.bot, "Эта панель принадлежит другому участнику.")
        return False

    @discord.ui.button(label="＋ Создать", style=discord.ButtonStyle.primary, row=2)
    async def create_item(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(
            PlannerItemModal(self.cog, self.selected_kind, self.selected_timezone)
        )

    @discord.ui.button(label="Мои записи", style=discord.ButtonStyle.secondary, row=2)
    async def list_items(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild_id is None:
            await send_embed(interaction, self.cog.bot, "Планировщик доступен только на сервере.")
            return
        async with get_session() as session:
            items = (
                await session.exec(
                    select(PlannerItem)
                    .where(
                        PlannerItem.guild_id == interaction.guild_id,
                        PlannerItem.user_id == interaction.user.id,
                        PlannerItem.status != "completed",
                    )
                    .order_by(col(PlannerItem.created_at).desc())
                    .limit(25)
                )
            ).all()
        if not items:
            await interaction.response.edit_message(
                embed=create_embed(title="⏰  Мои записи", description="У тебя пока нет записей."),
                view=self,
            )
            return
        view = PlannerManagerView(self.cog, interaction.user.id, list(items))
        await interaction.response.edit_message(
            embed=_planner_item_embed(items[0]),
            view=view,
        )
