from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jersey.backup import backup_database, backup_databases, restore_database


def create_database(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS records (value TEXT NOT NULL)")
        connection.execute("INSERT INTO records(value) VALUES (?)", (value,))


def test_backup_api_captures_committed_wal_data_and_verifies_integrity(tmp_path) -> None:
    source = tmp_path / "source.sqlite3"
    writer = sqlite3.connect(source)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("CREATE TABLE records (value TEXT NOT NULL)")
    writer.execute("INSERT INTO records VALUES ('committed in WAL')")
    writer.commit()
    try:
        backup = backup_database(source, tmp_path / "backups")
        with sqlite3.connect(backup) as connection:
            assert (
                connection.execute("SELECT value FROM records").fetchone()[0] == "committed in WAL"
            )
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert backup.stat().st_mode & 0o077 == 0
    finally:
        writer.close()


def test_backup_set_contains_both_verified_databases(tmp_path) -> None:
    main = tmp_path / "data" / "jersey.db"
    reddit = tmp_path / "data" / "reddit_state.sqlite3"
    create_database(main, "main database")
    create_database(reddit, "reddit state")

    backup_set = backup_databases(main, reddit, tmp_path / "backups")
    assert (backup_set / "jersey.db").is_file()
    assert (backup_set / "reddit_state.sqlite3").is_file()
    assert (backup_set / "manifest.json").is_file()
    for filename, expected in (
        ("jersey.db", "main database"),
        ("reddit_state.sqlite3", "reddit state"),
    ):
        with sqlite3.connect(backup_set / filename) as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert connection.execute("SELECT value FROM records").fetchone()[0] == expected


def test_backup_set_enforces_count_retention(tmp_path) -> None:
    main = tmp_path / "jersey.db"
    reddit = tmp_path / "reddit.db"
    create_database(main, "main")
    create_database(reddit, "reddit")
    directory = tmp_path / "backups"

    first = backup_databases(main, reddit, directory, retention_count=2)
    second = backup_databases(main, reddit, directory, retention_count=2)
    third = backup_databases(main, reddit, directory, retention_count=2)

    assert not first.exists()
    assert second.exists()
    assert third.exists()
    assert len(list(directory.glob("jersey-*"))) == 2


def test_backup_set_size_limit_does_not_delete_existing_sets(tmp_path) -> None:
    main = tmp_path / "jersey.db"
    reddit = tmp_path / "reddit.db"
    create_database(main, "main")
    create_database(reddit, "reddit")
    directory = tmp_path / "backups"
    existing = backup_databases(main, reddit, directory)

    with pytest.raises(OSError, match="exceeds the configured backup limit"):
        backup_databases(main, reddit, directory, max_size_bytes=1)

    assert existing.exists()


def test_restore_preserves_pre_restore_database_and_replaces_target(tmp_path) -> None:
    source = tmp_path / "source.sqlite3"
    target = tmp_path / "target.sqlite3"
    create_database(source, "from backup")
    create_database(target, "existing live data")
    backup = backup_database(source, tmp_path / "backups")

    pre_restore = restore_database(
        backup,
        target,
        pre_restore_directory=tmp_path / "pre-restore",
    )
    assert pre_restore is not None
    with sqlite3.connect(target) as connection:
        assert connection.execute("SELECT value FROM records").fetchone()[0] == "from backup"
    with sqlite3.connect(pre_restore) as connection:
        assert connection.execute("SELECT value FROM records").fetchone()[0] == "existing live data"


def test_backup_failure_does_not_prune_existing_backups(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source.sqlite3"
    create_database(source, "safe")
    directory = tmp_path / "backups"
    directory.mkdir()
    old_backup = directory / "jersey-old.sqlite3"
    create_database(old_backup, "keep")
    old_time = (datetime.now(UTC) - timedelta(days=90)).timestamp()
    os.utime(old_backup, (old_time, old_time))

    def fail_copy(_source: Path, _destination: Path) -> None:
        raise sqlite3.DatabaseError("simulated backup failure")

    monkeypatch.setattr("jersey.backup._copy_database", fail_copy)
    with pytest.raises(sqlite3.DatabaseError):
        backup_database(source, directory, retention_days=1)
    assert old_backup.exists()


def test_backup_set_refuses_to_create_a_missing_database(tmp_path) -> None:
    main = tmp_path / "data" / "jersey.db"
    reddit = tmp_path / "data" / "reddit_state.sqlite3"
    directory = tmp_path / "backups"
    create_database(main, "main database")

    with pytest.raises(FileNotFoundError, match="reddit_state.sqlite3"):
        backup_databases(main, reddit, directory)

    assert main.is_file()
    assert not reddit.exists()
    assert not directory.exists()


def test_single_backup_enforces_size_limit_and_preserves_existing_backup(tmp_path) -> None:
    source = tmp_path / "source.sqlite3"
    create_database(source, "safe data")
    directory = tmp_path / "backups"
    existing = backup_database(source, directory)

    with pytest.raises(OSError, match="exceeds the configured backup limit"):
        backup_database(source, directory, max_size_bytes=1)

    assert existing.exists()
    assert len(list(directory.glob("jersey-*.sqlite3"))) == 1


def test_restore_rejects_invalid_backup_and_preserves_current_database(tmp_path) -> None:
    target = tmp_path / "target.sqlite3"
    create_database(target, "live data")
    invalid_backup = tmp_path / "invalid.sqlite3"
    invalid_backup.write_bytes(b"not a SQLite database")

    with pytest.raises(sqlite3.DatabaseError):
        restore_database(
            invalid_backup,
            target,
            pre_restore_directory=tmp_path / "pre-restore",
        )

    with sqlite3.connect(target) as connection:
        assert connection.execute("SELECT value FROM records").fetchone()[0] == "live data"
    assert not (tmp_path / "pre-restore").exists()
