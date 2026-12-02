from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from typing import Any
from urllib.parse import quote

import aiohttp

from jersey.parsers.rss import FeedEntry, RSSFetchError, fetch_feed, parse_feed_async
from jersey.reddit_parser.state import RedditStateStore

log = logging.getLogger(__name__)

RELEVANT_KEYWORDS = (
    "patch",
    "update",
    "hotfix",
    "version",
    "leak",
    "official",
    "announcement",
    "notes",
    "balance",
    "nerf",
    "buff",
    "dlc",
    "new hero",
    "new item",
    "event",
    "battle pass",
    "treasure",
)


def is_relevant(entry: FeedEntry) -> bool:
    """Keep the original Jersey title-keyword filter unchanged."""
    title = entry.title.casefold()
    return any(keyword in title for keyword in RELEVANT_KEYWORDS)


def select_new_entries(entries: list[FeedEntry], cursor: str | None) -> list[FeedEntry]:
    """Select posts newer than the cursor without dropping burst traffic."""
    selected: list[FeedEntry] = []
    initial_limit = 3 if cursor is None else None
    for entry in entries:
        if cursor and entry.id == cursor:
            break
        if is_relevant(entry):
            selected.append(entry)
        if initial_limit is not None and len(selected) >= initial_limit:
            break
    return selected


def _feed_key(feed: dict[str, Any]) -> str:
    return f"{int(feed['guild_id'])}:{str(feed['subreddit']).casefold()}"


def _normalise_post(feed: dict[str, Any], entry: FeedEntry) -> dict[str, Any]:
    return {
        **entry.to_dict(),
        "post_id": entry.id,
        "guild_id": int(feed["guild_id"]),
        "subreddit": str(feed["subreddit"]),
        "channel_id": int(feed["channel_id"]),
        "feed_key": _feed_key(feed),
    }


async def fetch_reddit_posts(
    feeds: list[dict[str, Any]],
    token: str,
    store: RedditStateStore,
    *,
    concurrency: int = 5,
) -> list[dict[str, Any]]:
    """Fetch configured subreddit RSS feeds and return durably queued, leased posts."""
    if not feeds:
        pending = store.claim_pending()
        log.info("No feeds configured; reclaimed %d queued Reddit posts", len(pending))
        return pending
    if not token:
        raise ValueError("FETCHLAYER_TOKEN is required to fetch Reddit feeds")

    log.info("Starting Reddit fetch for %d configured subreddit(s)", len(feeds))
    timeout = aiohttp.ClientTimeout(total=20, connect=7, sock_read=15)
    connector = aiohttp.TCPConnector(limit=max(concurrency, 1))
    semaphore = asyncio.Semaphore(max(concurrency, 1))
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:

        async def fetch_one(feed: dict[str, Any]) -> None:
            subreddit = str(feed["subreddit"]).removeprefix("r/").strip("/")
            if not subreddit:
                log.warning("Skipping a Reddit feed with an empty subreddit")
                return
            feed_key = _feed_key(feed)
            store.seed_cursor(feed_key, feed.get("last_post_id"))
            url = (
                f"https://api.fetchlayer.dev/feed/{quote(token, safe='')}"
                f"/r/{quote(subreddit, safe='')}/new/.rss"
            )
            cache_key = hashlib.sha256(url.encode("utf-8")).hexdigest()
            etag, last_modified = store.get_http_cache(cache_key)
            log.info("Fetching r/%s RSS feed", subreddit)
            try:
                response = await fetch_feed(
                    session,
                    url,
                    etag=etag,
                    last_modified=last_modified,
                    semaphore=semaphore,
                )
            except RSSFetchError as exc:
                log.warning("Reddit feed r/%s temporarily unavailable (%s)", subreddit, exc)
                return
            if response.etag or response.last_modified:
                store.update_http_cache(cache_key, response.etag, response.last_modified)
            if response.status == 304:
                log.info("r/%s has not changed (HTTP 304)", subreddit)
                return
            public_source = f"https://www.reddit.com/r/{quote(subreddit, safe='')}/new/"
            try:
                entries = await parse_feed_async(response.body, source_url=public_source)
            except ValueError as exc:
                log.warning("Invalid RSS response for r/%s (%s)", subreddit, type(exc).__name__)
                return

            cursor = store.get_cursor(feed_key)
            relevant_count = sum(1 for entry in entries if is_relevant(entry))
            selected = select_new_entries(entries, cursor)
            log.info(
                "r/%s: RSS entries=%d, keyword matches=%d, selected new=%d, cursor=%s",
                subreddit,
                len(entries),
                relevant_count,
                len(selected),
                "set" if cursor else "initial",
            )
            queued = 0
            if selected:
                for entry in reversed(selected):
                    queued += int(store.enqueue(feed_key, _normalise_post(feed, entry)))
                store.set_cursor(feed_key, selected[0].id)
            log.info("r/%s: queued %d new post(s)", subreddit, queued)

        results = await asyncio.gather(
            *(fetch_one(feed) for feed in feeds),
            return_exceptions=True,
        )
        for feed, result in zip(feeds, results, strict=True):
            if isinstance(result, BaseException):
                log.error(
                    "Unexpected parser error for r/%s: %s",
                    feed.get("subreddit", "<unknown>"),
                    result,
                    exc_info=(type(result), result, result.__traceback__),
                )
    claimed = store.claim_pending()
    log.info("Reddit fetch complete: leased %d post(s) for Discord delivery", len(claimed))
    return claimed


async def run_fetch_from_environment(
    payload: dict[str, Any], database_path: str
) -> list[dict[str, Any]]:
    token = os.environ.get("FETCHLAYER_TOKEN", "")
    store = RedditStateStore(database_path)
    feeds = payload.get("feeds", [])
    if not isinstance(feeds, list):
        raise ValueError("Input JSON field 'feeds' must be an array")
    return await fetch_reddit_posts(feeds, token, store)
