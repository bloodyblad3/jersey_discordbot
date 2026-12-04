from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlmodel import select

from jersey.database import get_session
from jersey.models import Poll, PollVote
from jersey.utils.embeds import JERSEY_RED, send_embed

log = logging.getLogger(__name__)
_POLL_LOCKS: dict[int, asyncio.Lock] = {}


def _poll_lock(poll_id: int) -> asyncio.Lock:
    return _POLL_LOCKS.setdefault(poll_id, asyncio.Lock())


def parse_poll_options(raw: str) -> list[str]:
    """Parse a pipe-separated option list and enforce Discord's component limits."""
    options = [part.strip() for part in raw.split("|") if part.strip()]
    if not 2 <= len(options) <= 10:
        raise ValueError("Укажи от 2 до 10 вариантов, разделяя их символом |.")
    if any(len(option) > 100 for option in options):
        raise ValueError("Каждый вариант должен быть не длиннее 100 символов.")
    if len({option.casefold() for option in options}) != len(options):
        raise ValueError("Варианты голосования не должны повторяться.")
    return options


def _interaction_values(data: Mapping[str, object] | None) -> list[str] | None:
    raw = data.get("values") if data is not None else None
    if not isinstance(raw, list) or not raw or not all(isinstance(item, str) for item in raw):
        return None
    return raw


def build_poll_embed(
    title: str,
    options: list[str],
    counts: list[int],
    *,
    ends_at: datetime | None,
    closed: bool,
) -> discord.Embed:
    total = sum(counts)
    lines: list[str] = []
    for index, option in enumerate(options):
        count = counts[index] if index < len(counts) else 0
        percentage = (count / total * 100) if total else 0.0
        filled = round(percentage / 10)
        bar = "█" * filled + "░" * (10 - filled)
        lines.append(f"**{index + 1}. {option}**\n{bar}  `{count}` · {percentage:.0f}%")
    embed = discord.Embed(
        title=title,
        description="\n\n".join(lines),
        color=JERSEY_RED,
    )
    embed.add_field(name="Голосов", value=f"`{total}`", inline=True)
    if closed:
        embed.add_field(name="Статус", value="Голосование завершено", inline=True)
    elif ends_at is not None:
        timestamp = int(ends_at.replace(tzinfo=UTC).timestamp())
        embed.add_field(name="Завершение", value=f"<t:{timestamp}:R>", inline=True)
    else:
        embed.add_field(name="Статус", value="Без ограничения по времени", inline=True)
    embed.set_footer(text="Можно изменить свой голос, выбрав другие варианты.")
    return embed


