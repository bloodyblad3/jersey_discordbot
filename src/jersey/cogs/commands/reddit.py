from __future__ import annotations

import asyncio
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
from jersey.models import RedditFeed
from jersey.utils.embeds import create_embed, send_embed

log = logging.getLogger(__name__)


def _clean_subreddit(value: str) -> str:
    value = value.strip()
    for prefix in ("https://www.reddit.com/r/", "https://reddit.com/r/", "r/"):
        if value.startswith(prefix):
            value = value.removeprefix(prefix)
            break
    return value.strip("/")


class RedditCommandsCog(commands.Cog):
    reddit = app_commands.Group(name="reddit", description="Управлять Reddit-лентами и RSS")

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @reddit.command(name="add", description="Привязать или изменить канал для сабреддита")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        subreddit="Название сообщества Reddit, например: Dota2",
        channel="Канал, куда публиковать новые записи",
    )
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

    @reddit.command(name="list", description="Показать все активные Reddit-ленты на сервере")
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

    @reddit.command(name="remove", description="Удалить Reddit-ленту с сервера")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(subreddit="Название сообщества Reddit, например: Dota2")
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

    @reddit.command(
        name="status",
        description="Показать состояние Reddit RSS, очереди и месячного лимита",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def reddit_status(self, interaction: discord.Interaction) -> None:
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


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RedditCommandsCog(bot))
