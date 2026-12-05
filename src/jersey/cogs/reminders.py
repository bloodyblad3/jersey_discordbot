from __future__ import annotations

import calendar
import logging
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlmodel import col, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from jersey.database import get_session
from jersey.models import Reminder
from jersey.permissions import is_guild_admin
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


class RemindersCog(commands.Cog):
    remind = app_commands.Group(name="remind", description="Создать и управлять напоминаниями")

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.dispatch_due_reminders.start()

    async def cog_unload(self) -> None:
        self.dispatch_due_reminders.cancel()

    @remind.command(name="create", description="Создать напоминание или ежегодное событие")
    @app_commands.guild_only()
    @app_commands.describe(
        title="Что нужно напомнить? Например: День рождения Саши",
        when="Дата и время: DD.MM.YYYY HH:MM, например 25.12.2026 18:30",
        channel="Куда отправить напоминание; если не выбрать — в текущий канал",
        timezone="Часовой пояс IANA, например Europe/Moscow или Europe/Berlin",
        yearly="Повторять это напоминание каждый год",
    )
    async def create_reminder(
        self,
        interaction: discord.Interaction,
        title: str,
        when: str,
        channel: discord.TextChannel | None = None,
        timezone: str = "UTC",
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
            due, local = parse_reminder_time(when, timezone, yearly=yearly)
        except ValueError as exc:
            await send_embed(interaction, self.bot, f"❌ {exc}")
            return

        reminder = Reminder(
            guild_id=guild.id,
            channel_id=target.id,
            user_id=interaction.user.id,
            title=clean_title,
            remind_at=due,
            timezone=timezone,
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

    @remind.command(name="list", description="Показать твои будущие напоминания")
    @app_commands.guild_only()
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
        embed.set_footer(text="Jersey • Systems  ·  Управление: /remind cancel")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @remind.command(name="cancel", description="Отменить своё напоминание")
    @app_commands.guild_only()
    @app_commands.describe(reminder_id="ID напоминания из ответа после его создания")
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

        embed = create_embed(
            title="⏰  Напоминание",
            description=(
                f"**{discord.utils.escape_markdown(title)}**\n\n"
                "Это событие, которое ты просил не пропустить."
            ),
        )
        embed.set_footer(text="Jersey • Systems  ·  Напоминание для тебя")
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

    @dispatch_due_reminders.before_loop
    async def before_dispatch_due_reminders(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RemindersCog(bot))
