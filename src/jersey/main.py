from __future__ import annotations

import asyncio
import logging

from jersey.bot import JerseyBot
from jersey.config import settings
from jersey.logging_config import setup_logging, setup_sentry

log = logging.getLogger(__name__)


async def main() -> None:
    setup_logging()
    setup_sentry()
    if not settings.discord_token:
        raise RuntimeError("DISCORD_TOKEN is not configured; copy .env.example to .env")
    log.info("Starting Jersey Discord Bot")
    async with JerseyBot() as bot:
        await bot.start(settings.discord_token, reconnect=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
