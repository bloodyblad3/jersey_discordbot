import asyncio
import json
import logging
import sys
import socket

_original_getaddrinfo = socket.getaddrinfo
def _getaddrinfo_ipv4(host, port, family=0, type=0, proto=0, flags=0):
    return _original_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _getaddrinfo_ipv4

import nextcord
import sentry_sdk
from loguru import logger
from nextcord.ext import commands
from sentry_sdk.integrations.loguru import LoguruIntegration
from sqlmodel import select

from jersey.config import settings
from jersey.database import get_session, init_db
from jersey.models import RedditFeed

logger.remove()
logger.add(
    sys.stdout,
    level="INFO",
    format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan> - {message}",
)

class InterceptHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())

logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)

if settings.sentry_dsn:
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        integrations=[LoguruIntegration()],
        traces_sample_rate=0.2,
        environment="production",
    )

async def seed_feeds() -> None:
    if not settings.discord_guild_id:
        return
    async with get_session() as session:
        for feed_cfg in settings.feeds:
            existing = (await session.exec(select(RedditFeed).where(
                RedditFeed.guild_id == settings.discord_guild_id,
                RedditFeed.subreddit == feed_cfg.subreddit,
            ))).first()
            if not existing:
                session.add(RedditFeed(
                    guild_id=settings.discord_guild_id,
                    subreddit=feed_cfg.subreddit,
                    channel_id=feed_cfg.channel_id,
                    allowed_flairs_json=json.dumps(feed_cfg.allowed_flairs, ensure_ascii=False),
                ))
        await session.commit()

# --- Интенты ---
intents = nextcord.Intents.default()
intents.reactions = True
intents.members = True
intents.message_content = True

# Создаем бота
bot = commands.Bot(
    intents=intents,
    default_guild_ids=[settings.discord_guild_id] if settings.discord_guild_id else None
)

@bot.event
async def on_ready() -> None:
    logger.info("🟢 Бот jersey успешно подключен к Discord!")
    
    # Принудительно запускаем Reddit, когда бот уже точно в сети
    reddit_cog = bot.get_cog("RedditCog")
    if reddit_cog and not reddit_cog.check_feeds.is_running():
        logger.info("Принудительный запуск цикла Reddit...")
        reddit_cog.check_feeds.start()


async def main() -> None:
    print("=== 🚀 ЯВНАЯ ИНИЦИАЛИЗАЦИЯ JERSEY ===")
    
    logger.info("[1/4] Загрузка модулей...")
    extensions = (
        "jersey.cogs.reddit",
        "jersey.cogs.reaction_roles",
        "jersey.cogs.slash_commands",
        "jersey.cogs.admin",
    )
    for ext in extensions:
        try:
            bot.load_extension(ext)
            logger.info("  ✅ Модуль загружен: {}", ext)
        except Exception as e:
            logger.critical("  ❌ Ошибка в {}: {}", ext, e)
            return

    logger.info("[2/4] Инициализация базы данных...")
    await init_db()
    await seed_feeds()
    logger.info("  ✅ База данных готова.")

    logger.info("[3/4] Авторизация в Discord...")
    try:
        await bot.login(settings.discord_token)
        bot._connection.application_id = bot.user.id
        logger.info("  ✅ Приложение: {}", bot.user.name)
    except Exception as e:
        logger.critical("  ❌ Ошибка авторизации: {}", e)
        return

    logger.info("[4/4] Синхронизация слеш-команд...")
    if settings.discord_guild_id:
        try:
            await bot.http.bulk_upsert_global_commands(bot.application_id, [])
        except Exception:
            pass
        
        try:
            synced = await bot.sync_application_commands(guild_id=settings.discord_guild_id)
            logger.info("  ✅ Синхронизировано команд: {}", len(synced) if synced else "все")
        except Exception as e:
            logger.error("  ❌ Ошибка синхронизации: {}", e)

    logger.info("=== 🟢 ВСЕ ГОТОВО. ПОДКЛЮЧЕНИЕ К DISCORD ===")
    await bot.connect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nБот остановлен.", flush=True)