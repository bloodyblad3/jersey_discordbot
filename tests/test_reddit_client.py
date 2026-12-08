from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from jersey.parsers.reddit import client
from jersey.parsers.reddit.state import RedditStateStore
from jersey.parsers.rss import FeedEntry, HTTPFeedResponse, RSSFetchError

FEED = {
    "guild_id": 123,
    "subreddit": "Example",
    "channel_id": 456,
    "last_post_id": "known-post",
}


@pytest.mark.asyncio
async def test_reddit_unavailable_is_a_non_fatal_empty_cycle(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        client,
        "fetch_feed",
        AsyncMock(side_effect=RSSFetchError("temporary outage")),
    )
    posts = await client.fetch_reddit_posts(
        [FEED],
        "fake-test-key",
        RedditStateStore(tmp_path / "state.sqlite3"),
    )
    assert posts == []


@pytest.mark.asyncio
async def test_not_modified_feed_returns_no_new_posts(tmp_path, monkeypatch) -> None:
    fetch_mock = AsyncMock(return_value=HTTPFeedResponse(304, b"", '"etag"', None))
    monkeypatch.setattr(client, "fetch_feed", fetch_mock)
    posts = await client.fetch_reddit_posts(
        [FEED],
        "fake-test-key",
        RedditStateStore(tmp_path / "state.sqlite3"),
    )
    assert posts == []
    fetch_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_empty_feed_list_does_not_require_reddit_credentials(tmp_path) -> None:
    posts = await client.fetch_reddit_posts(
        [],
        "",
        RedditStateStore(tmp_path / "state.sqlite3"),
    )
    assert posts == []


def _entry(post_id: str) -> FeedEntry:
    return FeedEntry(
        id=post_id,
        title=f"Patch notes {post_id}",
        url=f"https://www.reddit.com/r/Example/comments/{post_id}/title/",
        summary="The weapon balance changes are live.",
        author="author",
        published=None,
        image_url=None,
        categories=(),
    )


def test_existing_cursor_does_not_drop_bursts_larger_than_ten_posts() -> None:
    entries = [_entry(f"post-{index}") for index in range(15, 0, -1)]
    entries.append(_entry("known-post"))

    selected = client.select_new_entries(entries, "known-post")

    assert len(selected) == 15
    assert selected[0].id == "post-15"
    assert selected[-1].id == "post-1"


def test_first_run_collects_all_relevant_entries_in_rss_window() -> None:
    entries = [_entry(f"post-{index}") for index in range(10, 0, -1)]

    selected = client.select_new_entries(entries, None)

    assert [entry.id for entry in selected] == [f"post-{index}" for index in range(10, 0, -1)]


def test_cursor_boundary_excludes_cursor_and_older_entries() -> None:
    entries = [_entry("new-post"), _entry("known-post"), _entry("older-post")]

    selected = client.select_new_entries(entries, "known-post")

    assert [entry.id for entry in selected] == ["new-post"]


def test_missing_cursor_processes_the_entire_current_rss_window() -> None:
    entries = [_entry(f"post-{index}") for index in range(50, 0, -1)]

    selected = client.select_new_entries(entries, "cursor-no-longer-in-window")

    assert [entry.id for entry in selected] == [f"post-{index}" for index in range(50, 0, -1)]


def test_subreddit_partition_is_dynamic_and_isolates_each_source() -> None:
    groups = client._partition_subreddits(["Gamma", "Alpha", "Beta", "Delta", "Epsilon", "Alpha"])

    assert groups == [["alpha"], ["beta"], ["delta"], ["epsilon"], ["gamma"]]
    assert all(len(group) == 1 for group in groups)


