from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands
from sqlmodel import select

from jersey.config import settings
from jersey.database import get_session
from jersey.models import ReactionRoleMessage, RedditFeed
from jersey.utils.embeds import create_embed, send_embed

log = logging.getLogger(__name__)


def _clean_subreddit(value: str) -> str:
    value = value.strip()
    for prefix in ("https://www.reddit.com/r/", "https://reddit.com/r/", "r/"):
        if value.startswith(prefix):
            value = value.removeprefix(prefix)
            break
    return value.strip("/")


class SlashCommandsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="setup_reddit", description="Привязать или изменить канал для сабреддита"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_reddit(
        self, interaction: discord.Interaction, subreddit: str, channel: discord.TextChannel
    ) -> None:
        clean_sub = _clean_subreddit(subreddit)
        guild = interaction.guild
        if guild is None or not clean_sub or channel.guild.id != guild.id:
            await send_embed(
                interaction,
                self.bot,
                "Укажите корректный subreddit и канал этого сервера.",
            )
            return
        guild_id = guild.id
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(RedditFeed).where(
                        RedditFeed.guild_id == guild_id,
                        RedditFeed.subreddit == clean_sub,
                    )
                )
            ).first()
            if existing:
                existing.channel_id = channel.id
                session.add(existing)
                message = f"🔄 Канал для r/{clean_sub} успешно изменён на {channel.mention}."
            else:
                session.add(
                    RedditFeed(
                        guild_id=guild_id,
                        subreddit=clean_sub,
                        channel_id=channel.id,
                    )
                )
                message = f"✅ Новые посты из r/{clean_sub} будут появляться в {channel.mention}."
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            message,
        )

    @app_commands.command(
        name="list_reddit_feeds", description="Показать все активные Reddit-ленты на сервере"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def list_reddit_feeds(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None:
            return
        async with get_session() as session:
            feeds = (
                await session.exec(
                    select(RedditFeed).where(RedditFeed.guild_id == interaction.guild_id)
                )
            ).all()
        if not feeds:
            await send_embed(
                interaction,
                self.bot,
                "На сервере пока нет активных лент.",
            )
            return
        embed = create_embed(title="📡 Активные Reddit-ленты", guild=guild, bot=self.bot)
        for feed in feeds:
            channel = guild.get_channel(feed.channel_id)
            channel_mention = channel.mention if channel else "❌ Удалён"
            embed.add_field(
                name=f"r/{feed.subreddit}",
                value=f"Канал: {channel_mention}",
                inline=False,
            )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="remove_reddit", description="Удалить Reddit-ленту с сервера")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_reddit(self, interaction: discord.Interaction, subreddit: str) -> None:
        clean_sub = _clean_subreddit(subreddit)
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            feed = (
                await session.exec(
                    select(RedditFeed).where(
                        RedditFeed.guild_id == interaction.guild_id,
                        RedditFeed.subreddit == clean_sub,
                    )
                )
            ).first()
            if feed is None:
                await send_embed(
                    interaction,
                    self.bot,
                    f"❌ Лента r/{clean_sub} не найдена.",
                )
                return
            await session.delete(feed)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            f"🗑️ Лента r/{clean_sub} удалена.",
        )

    @app_commands.command(
        name="create_reaction_roles", description="Создать сообщение для выдачи ролей"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def create_reaction_roles(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        title: str,
        description: str = "Реагируйте на сообщение, чтобы получить роль и доступ к каналу.",
        footer: str = "Выберите игры реакциями ниже 👇",
    ) -> None:
        if interaction.guild is None or channel.guild.id != interaction.guild.id:
            await send_embed(
                interaction,
                self.bot,
                "Выберите канал этого сервера.",
            )
            return
        guild_id = interaction.guild.id
        await interaction.response.defer(ephemeral=True)
        embed = create_embed(
            title=title, description=description, guild=interaction.guild, bot=self.bot
        )
        if footer.strip():
            embed.add_field(name="Инструкция", value=footer[:1024], inline=False)
        message = await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        try:
            async with get_session() as session:
                session.add(
                    ReactionRoleMessage(
                        guild_id=guild_id,
                        message_id=message.id,
                        channel_id=channel.id,
                        emoji_role_map="{}",
                    )
                )
                await session.commit()
        except Exception:
            await message.delete()
            raise
        await send_embed(
            interaction,
            self.bot,
            f"✅ Сообщение создано: {message.jump_url}\n**Message ID:** `{message.id}`",
        )

    @app_commands.command(
        name="add_reaction_role", description="Добавить пару эмодзи→роль к сообщению"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def add_reaction_role(
        self,
        interaction: discord.Interaction,
        message_id: str,
        emoji: str,
        role: discord.Role,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "❌ `message_id` должен быть числом.",
            )
            return
        if interaction.guild is None or role.guild.id != interaction.guild.id:
            await send_embed(
                interaction,
                self.bot,
                "Выберите роль этого сервера.",
            )
            return
        bot_member = interaction.guild.me
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(
                interaction,
                self.bot,
                "❌ Боту нужно право Manage Roles.",
            )
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "❌ Бот не может управлять этой ролью из-за её типа или иерархии.",
            )
            return

        async with get_session() as session:
            role_message = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.message_id == numeric_id,
                        ReactionRoleMessage.guild_id == interaction.guild_id,
                    )
                )
            ).first()
            if role_message is None:
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Сообщение не найдено в базе.",
                )
                return
            channel = interaction.guild.get_channel(role_message.channel_id)
            if not isinstance(channel, discord.TextChannel):
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Канал сообщения не найден.",
                )
                return
            try:
                message = await channel.fetch_message(numeric_id)
            except discord.NotFound:
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Сообщение не найдено в Discord.",
                )
                return
            emoji_role_map: dict[str, int] = json.loads(role_message.emoji_role_map)
            if emoji in emoji_role_map:
                await send_embed(
                    interaction,
                    self.bot,
                    f"⚠️ {emoji} уже привязан к роли <@&{emoji_role_map[emoji]}>.",
                )
                return
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException:
                log.exception("Could not add reaction %s to message %s", emoji, numeric_id)
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Не удалось добавить эту реакцию.",
                )
                return
            emoji_role_map[emoji] = role.id
            role_message.emoji_role_map = json.dumps(emoji_role_map, ensure_ascii=False)
            session.add(role_message)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            f"✅ Добавлено: {emoji} → {role.mention}",
        )

    @app_commands.command(name="list_reaction_roles", description="Показать роли сообщения")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_roles=True)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def list_reaction_roles(self, interaction: discord.Interaction, message_id: str) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "❌ `message_id` должен быть числом.",
            )
            return
        async with get_session() as session:
            role_message = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.message_id == numeric_id,
                        ReactionRoleMessage.guild_id == interaction.guild_id,
                    )
                )
            ).first()
        if role_message is None:
            await send_embed(
                interaction,
                self.bot,
                "❌ Сообщение не найдено.",
            )
            return
        emoji_role_map = json.loads(role_message.emoji_role_map)
        lines = [f"{emoji} → <@&{role_id}>" for emoji, role_id in emoji_role_map.items()]
        embed = create_embed(
            title="Привязанные роли",
            description="\n".join(lines) or "Пусто",
            guild=interaction.guild,
            bot=self.bot,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="remove_reaction_role", description="Удалить пару эмодзи→роль")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_reaction_role(
        self, interaction: discord.Interaction, message_id: str, emoji: str
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "❌ `message_id` должен быть числом.",
            )
            return
        async with get_session() as session:
            role_message = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.message_id == numeric_id,
                        ReactionRoleMessage.guild_id == interaction.guild_id,
                    )
                )
            ).first()
            if role_message is None:
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Сообщение не найдено.",
                )
                return
            emoji_role_map = json.loads(role_message.emoji_role_map)
            if emoji not in emoji_role_map:
                await send_embed(
                    interaction,
                    self.bot,
                    f"❌ Пары с `{emoji}` нет.",
                )
                return
            role_id = emoji_role_map.pop(emoji)
            role_message.emoji_role_map = json.dumps(emoji_role_map, ensure_ascii=False)
            session.add(role_message)
            await session.commit()
            channel = (
                interaction.guild.get_channel(role_message.channel_id)
                if interaction.guild
                else None
            )
            if isinstance(channel, discord.TextChannel) and self.bot.user:
                try:
                    message = await channel.fetch_message(numeric_id)
                    await message.remove_reaction(emoji, self.bot.user)
                except discord.HTTPException:
                    log.warning(
                        "Could not remove bot reaction %s from message %s",
                        emoji,
                        numeric_id,
                    )
        await send_embed(
            interaction,
            self.bot,
            f"✅ Удалена пара {emoji} (роль <@&{role_id}>)",
        )

    @app_commands.command(
        name="create_private_channel",
        description="Создать канал, видимый только одной роли",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def create_private_channel(
        self,
        interaction: discord.Interaction,
        name: str,
        role: discord.Role,
        topic: str = "",
    ) -> None:
        guild = interaction.guild
        if guild is None or role.guild.id != guild.id:
            await send_embed(
                interaction,
                self.bot,
                "Выберите роль этого сервера.",
            )
            return
        await interaction.response.defer(ephemeral=True)
        bot_member = guild.me
        if bot_member is None:
            await send_embed(
                interaction,
                self.bot,
                "Не удалось определить участника-бота.",
            )
            return
        if not bot_member.guild_permissions.manage_channels:
            await send_embed(
                interaction,
                self.bot,
                "❌ Боту нужно право Manage Channels.",
            )
            return
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                add_reactions=True,
                read_message_history=True,
            ),
            bot_member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True,
                manage_messages=True,
            ),
        }
        try:
            channel = await guild.create_text_channel(
                name=name,
                topic=topic,
                overwrites=overwrites,
                reason=f"Создано {interaction.user} для {role.name}",
            )
        except discord.Forbidden:
            await send_embed(
                interaction,
                self.bot,
                "❌ У бота нет права `Manage Channels`.",
            )
            return
        await send_embed(
            interaction,
            self.bot,
            f"✅ Канал {channel.mention} создан. Виден только роли {role.mention}.",
        )

    @app_commands.command(name="give_role", description="Выдать роль участнику вручную")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_roles=True)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def give_role(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        role: discord.Role,
    ) -> None:
        if (
            interaction.guild is None
            or member.guild.id != interaction.guild.id
            or role.guild.id != interaction.guild.id
        ):
            await send_embed(
                interaction,
                self.bot,
                "Укажите участника и роль этого сервера.",
            )
            return
        guild = interaction.guild
        bot_member = guild.me if guild else None
        actor = interaction.user if isinstance(interaction.user, discord.Member) else None
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(
                interaction,
                self.bot,
                "❌ Боту нужно право Manage Roles.",
            )
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "❌ Бот не может управлять этой ролью из-за её типа или иерархии.",
            )
            return
        if (
            actor is not None
            and guild is not None
            and actor.id != guild.owner_id
            and role >= actor.top_role
        ):
            await send_embed(
                interaction,
                self.bot,
                "❌ Вы не можете выдавать роль, которая выше или равна вашей.",
            )
            return
        if member.id == (self.bot.user.id if self.bot.user else None):
            await send_embed(
                interaction,
                self.bot,
                "❌ Нельзя назначить роль самому боту.",
            )
            return
        try:
            await member.add_roles(role, reason=f"Выдано {interaction.user}")
        except discord.Forbidden:
            await send_embed(
                interaction,
                self.bot,
                "❌ Недостаточно прав.",
            )
            return
        except discord.HTTPException:
            log.exception("Could not assign role %s to member %s", role.id, member.id)
            await send_embed(
                interaction,
                self.bot,
                "❌ Discord не принял изменение роли.",
            )
            return
        await send_embed(
            interaction,
            self.bot,
            f"✅ Роль {role.mention} выдана {member.mention}.",
        )

    @app_commands.command(name="ping", description="Проверить задержку Discord")
    async def ping(self, interaction: discord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await send_embed(
                interaction,
                self.bot,
                "Отказано.",
            )
            return
        latency = round(self.bot.latency * 1000, 1)
        await send_embed(
            interaction,
            self.bot,
            f"🏓 Pong: **{latency} ms**",
        )

    @app_commands.command(name="help", description="Показать личную памятку по командам Jersey")
    async def help(self, interaction: discord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await send_embed(
                interaction,
                self.bot,
                "Отказано.",
            )
            return
        embed = create_embed(
            title="Jersey — команды владельца",
            description="Личная панель управления ботом. Все ответы приватные.",
            guild=interaction.guild,
            bot=self.bot,
        )
        embed.add_field(
            name="Состояние",
            value="`/status` — состояние процесса\n`/ping` — задержка Discord\n`/reddit_status` — состояние RSS-парсера",
            inline=False,
        )
        embed.add_field(
            name="Reddit",
            value="`/setup_reddit`, `/list_reddit_feeds`, `/remove_reddit`",
            inline=False,
        )
        embed.add_field(
            name="Reaction Roles",
            value="`/reaction_roles` — все сообщения\n`/create_reaction_roles` — создать\n`/add_reaction_role`, `/remove_reaction_role` — изменить пары\n`/remove_reaction_role_message` — удалить конфигурацию",
            inline=False,
        )
        embed.add_field(
            name="Сервер",
            value="`/create_private_channel` — приватный канал\n`/give_role` — выдать роль",
            inline=False,
        )
        embed.add_field(name="Процесс", value="`/restart` и `/shutdown`", inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(
        name="reddit_status",
        description="Показать состояние Reddit RSS, очереди и месячного лимита",
    )
    async def reddit_status(self, interaction: discord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await send_embed(
                interaction,
                self.bot,
                "Отказано.",
            )
            return
        await interaction.response.defer(ephemeral=True)

        def read_metrics() -> tuple[int, int, int, int, str | None, str | None, str | None]:
            path = settings.reddit_state_db
            if not Path(path).exists():
                return 0, 0, 0, 0, None, None, None
            month = datetime.now(UTC).strftime("%Y-%m")
            try:
                with sqlite3.connect(
                    f"file:{Path(path).resolve()}?mode=ro", uri=True
                ) as connection:
                    usage = connection.execute(
                        "SELECT request_count FROM reddit_monthly_usage WHERE month = ?",
                        (month,),
                    ).fetchone()
                    rows = connection.execute(
                        "SELECT status, COUNT(*) FROM reddit_post_queue GROUP BY status"
                    ).fetchall()
                    health = connection.execute(
                        "SELECT last_attempt_at, last_success_at, last_error "
                        "FROM reddit_fetch_status WHERE id = 1"
                    ).fetchone()
                counts = {str(status): int(count) for status, count in rows}
                health_values = tuple(health) if health else (None, None, None)
                return (
                    int(usage[0]) if usage else 0,
                    counts.get("pending", 0),
                    counts.get("leased", 0),
                    counts.get("sent", 0),
                    health_values[0],
                    health_values[1],
                    health_values[2],
                )
            except sqlite3.Error:
                log.exception("Could not read Reddit parser state database")
                return -1, 0, 0, 0, None, None, "Не удалось прочитать SQLite"

        (
            usage,
            pending,
            leased,
            sent,
            last_attempt,
            last_success,
            last_error,
        ) = await asyncio.to_thread(read_metrics)
        async with get_session() as session:
            feeds = (await session.exec(select(RedditFeed))).all()
        remaining = max(0, 950 - usage) if usage >= 0 else 0
        embed = create_embed(
            title="📡 Reddit RSS — состояние",
            description="Метрики читаются из локальной SQLite; дополнительный запрос к Redlisten не выполняется.",
            guild=interaction.guild,
            bot=self.bot,
        )
        embed.add_field(name="Ленты", value=f"`{len(feeds)}`", inline=True)
        embed.add_field(
            name="Опрос", value=f"`{settings.reddit_poll_interval_minutes} мин.`", inline=True
        )
        embed.add_field(
            name="Ключ", value="настроен" if settings.redlisten_key else "не задан", inline=True
        )
        embed.add_field(
            name="Запросы UTC месяц",
            value=f"`{usage}/950`" if usage >= 0 else "ошибка чтения",
            inline=True,
        )
        embed.add_field(name="Осталось до лимита", value=f"`{remaining}`", inline=True)
        embed.add_field(
            name="Очередь",
            value=f"pending: `{pending}`\nleased: `{leased}`\nsent: `{sent}`",
            inline=True,
        )
        embed.add_field(name="Последняя попытка", value=last_attempt or "ещё не было", inline=False)
        embed.add_field(name="Последний успех", value=last_success or "ещё не было", inline=False)
        if last_error:
            embed.add_field(name="Последняя ошибка", value=last_error[:1024], inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(
        name="reaction_roles",
        description="Показать все сообщения Reaction Roles на сервере",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def reaction_roles(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await send_embed(
                interaction,
                self.bot,
                "Команда доступна только на сервере.",
            )
            return
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            records = (
                await session.exec(
                    select(ReactionRoleMessage).where(ReactionRoleMessage.guild_id == guild.id)
                )
            ).all()
        embed = create_embed(title="🎭 Reaction Roles", guild=guild, bot=self.bot)
        if not records:
            embed.description = "Настроенных сообщений пока нет."
        else:
            for record in records[:20]:
                channel = guild.get_channel(record.channel_id)
                mapping = json.loads(record.emoji_role_map or "{}")
                lines = [f"{emoji} → <@&{role_id}>" for emoji, role_id in mapping.items()]
                mapping_text = "\n".join(lines) if lines else "Пары ролей не настроены"
                if len(mapping_text) > 850:
                    mapping_text = mapping_text[:847] + "..."
                embed.add_field(
                    name=f"Сообщение {record.message_id}",
                    value=(
                        f"Канал: {channel.mention if channel else '❌ удалён'}\n"
                        + mapping_text
                        + f"\n[Открыть сообщение](https://discord.com/channels/{guild.id}/{record.channel_id}/{record.message_id})"
                    )[:1024],
                    inline=False,
                )
            if len(records) > 20:
                embed.description = (
                    embed.description + "\n\n" if embed.description else ""
                ) + f"Показаны первые 20 из {len(records)} сообщений."
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(
        name="edit_reaction_role",
        description="Изменить роль, привязанную к эмодзи в сообщении",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def edit_reaction_role(
        self,
        interaction: discord.Interaction,
        message_id: str,
        emoji: str,
        role: discord.Role,
    ) -> None:
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "message_id должен быть числом.",
            )
            return
        guild = interaction.guild
        bot_member = guild.me if guild else None
        if guild is None or role.guild.id != guild.id:
            await send_embed(
                interaction,
                self.bot,
                "Выберите роль этого сервера.",
            )
            return
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(
                interaction,
                self.bot,
                "❌ Боту нужно право Manage Roles.",
            )
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "❌ Бот не может управлять этой ролью из-за её типа или иерархии.",
            )
            return
        async with get_session() as session:
            record = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.guild_id == guild.id,
                        ReactionRoleMessage.message_id == numeric_id,
                    )
                )
            ).first()
            if record is None:
                await send_embed(
                    interaction,
                    self.bot,
                    "Сообщение не найдено в конфигурации.",
                )
                return
            mapping = json.loads(record.emoji_role_map or "{}")
            if emoji not in mapping:
                await send_embed(
                    interaction,
                    self.bot,
                    f"Эмодзи {emoji} не привязано к этому сообщению.",
                )
                return
            mapping[emoji] = role.id
            record.emoji_role_map = json.dumps(mapping, ensure_ascii=False)
            session.add(record)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            f"✅ Привязка обновлена: {emoji} → {role.mention}.",
        )

    @app_commands.command(
        name="remove_reaction_role_message",
        description="Удалить конфигурацию Reaction Roles для сообщения",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_reaction_role_message(
        self, interaction: discord.Interaction, message_id: str
    ) -> None:
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "message_id должен быть числом.",
            )
            return
        async with get_session() as session:
            record = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.guild_id == interaction.guild_id,
                        ReactionRoleMessage.message_id == numeric_id,
                    )
                )
            ).first()
            if record is None:
                await send_embed(
                    interaction,
                    self.bot,
                    "Конфигурация не найдена.",
                )
                return
            await session.delete(record)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            "✅ Конфигурация удалена. Само сообщение в Discord не удалялось.",
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SlashCommandsCog(bot))
