from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections import Counter
from typing import Any
from urllib.parse import quote, unquote, urlparse

import aiohttp

from jersey.parsers.rss import FeedEntry, RSSFetchError, fetch_feed, parse_feed_async
from jersey.reddit_parser.flair import (
    disabled_flairs_from_json,
    extract_flair_tags,
    normalize_flair,
    passes_flair_policy,
)
from jersey.reddit_parser.relevance import classify_entry, priority_for_categories
from jersey.reddit_parser.relevance import is_relevant as is_relevant
from jersey.reddit_parser.state import RedditStateStore

log = logging.getLogger(__name__)
MONTHLY_REQUEST_BUDGET = 950
MAX_ENTRIES_PER_FEED = 50


_CRITICAL_CATEGORIES = frozenset({"HOTFIX", "KNOWN_ISSUES"})


def _enabled_categories(feed: dict[str, Any]) -> set[str] | None:
    raw = feed.get("filter_categories_json")
    if raw in (None, "", "null"):
        return None
    try:
        value = json.loads(str(raw)) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        log.warning(
            "Invalid Reddit category policy for %s; using all categories", feed.get("subreddit")
        )
        return None
    if not isinstance(value, list):
        return None
    return {str(item) for item in value if isinstance(item, str)}


def _passes_category_policy(entry: FeedEntry, enabled_categories: set[str] | None) -> bool:
    result = classify_entry(entry)
    if not result.relevant:
        return False
    if enabled_categories is None:
        return True
    # Critical operational fixes and officially acknowledged service incidents
    # remain visible even when a user disables ordinary content categories.
    return bool(result.categories & (enabled_categories | _CRITICAL_CATEGORIES))


def _passes_flair_policy(
    entry: FeedEntry,
    disabled_flairs: frozenset[str],
) -> bool:
    """Return whether a present flair independently approves this post.

    Missing flair is not a rejection by the flair policy, but it is not a
    positive flair signal either: the semantic filter remains responsible for
    posts that carry no flair metadata. Unknown, non-empty tags remain allowed.
    """
    tags = extract_flair_tags(entry.categories)
    return bool(tags) and passes_flair_policy(tags, disabled_flairs)


def _evaluate_entry_filters(
    entry: FeedEntry,
    enabled_categories: set[str] | None,
    disabled_flairs: frozenset[str],
) -> tuple[Any, bool, bool]:
    """Evaluate semantic and flair filters independently (logical OR at merge)."""
    classification = classify_entry(entry)
    semantic_accepted = classification.relevant and (
        enabled_categories is None
        or bool(classification.categories & (enabled_categories | _CRITICAL_CATEGORIES))
    )
    flair_accepted = _passes_flair_policy(entry, disabled_flairs)
    return classification, semantic_accepted, flair_accepted