def _vote_counts(options: list[str], votes: list[PollVote]) -> list[int]:
    counts = [0 for _ in options]
    for vote in votes:
        try:
            selected = json.loads(vote.choices_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(selected, list):
            continue
        for value in selected:
            if isinstance(value, int) and 0 <= value < len(counts):
                counts[value] += 1
    return counts


class PollSelect(discord.ui.Select):
    def __init__(
        self,
        bot: commands.Bot,
        poll_id: int,
        options: list[str],
        allow_multiple: bool,
    ) -> None:
        self.bot = bot
        self.poll_id = poll_id
        self.poll_options = options
        super().__init__(
            placeholder="Выбери вариант или варианты голосования",
            min_values=1,
            max_values=len(options) if allow_multiple else 1,
            options=[
                discord.SelectOption(label=option, value=str(index))
                for index, option in enumerate(options)
            ],
            custom_id=f"jersey:poll:{poll_id}",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selected_values = _interaction_values(interaction.data)
        if selected_values is None:
            await send_embed(interaction, self.bot, "❌ Не удалось прочитать твой выбор.")
            return
        try:
            selected = sorted({int(value) for value in selected_values})
        except ValueError:
            await send_embed(interaction, self.bot, "❌ В голосовании получен неизвестный вариант.")
            return
        if not selected or any(index < 0 or index >= len(self.poll_options) for index in selected):
            await send_embed(interaction, self.bot, "❌ Выбранный вариант больше не существует.")
            return
        if interaction.guild_id is None:
            await send_embed(interaction, self.bot, "Голосовать можно только на сервере.")
            return

        async with _poll_lock(self.poll_id):
            async with get_session() as session:
                poll = (await session.exec(select(Poll).where(Poll.id == self.poll_id))).first()
                if poll is None:
                    await send_embed(interaction, self.bot, "Это голосование больше не найдено.")
                    return

                now = datetime.now(UTC).replace(tzinfo=None)
                if poll.is_closed or (poll.ends_at is not None and poll.ends_at <= now):
                    if not poll.is_closed:
                        poll.is_closed = True
                        session.add(poll)
                        await session.commit()
                    votes = (
                        await session.exec(select(PollVote).where(PollVote.poll_id == self.poll_id))
                    ).all()
                    options = json.loads(poll.options_json)
                    embed = build_poll_embed(
                        poll.title,
                        options,
                        _vote_counts(options, votes),
                        ends_at=poll.ends_at,
                        closed=True,
                    )
                    await interaction.response.edit_message(embed=embed, view=None)
                    await send_embed(interaction, self.bot, "Голосование уже завершено.")
                    return

                if not poll.allow_multiple and len(selected) != 1:
                    await send_embed(
                        interaction,
                        self.bot,
                        "В этом голосовании можно выбрать только один вариант.",
                    )
                    return

                vote = (
                    await session.exec(
                        select(PollVote).where(
                            PollVote.poll_id == self.poll_id,
                            PollVote.user_id == interaction.user.id,
                        )
                    )
                ).first()
                if vote is None:
                    vote = PollVote(
                        poll_id=self.poll_id,
                        user_id=interaction.user.id,
                        choices_json=json.dumps(selected),
                    )
                else:
                    vote.choices_json = json.dumps(selected)
                session.add(vote)
                await session.commit()

                votes = (
                    await session.exec(select(PollVote).where(PollVote.poll_id == self.poll_id))
                ).all()
                options = json.loads(poll.options_json)
                counts = _vote_counts(options, votes)
                embed = build_poll_embed(
                    poll.title,
                    options,
                    counts,
                    ends_at=poll.ends_at,
                    closed=False,
                )
                next_view = PollView(
                    self.bot,
                    self.poll_id,
                    options,
                    poll.allow_multiple,
                )

        await interaction.response.edit_message(embed=embed, view=next_view)
        await send_embed(
            interaction, self.bot, "✅ Твой голос учтён. Его можно изменить в любой момент."
        )


class PollView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        poll_id: int,
        options: list[str],
        allow_multiple: bool,
    ) -> None:
        super().__init__(timeout=None)
        self.add_item(PollSelect(bot, poll_id, options, allow_multiple))


class PollsCog(commands.Cog):
    poll = app_commands.Group(name="poll", description="Создать голосование или посмотреть его")

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        async with get_session() as session:
            active = (await session.exec(select(Poll).where(Poll.is_closed.is_(False)))).all()
        for poll in active:
            if poll.id is None or poll.message_id is None:
                continue
            try:
                options = json.loads(poll.options_json)
                if isinstance(options, list) and options:
                    self.bot.add_view(
                        PollView(self.bot, poll.id, options, poll.allow_multiple),
                        message_id=poll.message_id,
                    )
            except (TypeError, json.JSONDecodeError):
                log.exception("Invalid options for poll %s", poll.id)
        self.expire_due_polls.start()

    async def cog_unload(self) -> None:
        self.expire_due_polls.cancel()

    @poll.command(name="create", description="Создать настраиваемое голосование")
    @app_commands.guild_only()
    async def create_poll(
        self,
        interaction: discord.Interaction,
        title: str,
        options: str,
        channel: discord.TextChannel,
        duration_hours: app_commands.Range[int, 0, 720] = 24,
        allow_multiple: bool = False,
    ) -> None:
        guild = interaction.guild
        if guild is None or channel.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выбери текстовый канал этого сервера.")
            return
        clean_title = title.strip()
        if not clean_title or len(clean_title) > 200:
            await send_embed(
                interaction, self.bot, "Название должно содержать от 1 до 200 символов."
            )
            return
        try:
            parsed_options = parse_poll_options(options)
        except ValueError as exc:
            await send_embed(interaction, self.bot, str(exc))
            return

        ends_at = (
            datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=duration_hours)
            if duration_hours > 0
            else None
        )
        await interaction.response.defer(ephemeral=True)
        message: discord.Message | None = None
        poll_id: int | None = None
        try:
            async with get_session() as session:
                poll = Poll(
                    guild_id=guild.id,
                    channel_id=channel.id,
                    message_id=None,
                    creator_id=interaction.user.id,
                    title=clean_title,
                    options_json=json.dumps(parsed_options, ensure_ascii=False),
                    allow_multiple=allow_multiple,
                    ends_at=ends_at,
                )
                session.add(poll)
                await session.flush()
                if poll.id is None:
                    raise RuntimeError("Poll ID was not generated")
                poll_id = poll.id
                embed = build_poll_embed(
                    clean_title,
                    parsed_options,
                    [0 for _ in parsed_options],
                    ends_at=ends_at,
                    closed=False,
                )
                view = PollView(self.bot, poll_id, parsed_options, allow_multiple)
                message = await channel.send(
                    embed=embed,
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                poll.message_id = message.id
                await session.commit()
        except Exception:
            log.exception("Could not create poll in guild %s", guild.id)
            if message is not None:
                try:
                    await message.delete()
                except discord.HTTPException:
                    log.exception("Could not remove orphan poll message %s", message.id)
            await send_embed(interaction, self.bot, "❌ Не удалось создать голосование.")
            return

        if poll_id is not None and message is not None:
            self.bot.add_view(view, message_id=message.id)
            await send_embed(
                interaction,
                self.bot,
                f"✅ Голосование опубликовано: {message.jump_url}",
            )

    @poll.command(name="close", description="Завершить своё голосование досрочно")
    @app_commands.guild_only()
    async def close_poll(self, interaction: discord.Interaction, poll_id: int) -> None:
        guild = interaction.guild
        if guild is None:
            return
        async with _poll_lock(poll_id):
            async with get_session() as session:
                poll = (
                    await session.exec(
                        select(Poll).where(Poll.id == poll_id, Poll.guild_id == guild.id)
                    )
                ).first()
                if poll is None:
                    await send_embed(interaction, self.bot, "Голосование не найдено.")
                    return
                is_admin = isinstance(interaction.user, discord.Member) and (
                    interaction.user.guild_permissions.manage_guild
                )
                if poll.creator_id != interaction.user.id and not is_admin:
                    await send_embed(
                        interaction,
                        self.bot,
                        "Закрыть это голосование может его автор или администратор.",
                    )
                    return
                poll.is_closed = True
                session.add(poll)
                await session.commit()
                channel_id = poll.channel_id
                message_id = poll.message_id
                options = json.loads(poll.options_json)
                votes = (
                    await session.exec(select(PollVote).where(PollVote.poll_id == poll_id))
                ).all()
                embed = build_poll_embed(
                    poll.title,
                    options,
                    _vote_counts(options, votes),
                    ends_at=poll.ends_at,
                    closed=True,
                )
        if message_id is not None:
            channel = self.bot.get_channel(channel_id)
            if isinstance(channel, discord.TextChannel):
                try:
                    message = await channel.fetch_message(message_id)
                    await message.edit(embed=embed, view=None)
                except discord.HTTPException:
                    log.exception("Could not close poll message %s", message_id)
        await send_embed(interaction, self.bot, "✅ Голосование завершено.")

    @tasks.loop(seconds=30)
    async def expire_due_polls(self) -> None:
        now = datetime.now(UTC).replace(tzinfo=None)
        async with get_session() as session:
            due = (
                await session.exec(
                    select(Poll).where(
                        Poll.is_closed.is_(False),
                        Poll.ends_at.is_not(None),
                        Poll.ends_at <= now,
                    )
                )
            ).all()
            poll_ids = [poll.id for poll in due if poll.id is not None]
        for poll_id in poll_ids:
            async with _poll_lock(poll_id):
                async with get_session() as session:
                    poll = (await session.exec(select(Poll).where(Poll.id == poll_id))).first()
                    if poll is None or poll.is_closed or poll.ends_at is None or poll.ends_at > now:
                        continue
                    poll.is_closed = True
                    session.add(poll)
                    votes = (
                        await session.exec(select(PollVote).where(PollVote.poll_id == poll_id))
                    ).all()
                    options = json.loads(poll.options_json)
                    embed = build_poll_embed(
                        poll.title,
                        options,
                        _vote_counts(options, votes),
                        ends_at=poll.ends_at,
                        closed=True,
                    )
                    channel_id = poll.channel_id
                    message_id = poll.message_id
                    await session.commit()
                if message_id is None:
                    continue
                channel = self.bot.get_channel(channel_id)
                if not isinstance(channel, discord.TextChannel):
                    continue
                try:
                    message = await channel.fetch_message(message_id)
                    await message.edit(embed=embed, view=None)
                except discord.HTTPException:
                    log.exception("Could not expire poll %s", poll_id)

    @expire_due_polls.before_loop
    async def before_expire_due_polls(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PollsCog(bot))
