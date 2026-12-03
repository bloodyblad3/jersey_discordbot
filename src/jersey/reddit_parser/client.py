from __future__ import annotations

import hashlib
import logging
import os
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

import aiohttp

from jersey.parsers.rss import FeedEntry, RSSFetchError, fetch_feed, parse_feed_async
from jersey.reddit_parser.state import RedditStateStore

log = logging.getLogger(__name__)
MONTHLY_REQUEST_BUDGET = 950
MAX_ENTRIES_PER_FEED = 50

NEWS_TITLE_PATTERNS = (
    re.compile(
        r"\b(news|announcement|announced|announcing|official|reveal(?:ed)?|teaser|trailer)\b"
    ),
    re.compile(r"\b(datamin(?:e|ed|ing)|data[- ]mine(?:d|s|ing)?)\b"),
    re.compile(r"\b(leak(?:s|ed|ing)?|leaked content)\b"),
    re.compile(
        r"\b(patch(?: notes)?|hotfix|release notes|release date|launch date|update notes|"
        r"developer update|dev update|balance changes)\b"
    ),
    re.compile(r"\b(version|build)\s*(?:v|#)?\d+(?:\.\d+)*\b"),
    re.compile(r"\b(roadmap|battle pass|dlc announcement|expansion announcement)\b"),
)
EXCLUDED_TITLE_PATTERNS = (
    re.compile(
        r"\b(meme|memes|shitpost|shit post|funny|joke|humor|cosplay|fan ?art|"
        r"discussion|speculation|theory|question|poll|guide|tutorial|"
        r"gameplay|screenshot|clip|tier list|showcase|review|reaction|"
        r"opinion|thoughts|wishlist|fan ?made|concept art)\b"
    ),
)


def is_relevant(entry: FeedEntry) -> bool:
    """Accept only news, announcements, datamines and leaks based on the post title."""
    title = entry.title.casefold()
    if any(pattern.search(title) for pattern in EXCLUDED_TITLE_PATTERNS):
        return False
    return any(pattern.search(title) for pattern in NEWS_TITLE_PATTERNS)


def select_new_entries(entries: list[FeedEntry], cursor: str | None) -> list[FeedEntry]:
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


def _entry_subreddit(entry: FeedEntry) -> str | None:
    path_parts = [unquote(part) for part in urlparse(entry.url).path.split("/") if part]
    for index, part in enumerate(path_parts[:-1]):
        if part.casefold() == "r":
            return path_parts[index + 1].casefold()
    for category in entry.categories:
        match = re.search(r"(?:^|/)r/([^/]+)", category, flags=re.IGNORECASE)
        if match:
            return match.group(1).casefold()
    return None


