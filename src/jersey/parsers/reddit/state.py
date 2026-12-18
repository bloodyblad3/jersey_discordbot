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
                CREATE TABLE IF NOT EXISTS reddit_poll_scheduler (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    next_group_index INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS reddit_fetch_status (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    last_attempt_at TEXT,
                    last_success_at TEXT,
                    last_error TEXT,
                    status_changed_at TEXT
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
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at TEXT,
                    last_error TEXT,
                    UNIQUE(feed_key, post_id)
                );
                CREATE INDEX IF NOT EXISTS ix_reddit_queue_status
                    ON reddit_post_queue(status, lease_until, sequence);
                CREATE TABLE IF NOT EXISTS reddit_classification_log (
                    feed_key TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    subreddit TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    rss_tags_json TEXT NOT NULL DEFAULT '[]',
                    categories_json TEXT NOT NULL DEFAULT '[]',
                    decision TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(feed_key, post_id)
                );
                CREATE INDEX IF NOT EXISTS ix_reddit_classification_recent
                    ON reddit_classification_log(updated_at DESC);
                """
            )
            # Add-only upgrades preserve existing queued payloads and leases.
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(reddit_post_queue)")
            }
            for name, definition in (
                ("attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("available_at", "TEXT"),
                ("last_error", "TEXT"),
                ("status_changed_at", "TEXT"),
            ):
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE reddit_post_queue ADD COLUMN {name} {definition}"
                    )
            connection.execute(
                "UPDATE reddit_post_queue SET status_changed_at = "
                "COALESCE(delivered_at, CURRENT_TIMESTAMP) "
                "WHERE status IN ('sent', 'failed') AND status_changed_at IS NULL"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS ix_reddit_queue_available "
                "ON reddit_post_queue(status, available_at, lease_until, sequence)"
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

    def get_poll_group_index(self, group_count: int) -> int:
        """Return the persisted next group without advancing the round-robin pointer."""
        if group_count <= 0:
            raise ValueError("group_count must be positive")
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO reddit_poll_scheduler(id, next_group_index) VALUES (1, 0)"
            )
            row = connection.execute(
                "SELECT next_group_index FROM reddit_poll_scheduler WHERE id = 1"
            ).fetchone()
        return int(row["next_group_index"]) % group_count

    def advance_poll_group_index(self, group_count: int, current_index: int) -> None:
        """Persist the group after a successful fetch so failures retry the same group."""
        if group_count <= 0:
            raise ValueError("group_count must be positive")
        next_index = (int(current_index) + 1) % group_count
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO reddit_poll_scheduler(id, next_group_index) VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET next_group_index = excluded.next_group_index
                """,
                (next_index,),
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

    def record_classification(
        self,
        *,
        feed_key: str,
        post_id: str,
        subreddit: str,
        title: str,
        url: str,
        rss_tags: list[str],
        categories: list[str],
        decision: str,
        reason: str,
    ) -> None:
        """Persist the latest decision for a post without growing history on every poll."""
        now = datetime.now(UTC).isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO reddit_classification_log(
                    feed_key, post_id, subreddit, title, url, rss_tags_json,
                    categories_json, decision, reason, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(feed_key, post_id) DO UPDATE SET
                    title = excluded.title,
                    url = excluded.url,
                    rss_tags_json = excluded.rss_tags_json,
                    categories_json = excluded.categories_json,
                    decision = excluded.decision,
                    reason = excluded.reason,
                    updated_at = excluded.updated_at
                """,
                (
                    feed_key,
                    post_id,
                    subreddit,
                    title[:512],
                    url[:2048],
                    json.dumps(rss_tags[:25], ensure_ascii=False),
                    json.dumps(categories[:25], ensure_ascii=False),
                    decision,
                    reason[:500],
                    now,
                    now,
                ),
            )
            connection.execute(
                "DELETE FROM reddit_classification_log WHERE updated_at < ?",
                ((datetime.now(UTC) - timedelta(days=30)).isoformat(),),
            )
            connection.execute(
                """
                DELETE FROM reddit_classification_log
                WHERE rowid NOT IN (
                    SELECT rowid FROM reddit_classification_log
                    ORDER BY updated_at DESC LIMIT 5000
                )
                """
            )

    def get_recent_classifications(
        self, *, limit: int = 20, feed_key: str | None = None
    ) -> list[dict[str, Any]]:
        safe_limit = min(max(int(limit), 1), 100)
        with self._connect() as connection:
            if feed_key is None:
                rows = connection.execute(
                    "SELECT * FROM reddit_classification_log ORDER BY updated_at DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM reddit_classification_log WHERE feed_key = ? "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (feed_key, safe_limit),
                ).fetchall()
        return [
            {
                **dict(row),
                "rss_tags": json.loads(row["rss_tags_json"]),
                "categories": json.loads(row["categories_json"]),
            }
            for row in rows
        ]

    def get_classification_stats(self, *, days: int = 7) -> dict[str, int]:
        safe_days = min(max(int(days), 1), 30)
        since = (datetime.now(UTC) - timedelta(days=safe_days)).isoformat()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT decision, COUNT(*) AS count
                FROM reddit_classification_log
                WHERE updated_at >= ?
                GROUP BY decision
                """,
                (since,),
            ).fetchall()
        counts = {str(row["decision"]): int(row["count"]) for row in rows}
        return {"accepted": counts.get("ACCEPT", 0), "rejected": counts.get("REJECT", 0)}

    def count_pending(self, *, feed_keys: list[str] | None = None) -> int:
        """Count queued or leased deliveries, optionally for enabled feed keys."""
        if feed_keys is not None and not feed_keys:
            return 0
        query = "SELECT COUNT(*) FROM reddit_post_queue WHERE status IN ('pending', 'leased')"
        parameters: tuple[object, ...] = ()
        if feed_keys is not None:
            placeholders = ", ".join("?" for _ in feed_keys)
            query += f" AND feed_key IN ({placeholders})"
            parameters = tuple(feed_keys)
        with self._connect() as connection:
            count = connection.execute(query, parameters).fetchone()[0]
        return int(count)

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

    def claim_pending(
        self,
        lease_seconds: int = 720,
        *,
        batch_size: int = 25,
        max_attempts: int = 8,
        feed_keys: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Atomically lease a bounded batch, optionally scoped to enabled feeds."""
        if lease_seconds <= 0 or batch_size <= 0 or max_attempts <= 0:
            raise ValueError("lease_seconds, batch_size and max_attempts must be positive")
        batch_size = min(batch_size, 100)
        now = datetime.now(UTC)
        cutoff = now.isoformat()
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        token = uuid.uuid4().hex
        if feed_keys is not None and not feed_keys:
            return []
        feed_json = json.dumps(feed_keys) if feed_keys is not None else None
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                UPDATE reddit_post_queue
                SET status = 'failed', claim_token = NULL, lease_until = NULL,
                    status_changed_at = ?,
                    last_error = COALESCE(last_error, 'Maximum delivery attempts exceeded')
                WHERE attempts >= ? AND (
                    status = 'pending'
                    OR (status = 'leased' AND lease_until <= ?)
                )
                AND (? IS NULL OR feed_key IN (SELECT value FROM json_each(?)))
                """,
                (cutoff, max_attempts, cutoff, feed_json, feed_json),
            )
            rows = connection.execute(
                """
                SELECT sequence, payload FROM reddit_post_queue
                WHERE attempts < ? AND (
                    (status = 'pending' AND (available_at IS NULL OR available_at <= ?))
                    OR (status = 'leased' AND lease_until <= ?)
                )
                AND (? IS NULL OR feed_key IN (SELECT value FROM json_each(?)))
                ORDER BY sequence ASC
                LIMIT ?
                """,
                (max_attempts, cutoff, cutoff, feed_json, feed_json, batch_size),
            ).fetchall()
            if not rows:
                return []
            sequences = [int(row["sequence"]) for row in rows]
            connection.executemany(
                """
                UPDATE reddit_post_queue
                SET status = 'leased', claim_token = ?, lease_until = ?,
                    attempts = attempts + 1, available_at = NULL
                WHERE sequence = ?
                """,
                [(token, lease_until, sequence) for sequence in sequences],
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
                    SET status = 'sent', delivered_at = ?, status_changed_at = ?,
                        claim_token = NULL, lease_until = NULL
                    WHERE feed_key = ? AND post_id = ? AND claim_token = ? AND status = 'leased'
                    """,
                    (
                        delivered_at,
                        delivered_at,
                        str(item["feed_key"]),
                        str(item["post_id"]),
                        str(item["claim_token"]),
                    ),
                )
                updated += cursor.rowcount
        return updated

    def release(
        self,
        items: list[dict[str, Any]],
        *,
        error: str | None = None,
        max_attempts: int = 8,
    ) -> int:
        """Return failed deliveries to the queue with bounded exponential backoff."""
        updated = 0
        now = datetime.now(UTC)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for item in items:
                row = connection.execute(
                    """
                    SELECT attempts FROM reddit_post_queue
                    WHERE feed_key = ? AND post_id = ? AND claim_token = ? AND status = 'leased'
                    """,
                    (
                        str(item["feed_key"]),
                        str(item["post_id"]),
                        str(item["claim_token"]),
                    ),
                ).fetchone()
                if row is None:
                    continue
                attempts = int(row["attempts"])
                exhausted = attempts >= max_attempts
                delay = min(30 * (2 ** max(attempts - 1, 0)), 3600)
                available_at = None if exhausted else (now + timedelta(seconds=delay)).isoformat()
                cursor = connection.execute(
                    """
                    UPDATE reddit_post_queue
                    SET status = ?, claim_token = NULL, lease_until = NULL,
                        available_at = ?, status_changed_at = ?, last_error = ?
                    WHERE feed_key = ? AND post_id = ? AND claim_token = ? AND status = 'leased'
                    """,
                    (
                        "failed" if exhausted else "pending",
                        available_at,
                        now.isoformat() if exhausted else None,
                        (error or "Delivery failed; scheduled for retry")[:500],
                        str(item["feed_key"]),
                        str(item["post_id"]),
                        str(item["claim_token"]),
                    ),
                )
                updated += cursor.rowcount
        return updated

    def cleanup(
        self,
        *,
        sent_retention_days: int = 14,
        failed_retention_days: int = 30,
        usage_retention_months: int = 12,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Prune terminal queue records and obsolete monthly usage counters."""
        if min(sent_retention_days, failed_retention_days, usage_retention_months) < 1:
            raise ValueError("Retention periods must be at least one")
        current = (now or datetime.now(UTC)).astimezone(UTC)
        sent_cutoff = (current - timedelta(days=sent_retention_days)).isoformat()
        failed_cutoff = (current - timedelta(days=failed_retention_days)).isoformat()
        usage_cutoff = current.replace(day=1) - timedelta(days=usage_retention_months * 31)
        with self._connect() as connection:
            sent = connection.execute(
                "DELETE FROM reddit_post_queue WHERE status = 'sent' AND status_changed_at < ?",
                (sent_cutoff,),
            ).rowcount
            failed = connection.execute(
                "DELETE FROM reddit_post_queue WHERE status = 'failed' AND status_changed_at < ?",
                (failed_cutoff,),
            ).rowcount
            usage = connection.execute(
                "DELETE FROM reddit_monthly_usage WHERE month < ?",
                (usage_cutoff.strftime("%Y-%m"),),
            ).rowcount
        return {"sent_queue": sent, "failed_queue": failed, "monthly_usage": usage}
