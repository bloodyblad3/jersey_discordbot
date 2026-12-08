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

from jersey.parsers.reddit.flair import (
    disabled_flairs_from_json,
    extract_flair_tags,
    known_flairs_from_json,
    normalize_flair,
    passes_flair_policy,
)
from jersey.parsers.reddit.relevance import classify_entry, priority_for_categories
from jersey.parsers.reddit.relevance import is_relevant as is_relevant
from jersey.parsers.reddit.state import RedditStateStore
from jersey.parsers.rss import FeedEntry, RSSFetchError, fetch_feed, parse_feed_async

log = logging.getLogger(__name__)
MONTHLY_REQUEST_BUDGET = 980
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


def _passes_flair_policy(
    entry: FeedEntry,
    disabled_flairs: frozenset[str],
    known_flairs: frozenset[str],
) -> bool:
    """Return whether a known, enabled flair independently approves this post.

    Unknown and missing tags are neutral: they cannot approve by themselves,
    but they never prevent the semantic filter from accepting real news.
    """
    tags = extract_flair_tags(entry.categories, _entry_subreddit(entry) or "")
    return bool(tags) and passes_flair_policy(tags, disabled_flairs, known_flairs)


def _evaluate_entry_filters(
    entry: FeedEntry,
    enabled_categories: set[str] | None,
    disabled_flairs: frozenset[str],
    known_flairs: frozenset[str],
) -> tuple[Any, bool, bool]:
    """Evaluate semantic and flair filters independently (logical OR at merge)."""
    classification = classify_entry(entry)
    semantic_accepted = classification.relevant and (
        enabled_categories is None
        or bool(classification.categories & (enabled_categories | _CRITICAL_CATEGORIES))
    )
    flair_accepted = _passes_flair_policy(entry, disabled_flairs, known_flairs)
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
    known_flairs = known_flairs_from_json(flair_policy_json, subreddit)
    selected: dict[str, FeedEntry] = {}
    for entry in entries[:boundary]:
        _, semantic_accepted, flair_accepted = _evaluate_entry_filters(
            entry, enabled_categories, disabled_flairs, known_flairs
        )
        if semantic_accepted or flair_accepted:
            selected.setdefault(entry.id, entry)
    return list(selected.values())


def _feed_key(feed: dict[str, Any]) -> str:
    return f"{int(feed['guild_id'])}:{str(feed['subreddit']).casefold()}"


def _partition_subreddits(subreddits: list[str]) -> list[list[str]]:
    """Return one dynamically discovered subreddit per RSS request.

    A combined Redlisten response has a shared 50-entry cap. Keeping each
    subreddit isolated prevents a busy community from starving quieter feeds.
    The returned order is deterministic; the persisted scheduler rotates it.
    """
    unique = sorted(
        {
            str(subreddit).removeprefix("r/").strip("/").casefold()
            for subreddit in subreddits
            if str(subreddit).removeprefix("r/").strip("/")
        }
    )
    return [[subreddit] for subreddit in unique]