@pytest.mark.asyncio
async def test_subreddits_are_polled_one_at_a_time_in_persistent_rotation(
    tmp_path, monkeypatch
) -> None:
    second_feed = {**FEED, "subreddit": "Second", "channel_id": 789}
    entries = [
        FeedEntry(
            id="post-example",
            title="Official update Example",
            url="https://www.reddit.com/r/Example/comments/post-example/title/",
            summary="The next game update includes a new map.",
            author="author",
            published=None,
            image_url=None,
            categories=(),
        ),
        FeedEntry(
            id="post-second",
            title="Patch Second",
            url="https://www.reddit.com/r/Second/comments/post-second/title/",
            summary="Weapon recoil adjustments in the latest patch.",
            author="author",
            published=None,
            image_url=None,
            categories=(),
        ),
    ]
    fetch_mock = AsyncMock(
        side_effect=[
            HTTPFeedResponse(200, b"<feed-one/>", '"etag-one"', None),
            HTTPFeedResponse(200, b"<feed-two/>", '"etag-two"', None),
        ]
    )
    parse_mock = AsyncMock(side_effect=[[entries[0]], [entries[1]]])
    monkeypatch.setattr(client, "fetch_feed", fetch_mock)
    monkeypatch.setattr(client, "parse_feed_async", parse_mock)
    database = tmp_path / "state.sqlite3"
    store = RedditStateStore(database)

    first_posts = await client.fetch_reddit_posts([FEED, second_feed], "test-key", store)
    second_posts = await client.fetch_reddit_posts(
        [FEED, second_feed], "test-key", RedditStateStore(database)
    )

    assert fetch_mock.await_count == 2
    first_url = fetch_mock.await_args_list[0].args[1]
    second_url = fetch_mock.await_args_list[1].args[1]
    assert first_url.startswith("https://api.redlisten.com/r/example/new.rss?")
    assert second_url.startswith("https://api.redlisten.com/r/second/new.rss?")
    assert "+" not in first_url.split("/r/", 1)[1].split("/new.rss", 1)[0]
    assert "+" not in second_url.split("/r/", 1)[1].split("/new.rss", 1)[0]
    assert {post["subreddit"] for post in first_posts} == {"Example"}
    assert {post["subreddit"] for post in second_posts} == {"Second"}


@pytest.mark.asyncio
async def test_force_poll_bypasses_conditional_rss_cache(tmp_path, monkeypatch) -> None:
    import hashlib

    url = "https://api.redlisten.com/r/example/new.rss?limit=50&key=test-key"
    cache_key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    store = RedditStateStore(tmp_path / "force.sqlite3")
    store.update_http_cache(cache_key, '"cached-etag"', "Wed, 01 Jan 2025 00:00:00 GMT")
    fetch_mock = AsyncMock(return_value=HTTPFeedResponse(200, b"<feed/>", None, None))
    monkeypatch.setattr(client, "fetch_feed", fetch_mock)
    monkeypatch.setattr(client, "parse_feed_async", AsyncMock(return_value=[]))

    await client.fetch_reddit_posts([FEED], "test-key", store, force=True)

    assert fetch_mock.await_args is not None
    assert fetch_mock.await_args.kwargs["etag"] is None
    assert fetch_mock.await_args.kwargs["last_modified"] is None


@pytest.mark.asyncio
async def test_initial_fetch_queues_entire_available_window_and_persists_cursor(
    tmp_path, monkeypatch
) -> None:
    feed = {**FEED, "last_post_id": None}
    entries = [_entry(f"post-{index}") for index in range(10, 0, -1)]
    fetch_mock = AsyncMock(return_value=HTTPFeedResponse(200, b"<feed/>", None, None))
    monkeypatch.setattr(client, "fetch_feed", fetch_mock)
    monkeypatch.setattr(client, "parse_feed_async", AsyncMock(return_value=entries))
    store = RedditStateStore(tmp_path / "initial.sqlite3")

    posts = await client.fetch_reddit_posts([feed], "test-key", store)

    assert len(posts) == 10
    assert store.get_cursor("123:example") == "post-10"
    assert {post["post_id"] for post in posts} == {f"post-{index}" for index in range(1, 11)}


