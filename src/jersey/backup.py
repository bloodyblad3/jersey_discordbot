from __future__ import annotations

import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.engine import make_url


def _database_path(database_url: str) -> Path:
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite") or not url.database or url.database == ":memory:":
        raise ValueError("Backup utility supports file-backed SQLite databases only.")
    return Path(url.database).expanduser().resolve()


def _connect_readonly(path: Path) -> sqlite3.Connection:
    uri = f"file:{path.as_posix()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=30)
    connection.execute("PRAGMA busy_timeout=30000")
    return connection


def _verify_integrity(connection: sqlite3.Connection) -> None:
    result = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
    if result != ["ok"]:
        raise sqlite3.DatabaseError("SQLite integrity_check failed.")


def _copy_database(source: Path, destination: Path) -> None:
    with closing(_connect_readonly(source)) as source_connection:
        with closing(sqlite3.connect(destination, timeout=30)) as destination_connection:
            source_connection.backup(destination_connection, pages=256, sleep=0.1)
            destination_connection.commit()
            _verify_integrity(destination_connection)
    os.chmod(destination, 0o600)


def backup_database(
    source: Path,
    directory: Path,
    *,
    retention_days: int = 14,
) -> Path:
    """Create and verify a consistent SQLite backup before pruning old copies."""
    source = source.expanduser().resolve()
    directory = directory.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"SQLite database does not exist: {source}")
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")

    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".jersey-backup-", suffix=".tmp", dir=directory
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    destination = directory / f"jersey-{timestamp}.sqlite3"
    try:
        _copy_database(source, temporary)
        os.replace(temporary, destination)
        os.chmod(destination, 0o600)
    finally:
        temporary.unlink(missing_ok=True)

    # Retention runs only after the new backup has been atomically installed
    # and passed SQLite's integrity_check.
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    for old_backup in directory.glob("jersey-*.sqlite3"):
        if old_backup == destination:
            continue
        try:
            modified = datetime.fromtimestamp(old_backup.stat().st_mtime, UTC)
            if modified < cutoff:
                old_backup.unlink()
        except OSError:
            # A retention cleanup failure must not invalidate the verified backup.
            continue
    return destination


def restore_database(
    backup: Path,
    target: Path,
    *,
    pre_restore_directory: Path,
) -> Path | None:
    """Restore a verified backup atomically; preserve the pre-restore database."""
    backup = backup.expanduser().resolve()
    target = target.expanduser().resolve()
    if not backup.is_file():
        raise FileNotFoundError(f"Backup file does not exist: {backup}")
    if backup == target:
        raise ValueError("Backup and restore target must be different files.")

    with closing(_connect_readonly(backup)) as backup_connection:
        _verify_integrity(backup_connection)

    target.parent.mkdir(parents=True, exist_ok=True)
    pre_restore = None
    if target.exists():
        pre_restore = backup_database(target, pre_restore_directory)

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.restore-", suffix=".tmp", dir=target.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        _copy_database(backup, temporary)
        if target.exists():
            # The bot must be stopped. Checkpoint the old WAL before replacing
            # the main file so stale sidecars cannot be replayed onto the restore.
            with closing(sqlite3.connect(target, timeout=30)) as current:
                checkpoint = current.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if checkpoint is not None and int(checkpoint[0]) != 0:
                    raise sqlite3.OperationalError("Could not checkpoint the target SQLite WAL.")
            Path(f"{target}-wal").unlink(missing_ok=True)
            Path(f"{target}-shm").unlink(missing_ok=True)
        os.replace(temporary, target)
        os.chmod(target, 0o600)
    finally:
        temporary.unlink(missing_ok=True)
    return pre_restore


def main() -> None:
    from jersey.config import settings

    parser = argparse.ArgumentParser(description="Safe SQLite backup and restore for Jersey")
    subparsers = parser.add_subparsers(dest="action", required=True)
    backup_parser = subparsers.add_parser("backup")
    backup_parser.add_argument("--source", type=Path, default=_database_path(settings.database_url))
    backup_parser.add_argument("--directory", type=Path, default=Path("./backups"))
    backup_parser.add_argument("--retention-days", type=int, default=14)

    restore_parser = subparsers.add_parser("restore")
    restore_parser.add_argument("backup", type=Path)
    restore_parser.add_argument(
        "--target", type=Path, default=_database_path(settings.database_url)
    )
    restore_parser.add_argument("--pre-restore-directory", type=Path, default=Path("./backups"))
    restore_parser.add_argument(
        "--offline-confirmed",
        action="store_true",
        help="Confirm that the bot is stopped and no process has the target database open.",
    )

    args = parser.parse_args()
    if args.action == "backup":
        print(backup_database(args.source, args.directory, retention_days=args.retention_days))
        return
    if not args.offline_confirmed:
        parser.error("restore requires --offline-confirmed; stop the bot before restoring")
    pre_restore = restore_database(
        args.backup,
        args.target,
        pre_restore_directory=args.pre_restore_directory,
    )
    if pre_restore:
        print(f"Pre-restore backup: {pre_restore}")
    print(f"Restored database: {args.target.resolve()}")


if __name__ == "__main__":
    main()
