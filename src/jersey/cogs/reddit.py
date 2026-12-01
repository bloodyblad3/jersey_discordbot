import asyncio
import html
import json
import re
from datetime import datetime, timedelta, timezone

import feedparser
import nextcord
import requests
from loguru import logger
from nextcord.ext import commands, tasks
from sqlmodel import select

from jersey.config import settings
from jersey.database import get_session
from jersey.models import RedditFeed
from jersey.utils.embeds import create_embed

# Восстановленный фильтр ключевых слов (чтобы отсеивать мемы)
RELEVANT_KEYWORDS = (
    "patch", "update", "hotfix", "version", "leak", "official",
    "announcement", "notes", "balance", "nerf", "buff", "dlc",
    "new hero", "new item", "event", "battle pass", "treasure"
)

def fetch_rss_sync(url: str) -> str | None:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8"
    }
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            return resp.text
    except Exception as e:
        logger.error("RedditCog: Ошибка сети: {}", e)
    return None

class RedditCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    def cog_unload(self) -> None:
        self.check_feeds.cancel()

    @tasks.loop(minutes=5)
    async def check_feeds(self) -> None:
        logger.info("=== Запуск цикла проверки Reddit ===")
        async with get_session() as db_session:
            feeds = (await db_session.exec(select(RedditFeed))).all()
            for feed in feeds:
                try:
                    await self._process_feed(feed, db_session)
                except Exception:
                    logger.exception("RedditCog: Ошибка в r/{}", feed.subreddit)

    @check_feeds.error
    async def check_feeds_error(self, error: Exception) -> None:
        logger.error("КРИТИЧЕСКАЯ ОШИБКА в цикле Reddit: {}", error)

    @check_feeds.before_loop
    async def before_check_feeds(self) -> None:
        await self.bot.wait_until_ready()
        await asyncio.sleep(10)

    async def _process_feed(self, feed: RedditFeed, db_session) -> None:
        channel = self.bot.get_channel(feed.channel_id)
        if not channel:
            return

        url = f"https://api.fetchlayer.dev/feed/{settings.fetchlayer_token}/r/{feed.subreddit}/new/.rss"
        text = await asyncio.to_thread(fetch_rss_sync, url)
        if not text:
            return

        parsed = await asyncio.to_thread(feedparser.parse, text)
        if not parsed.entries:
            return

        new_entries = []
        max_posts = 3 if feed.last_post_id is None else 10

        for entry in parsed.entries:
            entry_id = entry.get("id", entry.get("link", ""))
            if feed.last_post_id and entry_id == feed.last_post_id:
                break
            
            if self._is_relevant(entry):
                new_entries.append(entry)
                
            if len(new_entries) >= max_posts:
                break

        if not new_entries:
            return

        for entry in reversed(new_entries):
            title = html.unescape(entry.get("title", "Без заголовка"))[:256]
            link = entry.get("link", "")
            author = entry.get("author", "Неизвестный").replace("/u/", "")
            
            raw_summary = entry.get("summary", "")
            
            # 1. Ищем картинку в HTML-тегах ДО того, как мы их удалим
            img_match = re.search(r'<img[^>]+src="([^">]+)"', raw_summary)
            
            # 2. Очищаем текст от мусора
            clean_summary = re.sub(r"submitted by.*", "", raw_summary, flags=re.DOTALL)
            clean_summary = re.sub(r"<[^>]+>", "", clean_summary)
            clean_summary = html.unescape(clean_summary)
            clean_summary = " ".join(clean_summary.split())
            
            if len(clean_summary) > 400:
                clean_summary = clean_summary[:397] + "..."

            # 3. Если текста нет, ставим None (Discord просто скроет описание)
            description_text = clean_summary if clean_summary.strip() else None

            embed = create_embed(
                title=title,
                description=description_text,
                guild=channel.guild,
                url=link
            )
            
            embed.set_author(
                name=f"u/{author}", 
                url=f"https://reddit.com/user/{author}", 
                icon_url="https://www.redditstatic.com/desktop2x/img/favicon/apple-icon-57x57.png"
            )
            
            # 4. Пытаемся прикрепить картинку (сначала из media_thumbnail, потом из HTML)
            if hasattr(entry, 'media_thumbnail') and entry.media_thumbnail:
                embed.set_image(url=entry.media_thumbnail[0]['url'])
            elif img_match:
                embed.set_image(url=img_match.group(1))
            
            await channel.send(embed=embed)
            await asyncio.sleep(1.5)

        feed.last_post_id = new_entries[0].get("id", new_entries[0].get("link", ""))
        db_session.add(feed)
        await db_session.commit()

    def _is_relevant(self, entry) -> bool:
        """Проверяет, стоит ли отправлять пост."""
        title_lower = entry.get("title", "").lower()
        
        # Проверяем, есть ли ключевые слова в заголовке
        if any(keyword in title_lower for keyword in RELEVANT_KEYWORDS):
            return True
            
        return False

def setup(bot: commands.Bot) -> None:
    bot.add_cog(RedditCog(bot))