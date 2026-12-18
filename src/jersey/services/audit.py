from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING

import discord
from sqlmodel import select

from jersey.database import get_session
from jersey.models import GuildChannelConfig
from jersey.utils.embeds import create_embed

if TYPE_CHECKING:
    from discord.ext.commands import Bot

log = logging.getLogger(__name__)


class AuditLogService:
    """Deliver transient, guild-scoped audit events to configured Discord channels."""

    def __init__(self, bot: Bot, *, queue_size: int = 500) -> None:
        self.bot = bot
        self._channels: dict[int, int] = {}
        self._queue: asyncio.Queue[tuple[int, int, discord.Embed]] = asyncio.Queue(
            maxsize=queue_size
        )
        self._worker: asyncio.Task[None] | None = None

    async def load_config(self) -> None:
        """Load configured destinations once; event handlers never query SQLite."""
        async with get_session() as session:
            configs = (await session.exec(select(GuildChannelConfig))).all()
        self._channels = {
            config.guild_id: config.audit_log_channel_id
            for config in configs
            if config.audit_log_channel_id is not None
        }

    def set_channel(self, guild_id: int, channel_id: int | None) -> None:
        """Update the in-memory destination after an admin panel change."""
        if channel_id is None:
            self._channels.pop(guild_id, None)
        else:
            self._channels[guild_id] = channel_id

    def _disable_channel_if_current(self, guild_id: int, channel_id: int) -> bool:
        """Disable a broken destination only if it is still the configured channel."""
        if self._channels.get(guild_id) != channel_id:
            return False
        self._channels.pop(guild_id, None)
        return True

    def log_event(
        self,
        guild_id: int,
        title: str,
        description: str,
        *,
        timestamp: datetime | None = None,
    ) -> bool:
        """Queue an event only when the guild has explicitly configured a destination."""
        channel_id = self._channels.get(guild_id)
        if channel_id is None:
            return False
        embed = create_embed(
            title=title,
            description=description[:4000],
            guild=self.bot.get_guild(guild_id),
            bot=self.bot,
        )
        if timestamp is not None:
            embed.timestamp = timestamp
        try:
            self._queue.put_nowait((guild_id, channel_id, embed))
        except asyncio.QueueFull:
            log.warning("Audit log queue is full; dropping event for guild_id=%s", guild_id)
            return False
        return True

    async def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="jersey-audit-log-delivery")

    async def close(self) -> None:
        """Stop delivery without persisting or replaying queued audit events."""
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break

    async def _run(self) -> None:
        while True:
            guild_id, channel_id, embed = await self._queue.get()
            try:
                # Discard events queued before an administrator disabled or changed the channel.
                if self._channels.get(guild_id) != channel_id:
                    continue
                channel = self.bot.get_channel(channel_id)
                if channel is None:
                    try:
                        channel = await self.bot.fetch_channel(channel_id)
                    except (discord.NotFound, discord.Forbidden):
                        self._disable_channel_if_current(guild_id, channel_id)
                        log.warning(
                            "Audit destination was deleted or access was revoked; logging "
                            "disabled in memory until an administrator reconfigures it "
                            "(guild_id=%s, channel_id=%s)",
                            guild_id,
                            channel_id,
                        )
                        continue
                    except discord.HTTPException:
                        log.warning(
                            "Audit destination request failed; event dropped "
                            "(guild_id=%s, channel_id=%s)",
                            guild_id,
                            channel_id,
                            exc_info=True,
                        )
                        continue
                # The channel may have changed while fetch_channel was awaiting Discord.
                if self._channels.get(guild_id) != channel_id:
                    continue
                if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
                    self._disable_channel_if_current(guild_id, channel_id)
                    log.warning(
                        "Audit destination is not a text channel in the configured guild; "
                        "logging disabled in memory (guild_id=%s, channel_id=%s)",
                        guild_id,
                        channel_id,
                    )
                    continue
                try:
                    await channel.send(
                        embed=embed,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except (discord.NotFound, discord.Forbidden):
                    self._disable_channel_if_current(guild_id, channel_id)
                    log.warning(
                        "Audit channel was deleted or access was revoked; logging disabled "
                        "in memory (guild_id=%s, channel_id=%s)",
                        guild_id,
                        channel_id,
                        exc_info=True,
                    )
                except discord.HTTPException:
                    log.warning(
                        "Could not deliver audit event (guild_id=%s, channel_id=%s)",
                        guild_id,
                        channel_id,
                        exc_info=True,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Unexpected audit event delivery failure")
            finally:
                self._queue.task_done()