def _normalise_post(feed: dict[str, Any], entry: FeedEntry) -> dict[str, Any]:
    return {
        **entry.to_dict(),
        "post_id": entry.id,
        "guild_id": int(feed["guild_id"]),
        "subreddit": str(feed["subreddit"]),
        "channel_id": int(feed["channel_id"]),
        "feed_key": _feed_key(feed),
        "flair": ", ".join(extract_flair_tags(entry.categories, str(feed["subreddit"]))),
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
    force: bool = False,
    max_pending_queue_items: int = 5000,
) -> list[dict[str, Any]]:
    if not feeds:
        pending = store.claim_pending()
        log.info("No feeds configured; reclaimed %d queued Reddit posts", len(pending))
        return pending
    feeds = [feed for feed in feeds if bool(feed.get("enabled", True))]
    if not feeds:
        log.info("All Reddit feeds are disabled; no RSS request or delivery claim was made")
        return []
    feeds_by_subreddit: dict[str, list[dict[str, Any]]] = {}
    all_feed_keys: list[str] = []
    for feed in feeds:
        subreddit = str(feed["subreddit"]).removeprefix("r/").strip("/")
        if not subreddit:
            log.warning("Skipping a Reddit feed with an empty subreddit")
            continue
        key = subreddit.casefold()
        feeds_by_subreddit.setdefault(key, []).append(feed)
        feed_key = _feed_key(feed)
        all_feed_keys.append(feed_key)
        store.seed_cursor(feed_key, feed.get("last_post_id"))

    if max_pending_queue_items < 1:
        raise ValueError("max_pending_queue_items must be positive")
    pending_count = store.count_pending(feed_keys=all_feed_keys)
    if pending_count >= max_pending_queue_items:
        log.warning(
            "Reddit active delivery queue reached its configured threshold (%d/%d); "
            "pausing new RSS fetches while draining queued posts",
            pending_count,
            max_pending_queue_items,
        )
        return store.claim_pending(feed_keys=all_feed_keys)
    if not token:
        log.warning("REDLISTEN_KEY is not configured; delivering queued Reddit posts only")
        return store.claim_pending(feed_keys=all_feed_keys)

    groups = _partition_subreddits(list(feeds_by_subreddit))
    if not groups:
        return store.claim_pending(feed_keys=all_feed_keys)

    group_index = store.get_poll_group_index(len(groups))
    selected_subreddits = groups[group_index]
    selected_feeds_by_subreddit = {
        subreddit: feeds_by_subreddit[subreddit] for subreddit in selected_subreddits
    }
    subreddit = selected_subreddits[0]
    url = (
        f"https://api.redlisten.com/r/{quote(subreddit, safe='')}/new.rss"
        f"?limit={MAX_ENTRIES_PER_FEED}&key={quote(token, safe='')}"
    )
    cache_key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    log.info(
        "Starting Reddit RSS fetch: source=%d/%d, subreddit=%s, destinations=%d, "
        "force=%s, limit=%d",
        group_index + 1,
        len(groups),
        subreddit,
        sum(len(group) for group in selected_feeds_by_subreddit.values()),
        force,
        MAX_ENTRIES_PER_FEED,
    )
    if not store.reserve_monthly_request(MONTHLY_REQUEST_BUDGET):
        log.error(
            "Reddit RSS monthly safety budget exhausted (%d/%d); polling paused "
            "until the next UTC calendar month",
            MONTHLY_REQUEST_BUDGET,
            MONTHLY_REQUEST_BUDGET,
        )
        store.record_fetch_result(success=False, error="Monthly request safety budget exhausted")
        return store.claim_pending(feed_keys=all_feed_keys)

    timeout = aiohttp.ClientTimeout(total=30, connect=7, sock_read=20)
    connector = aiohttp.TCPConnector(limit=max(concurrency, 1))
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        etag, last_modified = (None, None) if force else store.get_http_cache(cache_key)
        try:
            response = await fetch_feed(
                session, url, etag=etag, last_modified=last_modified, retries=1
            )
        except RSSFetchError as exc:
            # Never persist or log provider exception text: request URLs may carry API keys.
            error_type = type(exc).__name__
            log.warning("Reddit RSS group fetch temporarily unavailable (%s)", error_type)
            store.record_fetch_result(success=False, error=f"RSS fetch failed ({error_type})")
            return store.claim_pending(feed_keys=all_feed_keys)
        if response.status == 304:
            log.info(
                "Reddit RSS source %d/%d has not changed (HTTP 304)",
                group_index + 1,
                len(groups),
            )
            store.record_fetch_result(success=True)
            store.advance_poll_group_index(len(groups), group_index)
            return store.claim_pending(feed_keys=all_feed_keys)
        if response.etag or response.last_modified:
            store.update_http_cache(cache_key, response.etag, response.last_modified)
        try:
            entries = await parse_feed_async(response.body, source_url="https://www.reddit.com/")
        except ValueError as exc:
            log.warning("Invalid Redlisten RSS response (%s)", type(exc).__name__)
            store.record_fetch_result(
                success=False, error=f"Invalid RSS response: {type(exc).__name__}"
            )
            return store.claim_pending(feed_keys=all_feed_keys)
        store.record_fetch_result(success=True)

    entries_by_subreddit: dict[str, list[FeedEntry]] = {
        subreddit: [] for subreddit in selected_subreddits
    }
    unrouted = 0
    for entry in entries:
        subreddit = _entry_subreddit(entry)
        if subreddit is None and len(selected_subreddits) == 1:
            # A dedicated /r/<name>/ feed is already scoped by the provider;
            # some RSS variants omit subreddit metadata from individual items.
            subreddit = selected_subreddits[0]
        if subreddit not in entries_by_subreddit:
            unrouted += 1
            log.debug("Skipping RSS entry with unknown subreddit route: %s", entry.id)
            continue
        entries_by_subreddit[subreddit].append(entry)
    if unrouted:
        log.warning("Could not route %d entr(y/ies) from the selected RSS group", unrouted)

    for subreddit, destination_feeds in selected_feeds_by_subreddit.items():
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
            subreddit_name = str(feed["subreddit"])
            policy_json = str(flair_policy_json) if flair_policy_json is not None else None
            disabled_flairs = disabled_flairs_from_json(policy_json, subreddit_name)
            known_flairs = known_flairs_from_json(policy_json, subreddit_name)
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
            selected_by_id: dict[str, FeedEntry] = {}
            filter_sources_by_id: dict[str, tuple[str, ...]] = {}
            for entry in community_entries[:boundary]:
                _, semantic_accepted, flair_accepted = _evaluate_entry_filters(
                    entry, enabled_categories, disabled_flairs, known_flairs
                )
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
                    priority = priority_for_categories(classification.categories)
                    reason = (
                        "accepted by both independent filters"
                        if len(sources) == 2
                        else f"accepted by {sources[0]} filter"
                    )
                    reason = f"{reason}; priority={priority}"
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
                    subreddit=subreddit_name,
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
                sources = filter_sources_by_id.get(entry.id, ())
                post["classifier_categories"] = sorted(classification.categories)
                post["classifier_reason"] = classification.reason
                post["filter_sources"] = list(sources)
                post["accepted_by"] = list(sources)
                post["priority_source"] = "semantic" if "semantic" in sources else "flair"
                post["priority"] = priority_for_categories(classification.categories)
                total_queued += int(store.enqueue(feed_key, post))

            # Advance each feed cursor only after every entry in the returned
            # window has been durably inserted. SQLite deduplicates safe replays.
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

    # Rotate only after a successful response and durable processing. A failed
    # request is retried on the next cycle instead of silently skipping its group.
    store.advance_poll_group_index(len(groups), group_index)
    # Claim pending posts for every enabled feed, not only the group fetched now.
    # This keeps delivery independent from the RSS polling rotation.
    claimed = store.claim_pending(feed_keys=all_feed_keys)
    log.info(
        "Reddit fetch complete: source=%d/%d, subreddit=%s, leased=%d post(s) for Discord delivery",
        group_index + 1,
        len(groups),
        subreddit,
        len(claimed),
    )
    return claimed


async def run_fetch_from_environment(
    payload: dict[str, Any], database_path: str
) -> list[dict[str, Any]]:
    token = os.environ.get("REDLISTEN_KEY", "")
    store = RedditStateStore(database_path)
    feeds = payload.get("feeds", [])
    if not isinstance(feeds, list):
        raise ValueError("Input JSON field 'feeds' must be an array")
    max_pending_queue_items = int(os.environ.get("REDDIT_QUEUE_MAX_PENDING", "5000"))
    return await fetch_reddit_posts(
        feeds,
        token,
        store,
        force=bool(payload.get("force", False)),
        max_pending_queue_items=max_pending_queue_items,
    )
