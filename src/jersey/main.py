from __future__ import annotations

import asyncio
import logging
import os
import sys

from jersey.bot import JerseyBot
from jersey.config import settings
from jersey.logging_config import setup_logging, setup_sentry

log = logging.getLogger(__name__)


async def main() -> bool:
    """Run the bot and report whether the process should restart afterwards."""
    setup_logging()
    setup_sentry()
    log.info("[01] Проверка конфигурации")
    if not settings.discord_token:
        raise RuntimeError("DISCORD_TOKEN is not configured; copy .env.example to .env")
    log.info("[02] Конфигурация загружена")
    log.info("[03] Запуск Discord-клиента")
    async with JerseyBot() as bot:
        await bot.start(settings.discord_token, reconnect=True)
        return bot.restart_requested


if __name__ == "__main__":
    try:
        should_restart = asyncio.run(main())
    except KeyboardInterrupt:
        pass
    else:
        if should_restart:
            log.warning("[99] Перезапуск процесса после полного завершения shutdown")
            os.execv(sys.executable, [sys.executable, "-m", "jersey"])  # nosec B606
