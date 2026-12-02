from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, TypeGuard

import discord
from discord.ext import commands, tasks
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from jersey.config import settings
from jersey.database import get_session
from jersey.models import RedditDelivery, RedditFeed
from jersey.services.process import ProcessExecutionError, run_json_process
from jersey.utils.embeds import create_reddit_embed

log = logging.getLogger(__name__)

JSONDict = dict[str, Any]


def _is_json_dict(value: object) -> TypeGuard[JSONDict]:
    return isinstance(value, dict) and all(isinstance(key, str) for key in value)


class RedditCog(commands.Cog):
    """Orchestrate the independent parser and publish its structured results."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._poll_lock = asyncio.Lock()

    async def cog_load(self) -> None:
        self.check_feeds.start()

    async def cog_unload(self) -> None:
        self.check_feeds.cancel()
        task = self.check_feeds.get_task()
        if task is not None and task is not asyncio.current_task():
            try:
                await task
            except asyncio.CancelledError:
                pass

    @tasks.loop(minutes=15)
    async def check_feeds(self) -> None:
        try:
            await self.poll_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception(
                "Unexpected error in the Reddit polling cycle; next cycle remains scheduled"
            )

    @check_feeds.before_loop
    async def before_check_feeds(self) -> None:
        await self.bot.wait_until_ready()

    @check_feeds.error
    async def check_feeds_error(self, error: BaseException) -> None:
        log.error("Reddit polling task stopped unexpectedly", exc_info=error)

    def _parser_environment(self) -> dict[str, str]:
        # The child only receives runtime variables required to run Python and
        # fetch Reddit feeds. In particular, Discord and database credentials
        # must never cross this process boundary.
        inherited_keys = (
            "PATH",
            "PYTHONPATH",
            "PYTHONHOME",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "TZ",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        )
        env = {key: os.environ[key] for key in inherited_keys if key in os.environ}
        env["REDDIT_STATE_DB"] = str(settings.reddit_state_db)
        env["FETCHLAYER_TOKEN"] = settings.fetchlayer_token
        env["LOG_LEVEL"] = settings.log_level
        return env

    async def _run_parser(self, operation: str, payload: JSONDict) -> JSONDict:
        return await run_json_process(
            "jersey.reddit_parser",
            operation,
            payload,
            timeout_seconds=float(settings.reddit_parser_timeout_seconds),
            env=self._parser_environment(),
        )

    async def poll_once(self) -> None:
        """Run one parser cycle; exposed separately so scheduling can be tested."""
        if self._poll_lock.locked():
            log.warning("Skipping Reddit cycle because the previous cycle is still active")
            return
        async with self._poll_lock:
            async with get_session() as session:
                feed_rows = (await session.exec(select(RedditFeed))).all()
                feeds: list[JSONDict] = [
                    {
                        "guild_id": row.guild_id,
                        "subreddit": row.subreddit,
                        "channel_id": row.channel_id,
                        "allowed_flairs": self._decode_flairs(row.allowed_flairs_json),
                        "last_post_id": row.last_post_id,
                    }
                    for row in feed_rows
                ]
            if not feeds:
                log.debug("No Reddit feeds are configured")
                return
            if not settings.fetchlayer_token:
                log.error("Reddit polling is disabled: FETCHLAYER_TOKEN is not configured")
                return

            try:
                result = await self._run_parser("fetch", {"feeds": feeds})
            except (TimeoutError, ProcessExecutionError, OSError):
                log.exception("Could not execute the standalone Reddit parser")
                return

            raw_posts = result.get("posts")
            if result.get("schema_version") != 1 or not isinstance(raw_posts, list):
                log.error("Reddit parser returned an unsupported JSON contract")
                return

            active_feeds: dict[str, JSONDict] = {
                f"{feed['guild_id']}:{str(feed['subreddit']).casefold()}": feed for feed in feeds
            }
            acknowledged: list[JSONDict] = []
            released: list[JSONDict] = []
            for post in raw_posts:
                if not _is_json_dict(post):
                    log.warning("Ignoring malformed Reddit post record")
                    continue
                claim = self._claim_reference(post)
                if claim is None:
                    log.warning("Ignoring Reddit post without delivery identifiers")
                    continue
                feed = active_feeds.get(str(post.get("feed_key", "")))
                if feed is None:
                    acknowledged.append(claim)
                    continue
                post["channel_id"] = feed["channel_id"]
                try:
                    already_delivered = await self._was_delivered(post)
                    if already_delivered:
                        acknowledged.append(claim)
                        continue
                    await self._publish_post(post)
                    acknowledged.append(claim)
                    await asyncio.sleep(1.5)
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    log.exception(
                        "Could not publish Reddit post %s from r/%s",
                        post.get("post_id"),
                        post.get("subreddit"),
                    )
                    released.append(claim)
                except Exception:
                    log.exception("Unexpected error while publishing a Reddit post")
                    released.append(claim)

            await self._finish_claims("ack", acknowledged)
            await self._finish_claims("release", released)

    @staticmethod
    def _decode_flairs(value: str) -> list[str]:
        try:
            result = json.loads(value or "[]")
            return [str(item) for item in result] if isinstance(result, list) else []
        except json.JSONDecodeError:
            log.warning("Invalid allowed_flairs_json; falling back to keyword filtering")
            return []

    @staticmethod
    def _claim_reference(post: JSONDict) -> JSONDict | None:
        keys = ("feed_key", "post_id", "claim_token")
        if any(not post.get(key) for key in keys):
            return None
        return {key: post[key] for key in keys}

    async def _was_delivered(self, post: JSONDict) -> bool:
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(RedditDelivery).where(
                        RedditDelivery.guild_id == int(post["guild_id"]),
                        RedditDelivery.subreddit == str(post["subreddit"]),
                        RedditDelivery.post_id == str(post["post_id"]),
                    )
                )
            ).first()
            return existing is not None

    async def _publish_post(self, post: JSONDict) -> None:
        channel_id = int(post["channel_id"])
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            channel = await self.bot.fetch_channel(channel_id)
        if not isinstance(channel, discord.abc.Messageable):
            raise TypeError(f"Configured Discord channel {channel_id} is not messageable")

        guild = self.bot.get_guild(int(post["guild_id"]))
        embed = create_reddit_embed(post, guild)
        message = await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        async with get_session() as session:
            session.add(
                RedditDelivery(
                    guild_id=int(post["guild_id"]),
                    subreddit=str(post["subreddit"]),
                    post_id=str(post["post_id"]),
                    channel_id=channel_id,
                    message_id=message.id,
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                log.warning(
                    "Reddit post %s was recorded by another delivery attempt",
                    post["post_id"],
                )

            feed = (
                await session.exec(
                    select(RedditFeed).where(
                        RedditFeed.guild_id == int(post["guild_id"]),
                        RedditFeed.subreddit == str(post["subreddit"]),
                    )
                )
            ).first()
            if feed is not None:
                feed.last_post_id = str(post["post_id"])
                session.add(feed)
                await session.commit()

    async def _finish_claims(self, operation: str, items: list[JSONDict]) -> None:
        if not items:
            return
        try:
            result = await self._run_parser(operation, {"items": items})
            if not result.get("ok"):
                log.error("Reddit parser did not confirm operation %s", operation)
        except (TimeoutError, ProcessExecutionError, OSError):
            log.exception(
                "Could not %s Reddit parser claims; they will become available after lease expiry",
                operation,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RedditCog(bot))
