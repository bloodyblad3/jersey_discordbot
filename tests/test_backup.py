from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jersey.backup import backup_database, restore_database


def create_database(path: Path, value: str) -> None:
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
                connection.execute("SELECT value FROM records").fetchone()[0]
                == "committed in WAL"
            )
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert backup.stat().st_mode & 0o077 == 0
    finally:
        writer.close()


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
