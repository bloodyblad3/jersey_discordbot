from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from jersey.parsers.rss import FeedEntry, HTTPFeedResponse, RSSFetchError
from jersey.reddit_parser import client
from jersey.reddit_parser.state import RedditStateStore

FEED = {
    "guild_id": 123,
    "subreddit": "Example",
    "channel_id": 456,
    "allowed_flairs": [],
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
        "fake-test-token",
        RedditStateStore(tmp_path / "state.sqlite3"),
    )
    assert posts == []


@pytest.mark.asyncio
async def test_not_modified_feed_returns_no_new_posts(tmp_path, monkeypatch) -> None:
    fetch_mock = AsyncMock(return_value=HTTPFeedResponse(304, b"", '"etag"', None))
    monkeypatch.setattr(client, "fetch_feed", fetch_mock)
    posts = await client.fetch_reddit_posts(
        [FEED],
        "fake-test-token",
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
        title=f"Update {post_id}",
        url=f"https://reddit.com/r/example/{post_id}",
        summary="Patch information",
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


def test_first_run_keeps_three_post_bootstrap_limit() -> None:
    entries = [_entry(f"post-{index}") for index in range(10, 0, -1)]

    selected = client.select_new_entries(entries, None)

    assert [entry.id for entry in selected] == ["post-10", "post-9", "post-8"]


def test_cursor_boundary_excludes_cursor_and_older_entries() -> None:
    entries = [_entry("new-post"), _entry("known-post"), _entry("older-post")]

    selected = client.select_new_entries(entries, "known-post")

    assert [entry.id for entry in selected] == ["new-post"]
