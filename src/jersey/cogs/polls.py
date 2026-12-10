from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import col, select, update

from jersey.database import get_session
from jersey.models import GuildChannelConfig, Poll, PollVote
from jersey.permissions import is_guild_admin
from jersey.services.keyed_lock import KeyedLockPool
from jersey.services.tasks import cancel_loop, continue_loop_on_error
from jersey.utils.embeds import create_embed, send_embed
from jersey.utils.json_data import load_json_int_list, load_json_string_list

log = logging.getLogger(__name__)
_POLL_LOCKS: KeyedLockPool[int] = KeyedLockPool()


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


def _poll_vote_upsert(poll_id: int, user_id: int, selected: list[int]):
    statement = sqlite_insert(PollVote).values(
        poll_id=poll_id,
        user_id=user_id,
        choices_json=json.dumps(selected),
    )
    return statement.on_conflict_do_update(
        index_elements=["poll_id", "user_id"],
        set_={"choices_json": statement.excluded.choices_json},
    )


def _interaction_values(data: Mapping[str, object] | None) -> list[str] | None:
    raw = data.get("values") if data is not None else None
    if not isinstance(raw, list) or not raw or not all(isinstance(item, str) for item in raw):
        return None
    return raw


def _poll_timestamp(value: datetime) -> int:
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return int(aware.timestamp())


def build_poll_embed(
    title: str,
    options: list[str],
    counts: list[int],
    *,
    ends_at: datetime | None,
    closed: bool,
    creator_id: int | None = None,
    created_at: datetime | None = None,
    allow_multiple: bool = False,
    response_count: int | None = None,
) -> discord.Embed:
    selections_total = sum(counts)
    responses = response_count if response_count is not None else selections_total
    lines: list[str] = []
    markers = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟")
    for index, option in enumerate(options):
        count = counts[index] if index < len(counts) else 0
        percentage = (count / selections_total * 100) if selections_total else 0.0
        filled = round(percentage / 10)
        bar = "▰" * filled + "▱" * (10 - filled)
        marker = markers[index] if index < len(markers) else f"**{index + 1}.**"
        lines.append(
            f"{marker} **{discord.utils.escape_markdown(option)}**\n"
            f"{bar}  {count} · **{percentage:.0f}%**"
        )
    embed = create_embed(
        title=f"📊  {title}",
        description="\n\n".join(lines) or "Варианты голосования недоступны.",
    )
    embed.add_field(name="Участников", value=f"**{responses}**", inline=True)
    if allow_multiple:
        embed.add_field(name="Выборов", value=f"**{selections_total}**", inline=True)
    if creator_id is not None:
        embed.add_field(name="Автор", value=f"<@{creator_id}>", inline=True)
    if created_at is not None:
        embed.add_field(
            name="Создано",
            value=f"<t:{_poll_timestamp(created_at)}:f>",
            inline=True,
        )
    if ends_at is not None:
        embed.add_field(
            name="Завершение",
            value=f"<t:{_poll_timestamp(ends_at)}:F>\n<t:{_poll_timestamp(ends_at)}:R>",
            inline=True,
        )
    embed.add_field(
        name="Статус",
        value="🔒 Завершено" if closed else "🟢 Открыто",
        inline=True,
    )
    if closed:
        valid_counts = [
            counts[index] if index < len(counts) else 0 for index in range(len(options))
        ]
        highest = max(valid_counts, default=0)
        if highest <= 0:
            result = "Голосов нет"
        else:
            winners = [
                discord.utils.escape_markdown(options[index])
                for index, count in enumerate(valid_counts)
                if count == highest
            ]
            if len(winners) == 1:
                result = f"🏆 **{winners[0]}** · {highest}"
            else:
                result = f"🤝 **Ничья:** {' / '.join(winners)} · {highest}"
        embed.add_field(name="🏆 Итог", value=result, inline=False)
    embed.set_footer(text="Jersey • Systems")
    return embed


