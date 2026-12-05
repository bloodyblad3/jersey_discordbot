from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

from jersey.bot import JerseyBot
from jersey.config import settings
from jersey.logging_config import setup_logging, setup_sentry

log = logging.getLogger(__name__)


async def main() -> bool:
    """Run the bot; return True only when an application-owner restart was requested."""
    setup_logging()
    setup_sentry()
    log.info("[01] Проверка конфигурации")
    if not settings.discord_token:
        raise RuntimeError("DISCORD_TOKEN is not configured; copy .env.example to .env")
    log.info("[02] Конфигурация загружена")
    log.info("[03] Запуск Discord-клиента")
    async with JerseyBot() as bot:
        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()
        handled_signals = (signal.SIGTERM, signal.SIGINT)
        for handled_signal in handled_signals:
            try:
                loop.add_signal_handler(handled_signal, stop_event.set)
            except (NotImplementedError, RuntimeError):
                log.warning("Signal handler %s is unavailable on this platform", handled_signal)

        bot_task = asyncio.create_task(bot.start(settings.discord_token, reconnect=True))
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            done, _ = await asyncio.wait(
                (bot_task, stop_task), return_when=asyncio.FIRST_COMPLETED
            )
            if stop_task in done and not bot_task.done():
                log.info("Received termination signal; closing Discord bot gracefully")
                await bot.close()
                try:
                    await asyncio.wait_for(bot_task, timeout=20)
                except TimeoutError:
                    log.error("Discord client did not stop within the graceful shutdown window")
                    bot_task.cancel()
                    await asyncio.gather(bot_task, return_exceptions=True)
            else:
                await bot_task
            return bot.restart_requested
        finally:
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
            for handled_signal in handled_signals:
                try:
                    loop.remove_signal_handler(handled_signal)
                except (NotImplementedError, RuntimeError):
                    pass


def run() -> None:
    try:
        should_restart = asyncio.run(main())
    except KeyboardInterrupt:
        return
    if should_restart:
        log.warning("[99] Restarting process after graceful shutdown")
        os.execv(sys.executable, [sys.executable, "-m", "jersey"])  # nosec B606


if __name__ == "__main__":
    run()