async def fetch_reddit_posts(
    feeds: list[dict[str, Any]],
    token: str,
    store: RedditStateStore,
    *,
    concurrency: int = 1,
) -> list[dict[str, Any]]:
    if not feeds:
        pending = store.claim_pending()
        log.info("No feeds configured; reclaimed %d queued Reddit posts", len(pending))
        return pending
    if not token:
        raise ValueError("REDLISTEN_KEY is required to fetch Reddit RSS feeds")

    feeds_by_subreddit: dict[str, list[dict[str, Any]]] = {}
    for feed in feeds:
        subreddit = str(feed["subreddit"]).removeprefix("r/").strip("/")
        if not subreddit:
            log.warning("Skipping a Reddit feed with an empty subreddit")
            continue
        key = subreddit.casefold()
        feeds_by_subreddit.setdefault(key, []).append(feed)
        store.seed_cursor(_feed_key(feed), feed.get("last_post_id"))

    if not feeds_by_subreddit:
        return store.claim_pending()

    communities = "+".join(
        quote(str(group[0]["subreddit"]).removeprefix("r/").strip("/"), safe="")
        for group in feeds_by_subreddit.values()
    )
    url = (
        f"https://api.redlisten.com/r/{communities}/new.rss"
        f"?limit={MAX_ENTRIES_PER_FEED}&key={quote(token, safe='')}"
    )
    cache_key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    log.info(
        "Starting Reddit RSS fetch: %d configured destination(s), %d unique subreddit(s), "
        "one combined request",
        len(feeds),
        len(feeds_by_subreddit),
    )
    if not store.reserve_monthly_request(MONTHLY_REQUEST_BUDGET):
        log.error(
            "Reddit RSS monthly safety budget exhausted (%d/%d); polling paused "
            "until the next UTC calendar month",
            MONTHLY_REQUEST_BUDGET,
            MONTHLY_REQUEST_BUDGET,
        )
        store.record_fetch_result(success=False, error="Monthly request safety budget exhausted")
        return store.claim_pending()

    timeout = aiohttp.ClientTimeout(total=30, connect=7, sock_read=20)
    connector = aiohttp.TCPConnector(limit=max(concurrency, 1))
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        etag, last_modified = store.get_http_cache(cache_key)
        try:
            response = await fetch_feed(
                session, url, etag=etag, last_modified=last_modified, retries=1
            )
        except RSSFetchError as exc:
            log.warning("Combined Reddit RSS feed temporarily unavailable (%s)", exc)
            store.record_fetch_result(success=False, error=str(exc))
            return store.claim_pending()
        if response.status == 304:
            log.info("Combined Reddit RSS feed has not changed (HTTP 304)")
            store.record_fetch_result(success=True)
            return store.claim_pending()
        if response.etag or response.last_modified:
            store.update_http_cache(cache_key, response.etag, response.last_modified)
        try:
            entries = await parse_feed_async(response.body, source_url="https://www.reddit.com/")
        except ValueError as exc:
            log.warning("Invalid Redlisten RSS response (%s)", type(exc).__name__)
            store.record_fetch_result(
                success=False, error=f"Invalid RSS response: {type(exc).__name__}"
            )
            return store.claim_pending()
        store.record_fetch_result(success=True)

    entries_by_subreddit: dict[str, list[FeedEntry]] = {
        subreddit: [] for subreddit in feeds_by_subreddit
    }
    unrouted = 0
    for entry in entries:
        subreddit = _entry_subreddit(entry)
        if subreddit not in entries_by_subreddit:
            unrouted += 1
            log.debug("Skipping RSS entry with unknown subreddit route: %s", entry.id)
            continue
        entries_by_subreddit[subreddit].append(entry)
    if unrouted:
        log.warning("Could not route %d entr(y/ies) from the combined RSS feed", unrouted)

    for subreddit, destination_feeds in feeds_by_subreddit.items():
        community_entries = entries_by_subreddit[subreddit]
        relevant_count = sum(1 for entry in community_entries if is_relevant(entry))
        total_queued = 0
        total_selected = 0
        for feed in destination_feeds:
            feed_key = _feed_key(feed)
            cursor = store.get_cursor(feed_key)
            selected = select_new_entries(community_entries, cursor)
            total_selected = max(total_selected, len(selected))
            if selected:
                for entry in reversed(selected):
                    total_queued += int(store.enqueue(feed_key, _normalise_post(feed, entry)))
                store.set_cursor(feed_key, selected[0].id)
        log.info(
            "r/%s: RSS entries=%d, keyword matches=%d, selected new=%d, queued=%d",
            destination_feeds[0]["subreddit"],
            len(community_entries),
            relevant_count,
            total_selected,
            total_queued,
        )

    claimed = store.claim_pending()
    log.info("Reddit fetch complete: leased %d post(s) for Discord delivery", len(claimed))
    return claimed


async def run_fetch_from_environment(
    payload: dict[str, Any], database_path: str
) -> list[dict[str, Any]]:
    token = os.environ.get("REDLISTEN_KEY", "")
    store = RedditStateStore(database_path)
    feeds = payload.get("feeds", [])
    if not isinstance(feeds, list):
        raise ValueError("Input JSON field 'feeds' must be an array")
    return await fetch_reddit_posts(feeds, token, store)