def _vote_counts(options: list[str], votes: Sequence[PollVote]) -> list[int]:
    counts = [0 for _ in options]
    for vote in votes:
        selected = load_json_int_list(
            vote.choices_json,
            min_items=1,
            max_items=len(counts),
            max_value=len(counts) - 1,
            unique=True,
        )
        for value in selected:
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

        async with _POLL_LOCKS.hold(self.poll_id):
            async with get_session() as session:
                poll = (
                    await session.exec(
                        select(Poll).where(
                            Poll.id == self.poll_id,
                            Poll.guild_id == interaction.guild_id,
                        )
                    )
                ).first()
                if poll is None:
                    await send_embed(interaction, self.bot, "Это голосование больше не найдено.")
                    return

                options = load_json_string_list(
                    poll.options_json,
                    min_items=2,
                    max_items=10,
                    max_item_length=100,
                    unique=True,
                )
                if not options:
                    log.error("Invalid options for poll %s", poll.id)
                    await send_embed(
                        interaction,
                        self.bot,
                        "Конфигурация голосования повреждена. Обратитесь к администратору.",
                    )
                    return
                now = datetime.now(UTC)
                if poll.is_closed or (poll.ends_at is not None and poll.ends_at <= now):
                    if not poll.is_closed:
                        poll.is_closed = True
                        session.add(poll)
                        await session.commit()
                    votes = (
                        await session.exec(select(PollVote).where(PollVote.poll_id == self.poll_id))
                    ).all()
                    embed = build_poll_embed(
                        poll.title,
                        options,
                        _vote_counts(options, votes),
                        ends_at=poll.ends_at,
                        closed=True,
                        creator_id=poll.creator_id,
                        created_at=poll.created_at,
                        allow_multiple=poll.allow_multiple,
                        response_count=len(votes),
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

                await session.execute(
                    _poll_vote_upsert(self.poll_id, interaction.user.id, selected)
                )
                await session.commit()

                votes = (
                    await session.exec(select(PollVote).where(PollVote.poll_id == self.poll_id))
                ).all()
                counts = _vote_counts(options, votes)
                embed = build_poll_embed(
                    poll.title,
                    options,
                    counts,
                    ends_at=poll.ends_at,
                    closed=False,
                    creator_id=poll.creator_id,
                    created_at=poll.created_at,
                    allow_multiple=poll.allow_multiple,
                    response_count=len(votes),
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


class PollBrowserView(discord.ui.View):
    def __init__(self, polls: list[Poll]) -> None:
        super().__init__(timeout=180)
        self.polls = polls
        self.page = 0
        self._refresh_buttons()

    def _refresh_buttons(self) -> None:
        self.previous.disabled = self.page == 0
        self.next.disabled = (self.page + 1) * 5 >= len(self.polls)

    def build_embed(self) -> discord.Embed:
        current = self.polls[self.page * 5 : self.page * 5 + 5]
        lines = []
        for poll in current:
            status = "🟢 Активно" if not poll.is_closed else "⚫ Завершено"
            created = int(poll.created_at.timestamp())
            message_id = str(poll.message_id) if poll.message_id is not None else "не опубликовано"
            lines.append(
                f"**#{poll.id} · {discord.utils.escape_markdown(poll.title)}**\n"
                f"Статус: {status} · Канал: <#{poll.channel_id}>\n"
                f"Автор: <@{poll.creator_id}> · Создано: <t:{created}:f>\n"
                f"ID сообщения: `{message_id}`"
            )
        embed = create_embed(
            title="📊  Голосования сервера",
            description="\n\n".join(lines) or "Здесь пока нет голосований.",
        )
        embed.set_footer(text="Jersey • Systems")
        return embed

    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = max(0, self.page - 1)
        self._refresh_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Далее", style=discord.ButtonStyle.primary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if (self.page + 1) * 5 < len(self.polls):
            self.page += 1
        self._refresh_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


class LegacyPollCreationModal(discord.ui.Modal, title="Создать голосование"):
    title_input = discord.ui.TextInput(label="Вопрос", max_length=200)
    options_input = discord.ui.TextInput(
        label="Варианты через | (от 2 до 10)",
        style=discord.TextStyle.paragraph,
        max_length=1000,
    )
    duration_input = discord.ui.TextInput(
        label="Длительность в часах (0 = без срока)", default="24", max_length=3
    )
    multiple_input = discord.ui.TextInput(
        label="Несколько вариантов? yes / no", default="no", max_length=3
    )

    def __init__(self, cog: PollsCog, back_view: PollPanelView | None = None) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.back_view = back_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        if interaction.guild is None or not isinstance(
            channel, (discord.TextChannel, discord.Thread)
        ):
            await send_embed(
                interaction,
                self.cog.bot,
                "Создавать голосования можно только в текстовом канале сервера.",
            )
            return
        try:
            duration = int(str(self.duration_input.value).strip())
            if not 0 <= duration <= 720:
                raise ValueError
            options = parse_poll_options(str(self.options_input.value))
        except ValueError:
            await send_embed(
                interaction, self.cog.bot, "Проверь варианты и длительность: от 0 до 720 часов."
            )
            return
        multiple_raw = str(self.multiple_input.value).strip().casefold()
        if multiple_raw not in {"yes", "no", "да", "нет"}:
            await send_embed(
                interaction, self.cog.bot, "Для нескольких вариантов укажи yes или no."
            )
            return
        await self.cog.publish_poll(
            interaction,
            channel,
            str(self.title_input.value).strip(),
            options,
            duration,
            multiple_raw in {"yes", "да"},
        )


class PollAdminSelect(discord.ui.Select):
    def __init__(self, view: PollAdminView, polls: list[Poll]) -> None:
        self.admin_view = view
        options = [
            discord.SelectOption(
                label=f"#{poll.id} · {poll.title}"[:100],
                value=str(poll.id),
                description=("Завершено" if poll.is_closed else "Активно")
                + f" · <#{poll.channel_id}>",
                default=poll.id == view.selected_poll_id,
            )
            for poll in polls[:25]
            if poll.id is not None
        ]
        super().__init__(
            placeholder="Выбери голосование для управления",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    def sync_selection(self, selected_poll_id: int) -> None:
        for option in self.options:
            option.default = option.value == str(selected_poll_id)
        poll = self.admin_view.polls.get(selected_poll_id)
        if poll is not None:
            self.placeholder = f"Выбрано: #{selected_poll_id} · {poll.title}"[:150]

    async def callback(self, interaction: discord.Interaction) -> None:
        self.admin_view.selected_poll_id = int(self.values[0])
        self.sync_selection(self.admin_view.selected_poll_id)
        poll = self.admin_view.polls.get(self.admin_view.selected_poll_id)
        if poll is None:
            await send_embed(interaction, self.admin_view.cog.bot, "Голосование не найдено.")
            return
        await interaction.response.edit_message(
            embed=self.admin_view.build_embed(poll),
            view=self.view,
        )


class PollAdminView(discord.ui.View):
    def __init__(
        self,
        cog: PollsCog,
        owner_id: int,
        guild_id: int,
        polls: list[Poll],
        back_view: PollPanelView | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.back_view = back_view or PollPanelView(cog, owner_id, True)
        self.polls = {int(poll.id): poll for poll in polls if poll.id is not None}
        self.selected_poll_id = next(iter(self.polls), None)
        self.add_item(PollAdminSelect(self, polls))

    def build_embed(self, poll: Poll) -> discord.Embed:
        status = "🔒 Завершено" if poll.is_closed else "🟢 Активно"
        lines = [
            f"**Статус:** {status}",
            f"**Автор:** <@{poll.creator_id}>",
            f"**Канал:** <#{poll.channel_id}>",
            f"**Создано:** <t:{_poll_timestamp(poll.created_at)}:F>",
        ]
        if poll.ends_at is not None:
            lines.append(f"**Завершение:** <t:{_poll_timestamp(poll.ends_at)}:F>")
        embed = create_embed(
            title=f"🛠️  #{poll.id} · {discord.utils.escape_markdown(poll.title)}",
            description="\n".join(lines),
        )
        embed.set_footer(text="Jersey • Systems")
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.user.id == self.owner_id
            and interaction.guild_id == self.guild_id
            and is_guild_admin(interaction)
        ):
            return True
        await send_embed(
            interaction, self.cog.bot, "Эта панель доступна только открывшему её администратору."
        )
        return False

    async def _get_selected_poll(self, interaction: discord.Interaction) -> Poll | None:
        if self.selected_poll_id is None:
            await send_embed(interaction, self.cog.bot, "Сначала выбери голосование.")
            return None
        async with get_session() as session:
            poll = (
                await session.exec(
                    select(Poll).where(
                        Poll.id == self.selected_poll_id,
                        Poll.guild_id == self.guild_id,
                    )
                )
            ).first()
        if poll is None:
            await send_embed(interaction, self.cog.bot, "Голосование не найдено.")
        return poll

    @discord.ui.button(label="← Назад к опросам", style=discord.ButtonStyle.secondary, row=2)
    async def back_to_polls(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.edit_message(
            embed=self.back_view.build_home_embed(), view=self.back_view
        )

    @discord.ui.button(label="📊 Результаты", style=discord.ButtonStyle.secondary, row=1)
    async def show_results(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        poll = await self._get_selected_poll(interaction)
        if poll is None:
            return
        async with get_session() as session:
            votes = (await session.exec(select(PollVote).where(PollVote.poll_id == poll.id))).all()
        options = load_json_string_list(
            poll.options_json,
            min_items=2,
            max_items=10,
            max_item_length=100,
            unique=True,
        )
        embed = build_poll_embed(
            poll.title,
            options,
            _vote_counts(options, votes),
            ends_at=poll.ends_at,
            closed=poll.is_closed,
            creator_id=poll.creator_id,
            created_at=poll.created_at,
            allow_multiple=poll.allow_multiple,
            response_count=len(votes),
        )
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="🔒 Завершить", style=discord.ButtonStyle.danger, row=1)
    async def close_selected(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        poll = await self._get_selected_poll(interaction)
        if poll is None:
            return
        if poll.is_closed:
            await send_embed(interaction, self.cog.bot, "Это голосование уже завершено.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with _POLL_LOCKS.hold(int(poll.id or 0)):
            async with get_session() as session:
                current = (
                    await session.exec(
                        select(Poll).where(
                            Poll.id == poll.id,
                            Poll.guild_id == self.guild_id,
                        )
                    )
                ).first()
                if current is None or current.is_closed:
                    await interaction.followup.send(
                        embed=create_embed(title="Голосование уже завершено"),
                        ephemeral=True,
                    )
                    return
                claimed = await session.exec(
                    update(Poll)
                    .where(
                        col(Poll.id) == poll.id,
                        col(Poll.guild_id) == self.guild_id,
                        col(Poll.is_closed).is_(False),
                    )
                    .values(is_closed=True)
                    .returning(col(Poll.id))
                )
                if claimed.scalar_one_or_none() is None:
                    await interaction.followup.send(
                        embed=create_embed(title="Голосование уже завершено"),
                        ephemeral=True,
                    )
                    return
                current.is_closed = True
                votes = (
                    await session.exec(select(PollVote).where(PollVote.poll_id == current.id))
                ).all()
                options = load_json_string_list(
                    current.options_json,
                    min_items=2,
                    max_items=10,
                    max_item_length=100,
                    unique=True,
                )
                embed = build_poll_embed(
                    current.title,
                    options,
                    _vote_counts(options, votes),
                    ends_at=current.ends_at,
                    closed=True,
                    creator_id=current.creator_id,
                    created_at=current.created_at,
                    allow_multiple=current.allow_multiple,
                    response_count=len(votes),
                )
                channel_id, message_id = current.channel_id, current.message_id
                await session.commit()
            if message_id is not None:
                channel = self.cog.bot.get_channel(channel_id)
                if isinstance(channel, (discord.TextChannel, discord.Thread)):
                    try:
                        message = await channel.fetch_message(message_id)
                        await message.edit(embed=embed, view=None)
                    except discord.HTTPException:
                        log.exception("Could not update admin-closed poll %s", current.id)
        await interaction.followup.send(
            embed=create_embed(
                title="✅  Голосование завершено",
                description=f"Опрос #{poll.id} закрыт. Победитель отображён в исходном сообщении.",
            ),
            ephemeral=True,
        )


class PollPanelView(discord.ui.View):
    def __init__(self, cog: PollsCog, owner_id: int, is_admin: bool) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id
        self.is_admin = is_admin
        self.is_home = True
        self.admin_tools.disabled = not is_admin

    def build_home_embed(self) -> discord.Embed:
        embed = create_embed(
            title="📊  Панель голосований",
            description=(
                "Создавай голосования через форму, просматривай свои опросы и управляй ими. "
                "Голос можно изменить повторным выбором. Завершённые результаты остаются доступны."
            ),
        )
        embed.set_footer(text="Jersey • Systems")
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.cog.bot, "Эта панель принадлежит другому участнику.")
        return False

    @discord.ui.button(label="＋ Создать голосование", style=discord.ButtonStyle.primary, row=0)
    async def create_poll(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(PollCreationModal(self.cog, self))

    @discord.ui.button(label="Мои голосования", style=discord.ButtonStyle.secondary, row=0)
    async def my_polls(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild_id is None:
            await send_embed(interaction, self.cog.bot, "Голосования доступны только на сервере.")
            return
        async with get_session() as session:
            polls = (
                await session.exec(
                    select(Poll)
                    .where(
                        Poll.guild_id == interaction.guild_id,
                        Poll.creator_id == interaction.user.id,
                    )
                    .order_by(col(Poll.created_at).desc())
                    .limit(10)
                )
            ).all()
        if not polls:
            await interaction.response.edit_message(
                embed=create_embed(
                    title="📊  Мои голосования", description="У тебя пока нет голосований."
                ),
                view=self,
            )
            return
        lines = []
        for poll in polls:
            status = "🟢 Открыто" if not poll.is_closed else "⚫ Завершено"
            when = f" · <t:{_poll_timestamp(poll.ends_at)}:R>" if poll.ends_at else ""
            lines.append(
                f"**#{poll.id} · {discord.utils.escape_markdown(poll.title)}**\n"
                f"{status} · <#{poll.channel_id}>{when}"
            )
        embed = create_embed(title="📊  Твои голосования", description="\n\n".join(lines))
        embed.set_footer(text="Jersey • Systems")
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="🛠️ Управление сервером", style=discord.ButtonStyle.secondary, row=1)
    async def admin_tools(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not self.is_admin or not is_guild_admin(interaction):
            await send_embed(
                interaction, self.cog.bot, "Для этого раздела нужны права администратора."
            )
            return
        if interaction.guild_id is None:
            await send_embed(interaction, self.cog.bot, "Панель доступна только на сервере.")
            return
        async with get_session() as session:
            polls = (
                await session.exec(
                    select(Poll)
                    .where(Poll.guild_id == interaction.guild_id)
                    .order_by(col(Poll.created_at).desc())
                    .limit(25)
                )
            ).all()
        if not polls:
            await send_embed(interaction, self.cog.bot, "На сервере пока нет голосований.")
            return
        view = PollAdminView(
            self.cog, interaction.user.id, interaction.guild_id, list(polls), back_view=self
        )
        selected = view.polls.get(view.selected_poll_id) if view.selected_poll_id else None
        await interaction.response.edit_message(
            embed=view.build_embed(selected) if selected else create_embed(title="Голосования"),
            view=view,
        )


class PollsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _detach_deleted_poll_messages(self, message_ids: list[int]) -> None:
        if not message_ids:
            return
        try:
            async with get_session() as session:
                polls = (
                    await session.exec(select(Poll).where(col(Poll.message_id).in_(message_ids)))
                ).all()
                for poll in polls:
                    poll.message_id = None
                    poll.is_closed = True
                    session.add(poll)
                if polls:
                    await session.commit()
        except Exception:
            log.exception("Could not detach deleted poll message references")

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self._detach_deleted_poll_messages([payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        await self._detach_deleted_poll_messages(list(payload.message_ids))

    async def cog_load(self) -> None:
        async with get_session() as session:
            polls = (await session.exec(select(Poll))).all()
        active = [poll for poll in polls if not poll.is_closed]
        for poll in active:
            if poll.id is None or poll.message_id is None:
                continue
            options = load_json_string_list(
                poll.options_json,
                min_items=2,
                max_items=10,
                max_item_length=100,
                unique=True,
            )
            if not options:
                log.error("Invalid options for poll %s", poll.id)
                continue
            self.bot.add_view(
                PollView(self.bot, poll.id, options, poll.allow_multiple),
                message_id=poll.message_id,
            )
        self.expire_due_polls.start()

    async def cog_unload(self) -> None:
        await cancel_loop(self.expire_due_polls)

    async def publish_poll(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | discord.Thread,
        title: str,
        options: list[str],
        duration_hours: int,
        allow_multiple: bool,
    ) -> None:
        guild = interaction.guild
        if guild is None or channel.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выбери текстовый канал этого сервера.")
            return
        async with get_session() as session:
            config = await session.get(GuildChannelConfig, guild.id)
        if config is None or config.polls_channel_id != channel.id:
            await send_embed(
                interaction,
                self.bot,
                "Публикация разрешена только в канале голосований, "
                "который настроен через `/admin` → Polls.",
            )
            return
        clean_title = title.strip()
        if not clean_title or len(clean_title) > 200:
            await send_embed(
                interaction, self.bot, "Название должно содержать от 1 до 200 символов."
            )
            return
        ends_at = datetime.now(UTC) + timedelta(hours=duration_hours) if duration_hours else None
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
                    options_json=json.dumps(options, ensure_ascii=False),
                    allow_multiple=allow_multiple,
                    ends_at=ends_at,
                )
                session.add(poll)
                await session.flush()
                if poll.id is None:
                    raise RuntimeError("Poll ID was not generated")
                poll_id = poll.id
                view = PollView(self.bot, poll_id, options, allow_multiple)
                message = await channel.send(
                    embed=build_poll_embed(
                        clean_title,
                        options,
                        [0] * len(options),
                        ends_at=ends_at,
                        closed=False,
                        creator_id=poll.creator_id,
                        created_at=poll.created_at,
                        allow_multiple=poll.allow_multiple,
                        response_count=0,
                    ),
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                poll.message_id = message.id
                await session.commit()
        except Exception:
            log.exception("Could not create poll from panel in guild %s", guild.id)
            if message is not None:
                try:
                    await message.delete()
                except discord.HTTPException:
                    log.exception("Could not remove orphan poll message %s", message.id)
            await interaction.edit_original_response(
                embed=create_embed(title="❌ Не удалось создать голосование"), view=None
            )
            return
        if poll_id is not None and message is not None:
            self.bot.add_view(
                PollView(self.bot, poll_id, options, allow_multiple), message_id=message.id
            )
            success_embed = create_embed(
                title="✅ Голосование опубликовано",
                description=f"Голосование #{poll_id} создано: {message.jump_url}",
            )
            success_embed.set_footer(text="Jersey • Systems")
            await interaction.edit_original_response(embed=success_embed, view=None)

    @app_commands.command(name="poll", description="Открыть панель голосований")
    @app_commands.guild_only()
    async def poll_panel(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await send_embed(interaction, self.bot, "Голосования доступны только на сервере.")
            return
        async with get_session() as session:
            config = await session.get(GuildChannelConfig, interaction.guild_id)
        if config is None or config.polls_channel_id != interaction.channel_id:
            await send_embed(
                interaction,
                self.bot,
                "⛔ Канал голосований не настроен или команда вызвана не в нём. "
                "Администратор может выбрать канал в `/admin` → Polls.",
            )
            return
        admin = isinstance(interaction.user, discord.Member) and is_guild_admin(interaction)
        view = PollPanelView(self, interaction.user.id, admin)
        await interaction.response.send_message(
            embed=view.build_home_embed(),
            view=view,
            ephemeral=True,
        )

    async def poll_results(self, interaction: discord.Interaction, poll_id: int) -> None:
        if interaction.guild_id is None:
            return
        async with get_session() as session:
            poll = (
                await session.exec(
                    select(Poll).where(Poll.id == poll_id, Poll.guild_id == interaction.guild_id)
                )
            ).first()
            if poll is None:
                await send_embed(interaction, self.bot, "Голосование не найдено.")
                return
            options = load_json_string_list(
                poll.options_json, min_items=2, max_items=10, max_item_length=100, unique=True
            )
            votes = (await session.exec(select(PollVote).where(PollVote.poll_id == poll_id))).all()
            embed = build_poll_embed(
                poll.title,
                options,
                _vote_counts(options, votes),
                ends_at=poll.ends_at,
                closed=poll.is_closed,
                creator_id=poll.creator_id,
                created_at=poll.created_at,
                allow_multiple=poll.allow_multiple,
                response_count=len(votes),
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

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
        async with get_session() as session:
            config = await session.get(GuildChannelConfig, guild.id)
        if config is None or config.polls_channel_id != channel.id:
            await send_embed(
                interaction,
                self.bot,
                "Публикация разрешена только в канале голосований, "
                "который настроен через `/admin` → Polls.",
            )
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
            datetime.now(UTC) + timedelta(hours=duration_hours) if duration_hours > 0 else None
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
                    creator_id=poll.creator_id,
                    created_at=poll.created_at,
                    allow_multiple=poll.allow_multiple,
                    response_count=0,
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
                f"✅ Голосование `#{poll_id}` опубликовано: {message.jump_url}",
            )

    async def list_polls(
        self,
        interaction: discord.Interaction,
        status: app_commands.Choice[str],
        order: app_commands.Choice[str],
    ) -> None:
        if interaction.guild_id is None:
            return
        async with get_session() as session:
            polls = (
                await session.exec(select(Poll).where(Poll.guild_id == interaction.guild_id))
            ).all()
        if status.value == "active":
            polls = [poll for poll in polls if not poll.is_closed]
        elif status.value == "closed":
            polls = [poll for poll in polls if poll.is_closed]
        keys = {
            "newest": lambda p: (p.created_at, p.id or 0),
            "oldest": lambda p: (p.created_at, p.id or 0),
            "id_asc": lambda p: (p.id or 0,),
            "id_desc": lambda p: (p.id or 0,),
        }
        polls = sorted(polls, key=keys[order.value], reverse=order.value in {"newest", "id_desc"})
        view = PollBrowserView(polls)
        await interaction.response.send_message(embed=view.build_embed(), view=view, ephemeral=True)

    async def close_poll(self, interaction: discord.Interaction, poll_id: int) -> None:
        guild = interaction.guild
        if guild is None:
            return
        async with _POLL_LOCKS.hold(poll_id):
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
                    is_guild_admin(interaction)
                )
                if poll.creator_id != interaction.user.id and not is_admin:
                    await send_embed(
                        interaction,
                        self.bot,
                        "Закрыть это голосование может его автор или администратор.",
                    )
                    return
                if poll.is_closed:
                    await send_embed(interaction, self.bot, "Это голосование уже завершено.")
                    return
                closed = await session.exec(
                    update(Poll)
                    .where(
                        col(Poll.id) == poll_id,
                        col(Poll.guild_id) == guild.id,
                        col(Poll.is_closed).is_(False),
                    )
                    .values(is_closed=True)
                    .returning(col(Poll.id))
                )
                if closed.scalar_one_or_none() is None:
                    await send_embed(interaction, self.bot, "Это голосование уже завершено.")
                    return
                poll.is_closed = True
                await session.commit()
                channel_id = poll.channel_id
                message_id = poll.message_id
                options = load_json_string_list(
                    poll.options_json,
                    min_items=2,
                    max_items=10,
                    max_item_length=100,
                    unique=True,
                )
                if not options:
                    log.error("Invalid options for poll %s", poll.id)
                    options = []
                votes = (
                    await session.exec(select(PollVote).where(PollVote.poll_id == poll_id))
                ).all()
                embed = build_poll_embed(
                    poll.title,
                    options,
                    _vote_counts(options, votes),
                    ends_at=poll.ends_at,
                    closed=True,
                    creator_id=poll.creator_id,
                    created_at=poll.created_at,
                    allow_multiple=poll.allow_multiple,
                    response_count=len(votes),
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
    @continue_loop_on_error(log, "Poll expiration loop")
    async def expire_due_polls(self) -> None:
        now = datetime.now(UTC)
        async with get_session() as session:
            polls = (await session.exec(select(Poll))).all()
        due = [
            poll
            for poll in polls
            if not poll.is_closed and poll.ends_at is not None and poll.ends_at <= now
        ]
        poll_ids = [poll.id for poll in due if poll.id is not None]
        for poll_id in poll_ids:
            async with _POLL_LOCKS.hold(poll_id):
                async with get_session() as session:
                    claimed = await session.exec(
                        update(Poll)
                        .where(
                            col(Poll.id) == poll_id,
                            col(Poll.is_closed).is_(False),
                            col(Poll.ends_at).is_not(None),
                            col(Poll.ends_at) <= now,
                        )
                        .values(is_closed=True)
                        .returning(col(Poll.id))
                    )
                    if claimed.scalar_one_or_none() is None:
                        continue
                    poll = (await session.exec(select(Poll).where(Poll.id == poll_id))).first()
                    if poll is None:
                        continue
                    votes = (
                        await session.exec(select(PollVote).where(PollVote.poll_id == poll_id))
                    ).all()
                    options = load_json_string_list(
                        poll.options_json,
                        min_items=2,
                        max_items=10,
                        max_item_length=100,
                        unique=True,
                    )
                    if not options:
                        log.error("Invalid options for poll %s", poll.id)
                    embed = build_poll_embed(
                        poll.title,
                        options,
                        _vote_counts(options, votes),
                        ends_at=poll.ends_at,
                        closed=True,
                        creator_id=poll.creator_id,
                        created_at=poll.created_at,
                        allow_multiple=poll.allow_multiple,
                        response_count=len(votes),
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


# Guided panel flow: question -> configuration -> private preview -> publish.
class PollTextEditModal(discord.ui.Modal, title="Изменить текст голосования"):
    def __init__(self, view: PollSetupView) -> None:
        super().__init__(timeout=300)
        self.setup_view = view
        self.question = discord.ui.TextInput(
            label="Вопрос", default=view.title[:200], max_length=200
        )
        self.options = discord.ui.TextInput(
            label="Варианты — каждый с новой строки",
            style=discord.TextStyle.paragraph,
            default="\n".join(view.options)[:1000],
            max_length=1000,
        )
        self.add_item(self.question)
        self.add_item(self.options)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        title = str(self.question.value).strip()
        try:
            options = [
                line.strip() for line in str(self.options.value).splitlines() if line.strip()
            ]
            options = parse_poll_options("|".join(options))
        except ValueError as exc:
            await send_embed(interaction, self.setup_view.cog.bot, str(exc))
            return
        if not title:
            await send_embed(interaction, self.setup_view.cog.bot, "Вопрос не может быть пустым.")
            return
        self.setup_view.title = title
        self.setup_view.options = options
        await interaction.response.edit_message(
            embed=self.setup_view.build_embed(preview=False), view=self.setup_view
        )


class PollSetupView(discord.ui.View):
    def __init__(
        self,
        cog: PollsCog,
        owner_id: int,
        title: str,
        options: list[str],
        default_channel: discord.TextChannel | None,
        back_view: PollPanelView | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.owner_id = owner_id
        self.back_view = back_view or PollPanelView(cog, owner_id, False)
        self.title = title
        self.options = options
        self.channel_id: int | None = default_channel.id if default_channel else None
        self.duration_hours = 24
        self.allow_multiple = False
        self.duration_select = discord.ui.Select(
            placeholder="Срок: 24 часа",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label="1 час", value="1"),
                discord.SelectOption(label="24 часа", value="24", default=True),
                discord.SelectOption(label="3 дня", value="72"),
                discord.SelectOption(label="7 дней", value="168"),
                discord.SelectOption(label="Без срока", value="0"),
            ],
            row=1,
        )
        self.duration_select.callback = self._duration_changed
        self.add_item(self.duration_select)
        self.mode_select = discord.ui.Select(
            placeholder="Режим голосования",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label="Один вариант", value="single", default=True),
                discord.SelectOption(label="Несколько вариантов", value="multiple"),
            ],
            row=2,
        )
        self.mode_select.callback = self._mode_changed
        self.add_item(self.mode_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.cog.bot, "Эта настройка принадлежит другому участнику.")
        return False

    async def _channel_changed(self, interaction: discord.Interaction) -> None:
        raw_values = interaction.data.get("values") if interaction.data else None
        guild = interaction.guild
        channel = None
        if isinstance(raw_values, list) and raw_values and guild is not None:
            try:
                selected_id = int(raw_values[0])
            except (TypeError, ValueError):
                selected_id = 0
            channel = guild.get_channel_or_thread(selected_id) if selected_id else None
            if channel is None and selected_id:
                try:
                    channel = await interaction.client.fetch_channel(selected_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    channel = None
        self.channel_id = (
            channel.id
            if isinstance(channel, (discord.TextChannel, discord.Thread))
            and channel.guild.id == interaction.guild_id
            else None
        )
        await interaction.response.edit_message(embed=self.build_embed(preview=False), view=self)

    async def _duration_changed(self, interaction: discord.Interaction) -> None:
        values = _interaction_values(interaction.data)
        if not values:
            await send_embed(interaction, self.cog.bot, "Не удалось прочитать выбранный срок.")
            return
        selected_value = values[0]
        self.duration_hours = int(selected_value)
        self.duration_select.placeholder = {
            "0": "Без срока",
            "1": "1 час",
            "24": "24 часа",
            "72": "3 дня",
            "168": "7 дней",
        }.get(selected_value, "Длительность голосования")
        for option in self.duration_select.options:
            option.default = option.value == selected_value
        await interaction.response.edit_message(embed=self.build_embed(preview=False), view=self)

    async def _mode_changed(self, interaction: discord.Interaction) -> None:
        values = _interaction_values(interaction.data)
        if not values:
            await send_embed(interaction, self.cog.bot, "Не удалось прочитать выбранный режим.")
            return
        self.allow_multiple = values[0] == "multiple"
        for option in self.mode_select.options:
            option.default = option.value == values[0]
        await interaction.response.edit_message(embed=self.build_embed(preview=False), view=self)

    def build_embed(self, *, preview: bool) -> discord.Embed:
        if preview:
            created_at = datetime.now(UTC)
            ends_at = (
                created_at + timedelta(hours=self.duration_hours) if self.duration_hours else None
            )
            return build_poll_embed(
                self.title,
                self.options,
                [0] * len(self.options),
                ends_at=ends_at,
                closed=False,
                creator_id=self.owner_id,
                created_at=created_at,
                allow_multiple=self.allow_multiple,
                response_count=0,
            )

        duration = f"{self.duration_hours} ч." if self.duration_hours else "без срока"
        channel_text = f"<#{self.channel_id}>" if self.channel_id else "не выбран"
        mode = "несколько вариантов" if self.allow_multiple else "один вариант"
        options_text = "\n".join(
            f"{index}. {discord.utils.escape_markdown(option)}"
            for index, option in enumerate(self.options, 1)
        )
        embed = create_embed(
            title="⚙️  Настройки голосования",
            description=(
                f"**{discord.utils.escape_markdown(self.title)}**\n"
                f"{options_text}\n\n"
                f"**Канал:** {channel_text}\n"
                f"**Срок:** {duration}\n"
                f"**Режим:** {mode}"
            ),
        )
        embed.set_footer(text="Jersey • Systems")
        return embed

    @discord.ui.button(label="← Назад к панели", style=discord.ButtonStyle.secondary, row=4)
    async def back_to_panel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.edit_message(
            embed=self.back_view.build_home_embed(), view=self.back_view
        )

    @discord.ui.button(label="✏️ Изменить текст", style=discord.ButtonStyle.secondary, row=3)
    async def edit_text(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(PollTextEditModal(self))

    @discord.ui.button(label="👁️ Предпросмотр", style=discord.ButtonStyle.secondary, row=3)
    async def preview(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(
            embed=self.build_embed(preview=True), view=PollPreviewView(self)
        )

    async def _publish(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        channel = (
            guild.get_channel_or_thread(self.channel_id) if guild and self.channel_id else None
        )
        if channel is None and self.channel_id:
            try:
                channel = await interaction.client.fetch_channel(self.channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != interaction.guild_id:
            await send_embed(interaction, self.cog.bot, "Сначала выбери текстовый канал.")
            return
        await self.cog.publish_poll(
            interaction,
            channel,
            self.title,
            self.options,
            self.duration_hours,
            self.allow_multiple,
        )

    @discord.ui.button(label="🚀 Опубликовать", style=discord.ButtonStyle.primary, row=3)
    async def publish(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._publish(interaction)


class PollPreviewView(discord.ui.View):
    def __init__(self, setup_view: PollSetupView) -> None:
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

    @discord.ui.button(label="🚀 Опубликовать", style=discord.ButtonStyle.primary)
    async def publish(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.setup_view._publish(interaction)


class PollCreationModal(discord.ui.Modal, title="Новое голосование"):
    question = discord.ui.TextInput(label="Вопрос", max_length=200)
    options = discord.ui.TextInput(
        label="Варианты — каждый с новой строки",
        style=discord.TextStyle.paragraph,
        max_length=1000,
        placeholder="Dota 2 / Deadlock / Wuthering Waves",
    )

    def __init__(self, cog: PollsCog, back_view: PollPanelView | None = None) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.back_view = back_view or PollPanelView(cog, 0, False)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        title = str(self.question.value).strip()
        if not title:
            await send_embed(interaction, self.cog.bot, "Вопрос не может быть пустым.")
            return
        try:
            raw_options = str(self.options.value).replace("\\n", "\n")
            options = parse_poll_options("|".join(raw_options.splitlines()))
        except ValueError as exc:
            await send_embed(interaction, self.cog.bot, str(exc))
            return
        channel = interaction.channel
        default_channel = channel if isinstance(channel, discord.TextChannel) else None
        view = PollSetupView(
            self.cog, interaction.user.id, title, options, default_channel, self.back_view
        )
        await interaction.response.edit_message(embed=view.build_embed(preview=False), view=view)
