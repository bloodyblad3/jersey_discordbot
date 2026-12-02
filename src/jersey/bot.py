from __future__ import annotations

import json
import logging

import discord
from discord.ext import commands
from sqlmodel import select

from jersey.config import settings
from jersey.database import close_db, get_session, init_db
from jersey.models import RedditFeed

log = logging.getLogger(__name__)

EXTENSIONS = (
    "jersey.cogs.reddit",
    "jersey.cogs.reaction_roles",
    "jersey.cogs.slash_commands",
    "jersey.cogs.admin",
)


class JerseyBot(commands.Bot):
    """Discord adapter responsible for startup, extensions and application commands."""

    def __init__(self) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_reactions = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
            help_command=None,
        )
        # CommandTree errors are not dispatched through the prefix-command error hook.
        self.tree.on_error = self.on_app_command_error

    async def setup_hook(self) -> None:
        await init_db()
        await self._seed_configured_feeds()
        for extension in EXTENSIONS:
            await self.load_extension(extension)
            log.info("Loaded extension %s", extension)

        if settings.discord_guild_id:
            guild = discord.Object(id=settings.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

    async def _seed_configured_feeds(self) -> None:
        if not settings.discord_guild_id:
            return
        async with get_session() as session:
            for configured in settings.feeds:
                existing = (
                    await session.exec(
                        select(RedditFeed).where(
                            RedditFeed.guild_id == settings.discord_guild_id,
                            RedditFeed.subreddit == configured.subreddit,
                        )
                    )
                ).first()
                if existing is None:
                    session.add(
                        RedditFeed(
                            guild_id=settings.discord_guild_id,
                            subreddit=configured.subreddit,
                            channel_id=configured.channel_id,
                            allowed_flairs_json=json.dumps(
                                configured.allowed_flairs, ensure_ascii=False
                            ),
                        )
                    )
            await session.commit()

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: discord.app_commands.AppCommandError,
    ) -> None:
        original = getattr(error, "original", error)
        log.error(
            "Application command %s failed",
            interaction.command.qualified_name if interaction.command else "<unknown>",
            exc_info=(type(original), original, original.__traceback__),
        )
        message = "Не удалось выполнить команду. Проверьте права бота и настройки сервера."
        if not interaction.response.is_done():
            await interaction.response.send_message(message, ephemeral=True)
        else:
            await interaction.followup.send(message, ephemeral=True)

    async def close(self) -> None:
        for extension in reversed(EXTENSIONS):
            if extension in self.extensions:
                await self.unload_extension(extension)
        await super().close()
        await close_db()