@pytest.mark.asyncio
async def test_enqueue_failure_does_not_advance_cursor(tmp_path, monkeypatch) -> None:
    feed = {**FEED, "last_post_id": None}
    entries = [_entry("post-1"), _entry("post-2")]
    store = RedditStateStore(tmp_path / "failed-enqueue.sqlite3")
    enqueue = store.enqueue

    def fail_enqueue(feed_key: str, post: dict[str, Any]) -> bool:
        if str(post["post_id"]) == "post-1":
            raise RuntimeError("simulated disk failure")
        return enqueue(feed_key, post)

    monkeypatch.setattr(store, "enqueue", fail_enqueue)
    monkeypatch.setattr(
        client,
        "fetch_feed",
        AsyncMock(return_value=HTTPFeedResponse(200, b"<feed/>", None, None)),
    )
    monkeypatch.setattr(client, "parse_feed_async", AsyncMock(return_value=entries))

    with pytest.raises(RuntimeError, match="simulated disk failure"):
        await client.fetch_reddit_posts([feed], "test-key", store)

    assert store.get_cursor("123:example") is None
    # The partial insert remains durable; a retry safely deduplicates it.
    assert store.claim_pending()[0]["post_id"] == "post-2"


def test_combined_feed_entry_subreddit_is_extracted_from_permalink() -> None:
    assert client._entry_subreddit(_entry("post-1")) == "example"


@pytest.mark.asyncio
async def test_redlisten_provider_error_text_is_never_logged_or_persisted(
    tmp_path, monkeypatch, caplog
) -> None:
    import logging

    async def fail_fetch(*args, **kwargs):
        raise RSSFetchError("request failed for https://provider.invalid/?key=private-test-key")

    monkeypatch.setattr(client, "fetch_feed", fail_fetch)
    store = RedditStateStore(tmp_path / "reddit.sqlite3")
    with caplog.at_level(logging.WARNING):
        await client.fetch_reddit_posts(
            [{"guild_id": 1, "subreddit": "example", "channel_id": 2}],
            "private-test-key",
            store,
        )
    assert "private-test-key" not in caplog.text
    assert "private-test-key" not in (store.get_fetch_status()["last_error"] or "")


@pytest.mark.asyncio
async def test_queue_threshold_pauses_rss_fetch_and_drains_existing_posts(
    tmp_path, monkeypatch
) -> None:
    store = RedditStateStore(tmp_path / "queue-threshold.sqlite3")
    queued = {
        "post_id": "queued-post",
        "title": "Queued patch notes",
        "url": "https://reddit.com/r/Example/comments/queued-post/title/",
        "summary": "A queued update.",
        "feed_key": "123:example",
    }
    assert store.enqueue("123:example", queued)
    fetch_mock = AsyncMock()
    monkeypatch.setattr(client, "fetch_feed", fetch_mock)

    posts = await client.fetch_reddit_posts(
        [FEED], "test-key", store, max_pending_queue_items=1
    )

    assert [post["post_id"] for post in posts] == ["queued-post"]
    fetch_mock.assert_not_awaited()
    assert store.get_cursor("123:example") == "known-post"


@pytest.mark.asyncio
async def test_queued_posts_are_delivered_without_redlisten_credentials(tmp_path, monkeypatch) -> None:
    store = RedditStateStore(tmp_path / "queue-without-key.sqlite3")
    queued = {
        "post_id": "queued-post",
        "title": "Queued patch notes",
        "url": "https://reddit.com/r/Example/comments/queued-post/title/",
        "summary": "A queued update.",
        "feed_key": "123:example",
    }
    assert store.enqueue("123:example", queued)
    fetch_mock = AsyncMock()
    monkeypatch.setattr(client, "fetch_feed", fetch_mock)

    posts = await client.fetch_reddit_posts([FEED], "", store)

    assert [post["post_id"] for post in posts] == ["queued-post"]
    fetch_mock.assert_not_awaited()
