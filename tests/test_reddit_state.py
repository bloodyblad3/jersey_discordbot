from __future__ import annotations

from jersey.reddit_parser.state import RedditStateStore


def post(post_id: str = "post-1") -> dict[str, str]:
    return {
        "post_id": post_id,
        "title": "Patch notes",
        "url": "https://reddit.com/r/example/1",
        "summary": "News",
        "feed_key": "42:example",
    }


def test_queue_deduplicates_posts_and_acknowledges_delivery(tmp_path) -> None:
    database = tmp_path / "reddit.sqlite3"
    store = RedditStateStore(database)
    assert store.enqueue("42:example", post())
    assert not store.enqueue("42:example", post())

    claimed = store.claim_pending()
    assert len(claimed) == 1
    assert claimed[0]["claim_token"]
    assert RedditStateStore(database).claim_pending() == []

    # Acknowledgement survives constructing a brand-new parser/store instance.
    assert RedditStateStore(database).acknowledge(claimed) == 1
    assert RedditStateStore(database).claim_pending() == []


def test_failed_delivery_can_be_released_for_retry(tmp_path) -> None:
    store = RedditStateStore(tmp_path / "reddit.sqlite3")
    store.enqueue("42:example", post())
    claimed = store.claim_pending()
    assert store.release(claimed) == 1
    retried = store.claim_pending()
    assert len(retried) == 1
    assert retried[0]["post_id"] == "post-1"
    assert retried[0]["claim_token"] != claimed[0]["claim_token"]


def test_cursor_and_http_validators_are_persistent(tmp_path) -> None:
    database = tmp_path / "reddit.sqlite3"
    first = RedditStateStore(database)
    first.seed_cursor("42:example", "old-post")
    first.update_http_cache("url-hash", '"etag-value"', "Wed, 01 Jan 2025 00:00:00 GMT")

    second = RedditStateStore(database)
    assert second.get_cursor("42:example") == "old-post"
    assert second.get_http_cache("url-hash") == (
        '"etag-value"',
        "Wed, 01 Jan 2025 00:00:00 GMT",
    )


def test_fetch_health_keeps_last_success_after_a_failed_attempt(tmp_path) -> None:
    from datetime import UTC, datetime

    store = RedditStateStore(tmp_path / "reddit.sqlite3")
    store.record_fetch_result(success=True)
    first_success = store.get_fetch_status()["last_success_at"]
    store.record_fetch_result(success=False, error="provider unavailable")

    status = RedditStateStore(tmp_path / "reddit.sqlite3").get_fetch_status()
    assert status["last_attempt_at"] is not None
    assert status["last_success_at"] == first_success
    assert status["last_error"] == "provider unavailable"


def test_monthly_request_budget_keeps_reserved_requests(tmp_path) -> None:
    from datetime import UTC, datetime

    store = RedditStateStore(tmp_path / "reddit.sqlite3")
    now = datetime(2026, 12, 3, tzinfo=UTC)
    for _ in range(950):
        assert store.reserve_monthly_request(950, now)
    assert store.get_monthly_request_count(now) == 950
    assert not store.reserve_monthly_request(950, now)
    next_month = datetime(2027, 1, 1, tzinfo=UTC)
    assert store.get_monthly_request_count(next_month) == 0
    assert store.reserve_monthly_request(950, next_month)