def select_new_entries(
    entries: list[FeedEntry],
    cursor: str | None,
    enabled_categories: set[str] | None = None,
    flair_policy_json: str | None = None,
    subreddit: str = "",
) -> list[FeedEntry]:
    """Select posts approved by either independent filter, without duplicates."""
    boundary = next(
        (index for index, entry in enumerate(entries) if cursor and entry.id == cursor),
        len(entries),
    )
    disabled_flairs = disabled_flairs_from_json(flair_policy_json, subreddit)
    selected: dict[str, FeedEntry] = {}
    for entry in entries[:boundary]:
        _, semantic_accepted, flair_accepted = _evaluate_entry_filters(
            entry, enabled_categories, disabled_flairs
        )
        if semantic_accepted or flair_accepted:
            selected.setdefault(entry.id, entry)
    return list(selected.values())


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
        "flair": ", ".join(extract_flair_tags(entry.categories)),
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
    feeds = [feed for feed in feeds if bool(feed.get("enabled", True))]
    if not feeds:
        log.info("All Reddit feeds are disabled; no RSS request or delivery claim was made")
        return []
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
        return store.claim_pending(feed_keys=[_feed_key(feed) for feed in feeds])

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
        return store.claim_pending(feed_keys=[_feed_key(feed) for feed in feeds])

    timeout = aiohttp.ClientTimeout(total=30, connect=7, sock_read=20)
    connector = aiohttp.TCPConnector(limit=max(concurrency, 1))
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        etag, last_modified = store.get_http_cache(cache_key)
        try:
            response = await fetch_feed(
                session, url, etag=etag, last_modified=last_modified, retries=1
            )
        except RSSFetchError as exc:
            # Never persist or log provider exception text: request URLs may carry API keys.
            error_type = type(exc).__name__
            log.warning("Combined Reddit RSS feed temporarily unavailable (%s)", error_type)
            store.record_fetch_result(success=False, error=f"RSS fetch failed ({error_type})")
            return store.claim_pending(feed_keys=[_feed_key(feed) for feed in feeds])
        if response.status == 304:
            log.info("Combined Reddit RSS feed has not changed (HTTP 304)")
            store.record_fetch_result(success=True)
            return store.claim_pending(feed_keys=[_feed_key(feed) for feed in feeds])
        if response.etag or response.last_modified:
            store.update_http_cache(cache_key, response.etag, response.last_modified)
        try:
            entries = await parse_feed_async(response.body, source_url="https://www.reddit.com/")
        except ValueError as exc:
            log.warning("Invalid Redlisten RSS response (%s)", type(exc).__name__)
            store.record_fetch_result(
                success=False, error=f"Invalid RSS response: {type(exc).__name__}"
            )
            return store.claim_pending(feed_keys=[_feed_key(feed) for feed in feeds])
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
        classifications = [classify_entry(entry) for entry in community_entries]
        relevant_count = sum(result.relevant for result in classifications)
        category_counts = Counter(
            category
            for result in classifications
            for category in result.categories
            if category != "OTHER"
        )
        rejection_counts = Counter(
            result.reason for result in classifications if not result.relevant
        )
        rejected_samples = [
            f"{entry.title[:90]!r}: {result.reason}"
            for entry, result in zip(community_entries, classifications, strict=True)
            if not result.relevant
        ][:5]

        total_queued = 0
        total_new = 0
        for feed in destination_feeds:
            feed_key = _feed_key(feed)
            cursor = store.get_cursor(feed_key)
            enabled_categories = _enabled_categories(feed)
            flair_policy_json = feed.get("allowed_flairs_json")
            subreddit = str(feed["subreddit"])
            disabled_flairs = disabled_flairs_from_json(
                str(flair_policy_json) if flair_policy_json is not None else None,
                subreddit,
            )
            boundary = next(
                (
                    index
                    for index, entry in enumerate(community_entries)
                    if cursor and entry.id == cursor
                ),
                len(community_entries),
            )
            new_entry_ids = {entry.id for entry in community_entries[:boundary]}
            # Evaluate both filters independently, then merge by post ID. A
            # rejection from one filter never cancels approval from the other.
            evaluations: dict[str, tuple[Any, bool, bool]] = {}
            selected_by_id: dict[str, FeedEntry] = {}
            filter_sources_by_id: dict[str, tuple[str, ...]] = {}
            for entry in community_entries[:boundary]:
                evaluation = _evaluate_entry_filters(entry, enabled_categories, disabled_flairs)
                evaluations.setdefault(entry.id, evaluation)
                _, semantic_accepted, flair_accepted = evaluation
                if semantic_accepted or flair_accepted:
                    selected_by_id.setdefault(entry.id, entry)
                    sources = tuple(
                        source
                        for source, accepted in (
                            ("semantic", semantic_accepted),
                            ("flair", flair_accepted),
                        )
                        if accepted
                    )
                    previous = filter_sources_by_id.get(entry.id, ())
                    filter_sources_by_id[entry.id] = tuple(dict.fromkeys((*previous, *sources)))

            selected = list(selected_by_id.values())
            selected_ids = set(selected_by_id)
            total_new += len(selected)
            for entry, classification in zip(community_entries, classifications, strict=True):
                if entry.id not in new_entry_ids:
                    continue
                allowed = entry.id in selected_ids
                reason = classification.reason
                if allowed:
                    sources = filter_sources_by_id.get(entry.id, ())
                    reason = (
                        "accepted by both independent filters"
                        if len(sources) == 2
                        else f"accepted by {sources[0]} filter"
                    )
                elif classification.relevant:
                    tags = extract_flair_tags(entry.categories)
                    disabled_tags = [tag for tag in tags if normalize_flair(tag) in disabled_flairs]
                    if disabled_tags:
                        reason = (
                            f"flair disabled by this subreddit policy: {', '.join(disabled_tags)}"
                        )
                    else:
                        reason = "filtered by semantic category settings; no flair approval"
                store.record_classification(
                    feed_key=feed_key,
                    post_id=entry.id,
                    subreddit=str(feed["subreddit"]),
                    title=entry.title,
                    url=entry.url,
                    rss_tags=list(entry.categories),
                    categories=sorted(classification.categories),
                    decision="ACCEPT" if allowed else "REJECT",
                    reason=reason,
                )
            # Enqueue oldest first so claim_pending preserves chronological delivery.
            for entry in reversed(selected):
                post = _normalise_post(feed, entry)
                classification = classify_entry(entry)
                post["classifier_categories"] = sorted(classification.categories)
                post["classifier_reason"] = classification.reason
                post["filter_sources"] = list(filter_sources_by_id.get(entry.id, ()))
                post["priority"] = priority_for_categories(classification.categories)
                total_queued += int(store.enqueue(feed_key, post))

            # Move the cursor only after every relevant entry in the returned window
            # has been durably inserted. If enqueue fails, this line is not reached;
            # the next poll safely re-processes the same window and SQLite dedupes it.
            if community_entries:
                if cursor and not any(entry.id == cursor for entry in community_entries):
                    log.warning(
                        "r/%s: cursor %s is outside the latest %d-entry RSS window; "
                        "processing every available entry in this window",
                        feed["subreddit"],
                        cursor,
                        len(community_entries),
                    )
                store.set_cursor(feed_key, community_entries[0].id)

        log.info(
            "r/%s: RSS entries=%d, classified important=%d, excluded=%d, "
            "new=%d, queued=%d, categories=%s, rejection_reasons=%s",
            destination_feeds[0]["subreddit"],
            len(community_entries),
            relevant_count,
            len(community_entries) - relevant_count,
            total_new,
            total_queued,
            dict(category_counts),
            dict(rejection_counts),
        )
        for sample in rejected_samples:
            log.debug("r/%s: excluded RSS sample %s", destination_feeds[0]["subreddit"], sample)

    claimed = store.claim_pending(feed_keys=[_feed_key(feed) for feed in feeds])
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
