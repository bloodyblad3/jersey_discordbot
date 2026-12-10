from __future__ import annotations

from jersey.parsers.reddit.state import RedditStateStore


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


def test_failed_delivery_is_retried_after_backoff(tmp_path) -> None:
    import sqlite3

    database = tmp_path / "reddit.sqlite3"
    store = RedditStateStore(database)
    store.enqueue("42:example", post())
    claimed = store.claim_pending()
    assert store.release(claimed, error="temporary API failure") == 1
    assert store.claim_pending() == []

    # Move the persisted retry deadline into the past without sleeping.
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE reddit_post_queue SET available_at = '2000-01-01T00:00:00+00:00'"
        )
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
    for _ in range(980):
        assert store.reserve_monthly_request(980, now)
    assert store.get_monthly_request_count(now) == 980
    assert not store.reserve_monthly_request(980, now)
    next_month = datetime(2027, 1, 1, tzinfo=UTC)
    assert store.get_monthly_request_count(next_month) == 0
    assert store.reserve_monthly_request(980, next_month)


def test_claim_pending_is_bounded(tmp_path) -> None:
    store = RedditStateStore(tmp_path / "reddit.sqlite3")
    for index in range(60):
        assert store.enqueue("42:example", post(f"post-{index}"))
    claimed = store.claim_pending(batch_size=7)
    assert len(claimed) == 7
    assert len(store.claim_pending(batch_size=1000)) == 53


def test_expired_lease_can_be_reclaimed_after_worker_crash(tmp_path) -> None:
    import sqlite3

    database = tmp_path / "reddit.sqlite3"
    store = RedditStateStore(database)
    store.enqueue("42:example", post())
    first_claim = store.claim_pending(lease_seconds=1)
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE reddit_post_queue SET lease_until = '2000-01-01T00:00:00+00:00'")
    recovered = store.claim_pending()
    assert len(recovered) == 1
    assert recovered[0]["claim_token"] != first_claim[0]["claim_token"]


def test_concurrent_workers_never_claim_the_same_queue_item(tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    store = RedditStateStore(tmp_path / "reddit.sqlite3")
    for index in range(40):
        store.enqueue("42:example", post(f"post-{index}"))

    def claim_batch(_: int):
        return RedditStateStore(store.database_path).claim_pending(batch_size=10)

    with ThreadPoolExecutor(max_workers=4) as executor:
        batches = list(executor.map(claim_batch, range(4)))
    identifiers = [item["post_id"] for batch in batches for item in batch]
    assert len(identifiers) == 40
    assert len(set(identifiers)) == 40


def test_retry_limit_moves_record_to_failed_without_deleting_payload(tmp_path) -> None:
    import sqlite3

    database = tmp_path / "reddit.sqlite3"
    store = RedditStateStore(database)
    store.enqueue("42:example", post())
    for attempt in range(8):
        claimed = store.claim_pending(max_attempts=8)
        assert len(claimed) == 1
        assert store.release(claimed, max_attempts=8) == 1
        if attempt < 7:
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "UPDATE reddit_post_queue SET available_at = '2000-01-01T00:00:00+00:00'"
                )
    assert store.claim_pending(max_attempts=8) == []
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT status, payload FROM reddit_post_queue WHERE post_id = 'post-1'"
        ).fetchone()
    assert row[0] == "failed"
    assert '"post_id": "post-1"' in row[1]



def test_expired_lease_at_retry_limit_is_marked_failed_after_worker_crash(tmp_path) -> None:
    import sqlite3
    from datetime import UTC, datetime

    database = tmp_path / "reddit.sqlite3"
    store = RedditStateStore(database)
    assert store.enqueue("42:example", post())

    # Simulate a worker crashing after its final permitted claim.
    claimed = store.claim_pending(lease_seconds=1, max_attempts=1)
    assert len(claimed) == 1
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE reddit_post_queue SET lease_until = '2000-01-01T00:00:00+00:00'"
        )

    # The exhausted, expired lease is not delivered again, but must become terminal.
    assert store.claim_pending(max_attempts=1) == []
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT status, claim_token, lease_until, status_changed_at, last_error "
            "FROM reddit_post_queue WHERE post_id = 'post-1'"
        ).fetchone()

    assert row is not None
    assert row[0] == "failed"
    assert row[1] is None
    assert row[2] is None
    assert isinstance(row[3], str)
    assert datetime.fromisoformat(row[3]).tzinfo is not None
    assert row[4] == "Maximum delivery attempts exceeded"


def test_poll_group_rotation_persists_across_store_instances(tmp_path) -> None:
    database = tmp_path / "scheduler.sqlite3"
    first = RedditStateStore(database)

    assert first.get_poll_group_index(2) == 0
    first.advance_poll_group_index(2, 0)
    second = RedditStateStore(database)
    assert second.get_poll_group_index(2) == 1
    second.advance_poll_group_index(2, 1)
    assert RedditStateStore(database).get_poll_group_index(2) == 0


def test_poll_group_rotation_adapts_when_group_count_changes(tmp_path) -> None:
    store = RedditStateStore(tmp_path / "scheduler-resize.sqlite3")
    store.advance_poll_group_index(2, 1)

    assert store.get_poll_group_index(3) == 0
    store.advance_poll_group_index(3, 0)
    assert store.get_poll_group_index(3) == 1


def test_cleanup_removes_only_expired_terminal_queue_items(tmp_path) -> None:
    import sqlite3
    from datetime import UTC, datetime, timedelta

    database = tmp_path / "reddit.sqlite3"
    store = RedditStateStore(database)
    store.enqueue("42:example", post("sent-old"))
    sent = store.claim_pending()
    store.acknowledge(sent)
    store.enqueue("42:example", post("pending-new"))
    store.enqueue("42:example", post("failed-old"))
    store.claim_pending(batch_size=2)
    old = (datetime.now(UTC) - timedelta(days=40)).isoformat()
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE reddit_post_queue SET status_changed_at = ? "
            "WHERE post_id IN ('sent-old', 'failed-old')",
            (old,),
        )
        connection.execute(
            "UPDATE reddit_post_queue SET status = 'failed', status_changed_at = ? "
            "WHERE post_id = 'failed-old'",
            (old,),
        )
    result = store.cleanup()
    assert result["sent_queue"] == 1
    assert result["failed_queue"] == 1
    with sqlite3.connect(database) as connection:
        remaining = {row[0] for row in connection.execute("SELECT post_id FROM reddit_post_queue")}
    assert remaining == {"pending-new"}


def test_pending_queue_count_includes_leases_and_scopes_feed_keys(tmp_path) -> None:
    store = RedditStateStore(tmp_path / "reddit.sqlite3")
    assert store.enqueue("42:example", post("one"))
    assert store.enqueue("42:example", post("two"))
    assert store.enqueue("43:other", {**post("three"), "feed_key": "43:other"})

    leased = store.claim_pending(batch_size=1, feed_keys=["42:example"])
    assert len(leased) == 1
    assert store.count_pending(feed_keys=["42:example"]) == 2
    assert store.count_pending(feed_keys=["43:other"]) == 1
    assert store.count_pending(feed_keys=[]) == 0

    assert store.acknowledge(leased) == 1
    assert store.count_pending(feed_keys=["42:example"]) == 1
