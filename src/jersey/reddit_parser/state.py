from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


class RedditStateStore:
    """Durable parser queue, HTTP validators and feed cursors backed by SQLite."""

    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            (
                Path(self.database_path)
                .expanduser()
                .resolve()
                .parent.mkdir(parents=True, exist_ok=True)
            )
        self._initialise()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA busy_timeout=30000")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialise(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS reddit_feed_cursors (
                    feed_key TEXT PRIMARY KEY,
                    post_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reddit_http_cache (
                    url TEXT PRIMARY KEY,
                    etag TEXT,
                    last_modified TEXT
                );
                CREATE TABLE IF NOT EXISTS reddit_monthly_usage (
                    month TEXT PRIMARY KEY,
                    request_count INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reddit_fetch_status (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    last_attempt_at TEXT,
                    last_success_at TEXT,
                    last_error TEXT
                );
                CREATE TABLE IF NOT EXISTS reddit_post_queue (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    feed_key TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    claim_token TEXT,
                    lease_until TEXT,
                    delivered_at TEXT,
                    UNIQUE(feed_key, post_id)
                );
                CREATE INDEX IF NOT EXISTS ix_reddit_queue_status
                    ON reddit_post_queue(status, lease_until, sequence);
                """
            )

    def seed_cursor(self, feed_key: str, post_id: str | None) -> None:
        if not post_id:
            return
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO reddit_feed_cursors(feed_key, post_id) VALUES (?, ?)",
                (feed_key, post_id),
            )

    def get_cursor(self, feed_key: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT post_id FROM reddit_feed_cursors WHERE feed_key = ?", (feed_key,)
            ).fetchone()
        return str(row["post_id"]) if row else None

    def set_cursor(self, feed_key: str, post_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO reddit_feed_cursors(feed_key, post_id) VALUES (?, ?)
                ON CONFLICT(feed_key) DO UPDATE SET post_id = excluded.post_id
                """,
                (feed_key, post_id),
            )

    def get_http_cache(self, url: str) -> tuple[str | None, str | None]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT etag, last_modified FROM reddit_http_cache WHERE url = ?", (url,)
            ).fetchone()
        return (row["etag"], row["last_modified"]) if row else (None, None)

    def update_http_cache(
        self,
        url: str,
        etag: str | None,
        last_modified: str | None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO reddit_http_cache(url, etag, last_modified) VALUES (?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    etag = COALESCE(excluded.etag, reddit_http_cache.etag),
                    last_modified = COALESCE(excluded.last_modified, reddit_http_cache.last_modified)
                """,
                (url, etag, last_modified),
            )

    def reserve_monthly_request(self, limit: int, now: datetime | None = None) -> bool:
        """Atomically reserve one request in the current UTC calendar month."""
        current = (now or datetime.now(UTC)).astimezone(UTC)
        month = current.strftime("%Y-%m")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT request_count FROM reddit_monthly_usage WHERE month = ?", (month,)
            ).fetchone()
            count = int(row["request_count"]) if row else 0
            if count >= limit:
                return False
            connection.execute(
                """
                INSERT INTO reddit_monthly_usage(month, request_count) VALUES (?, 1)
                ON CONFLICT(month) DO UPDATE SET request_count = request_count + 1
                """,
                (month,),
            )
            return True

    def get_monthly_request_count(self, now: datetime | None = None) -> int:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        month = current.strftime("%Y-%m")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT request_count FROM reddit_monthly_usage WHERE month = ?", (month,)
            ).fetchone()
        return int(row["request_count"]) if row else 0


    def record_fetch_result(self, *, success: bool, error: str | None = None) -> None:
        """Persist the latest RSS attempt, retaining the timestamp of the last success."""
        timestamp = datetime.now(UTC).isoformat()
        last_error = None if success else (error or "Unknown RSS fetch error")[:500]
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO reddit_fetch_status(id, last_attempt_at, last_success_at, last_error)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    last_attempt_at = excluded.last_attempt_at,
                    last_success_at = CASE
                        WHEN excluded.last_error IS NULL THEN excluded.last_success_at
                        ELSE reddit_fetch_status.last_success_at
                    END,
                    last_error = excluded.last_error
                """,
                (timestamp, timestamp if success else None, last_error),
            )

    def get_fetch_status(self) -> dict[str, str | None]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT last_attempt_at, last_success_at, last_error "
                "FROM reddit_fetch_status WHERE id = 1"
            ).fetchone()
        if row is None:
            return {"last_attempt_at": None, "last_success_at": None, "last_error": None}
        return {
            "last_attempt_at": row["last_attempt_at"],
            "last_success_at": row["last_success_at"],
            "last_error": row["last_error"],
        }

    def enqueue(self, feed_key: str, post: dict[str, Any]) -> bool:
        post_id = str(post["post_id"])
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO reddit_post_queue(feed_key, post_id, payload)
                VALUES (?, ?, ?)
                """,
                (feed_key, post_id, json.dumps(post, ensure_ascii=False)),
            )
            return cursor.rowcount == 1

    def claim_pending(self, lease_seconds: int = 720) -> list[dict[str, Any]]:
        """Atomically lease pending rows so two bot instances cannot claim the same batch."""
        now = datetime.now(UTC)
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        token = uuid.uuid4().hex
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cutoff = now.isoformat()
            rows = connection.execute(
                """
                SELECT payload FROM reddit_post_queue
                WHERE status = 'pending'
                   OR (status = 'leased' AND lease_until < ?)
                ORDER BY sequence ASC
                """,
                (cutoff,),
            ).fetchall()
            if not rows:
                return []
            # BEGIN IMMEDIATE holds SQLite's writer lock between selection and update.
            # Reusing the predicate makes the lease update static and parameterized.
            connection.execute(
                """
                UPDATE reddit_post_queue
                SET status = 'leased', claim_token = ?, lease_until = ?
                WHERE status = 'pending'
                   OR (status = 'leased' AND lease_until < ?)
                """,
                (token, lease_until, cutoff),
            )
            claimed: list[dict[str, Any]] = []
            for row in rows:
                payload = json.loads(row["payload"])
                payload["claim_token"] = token
                claimed.append(payload)
            return claimed

    def acknowledge(self, items: list[dict[str, Any]]) -> int:
        delivered_at = datetime.now(UTC).isoformat()
        updated = 0
        with self._connect() as connection:
            for item in items:
                cursor = connection.execute(
                    """
                    UPDATE reddit_post_queue
                    SET status = 'sent', delivered_at = ?, claim_token = NULL, lease_until = NULL
                    WHERE feed_key = ? AND post_id = ? AND claim_token = ? AND status = 'leased'
                    """,
                    (
                        delivered_at,
                        str(item["feed_key"]),
                        str(item["post_id"]),
                        str(item["claim_token"]),
                    ),
                )
                updated += cursor.rowcount
        return updated

    def release(self, items: list[dict[str, Any]]) -> int:
        updated = 0
        with self._connect() as connection:
            for item in items:
                cursor = connection.execute(
                    """
                    UPDATE reddit_post_queue
                    SET status = 'pending', claim_token = NULL, lease_until = NULL
                    WHERE feed_key = ? AND post_id = ? AND claim_token = ? AND status = 'leased'
                    """,
                    (
                        str(item["feed_key"]),
                        str(item["post_id"]),
                        str(item["claim_token"]),
                    ),
                )
                updated += cursor.rowcount
        return updated
