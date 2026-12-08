from __future__ import annotations

import argparse
import json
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


def _database_size_estimate(path: Path) -> int:
    with closing(_connect_readonly(path)) as connection:
        page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
        page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
    return page_count * page_size


def _require_database(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"SQLite database does not exist: {path}")


def backup_databases(
    main_database: Path,
    reddit_database: Path,
    directory: Path,
    *,
    retention_count: int = 14,
    max_size_bytes: int = 64 * 1024 * 1024,
) -> Path:
    """Create a verified, atomic backup set for both SQLite databases."""
    if retention_count < 1 or max_size_bytes < 1:
        raise ValueError("Backup retention count and size limit must be positive")
    sources = {
        "jersey.db": main_database.expanduser().resolve(),
        "reddit_state.sqlite3": reddit_database.expanduser().resolve(),
    }
    for source in sources.values():
        _require_database(source)
    estimated_size = sum(_database_size_estimate(source) for source in sources.values())
    if estimated_size > max_size_bytes:
        raise OSError(
            f"Estimated backup size ({estimated_size} bytes) exceeds the "
            f"configured backup limit ({max_size_bytes} bytes)."
        )

    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".jersey-backup-set-", suffix=".tmp", dir=directory
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink()
    temporary.mkdir(mode=0o700)
    destination = directory / f"jersey-{timestamp}"
    try:
        manifest: dict[str, object] = {
            "created_at": datetime.now(UTC).isoformat(),
            "databases": {},
        }
        database_manifest = manifest["databases"]
        if not isinstance(database_manifest, dict):
            raise TypeError("Backup manifest databases field must be an object.")
        for filename, source in sources.items():
            target = temporary / filename
            _copy_database(source, target)
            database_manifest[filename] = {
                "size_bytes": target.stat().st_size,
                "integrity": "ok",
            }
        manifest_path = temporary / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o600)
        snapshot_size = sum(item.stat().st_size for item in temporary.iterdir())
        if snapshot_size > max_size_bytes:
            raise OSError(
                f"New backup set ({snapshot_size} bytes) exceeds the "
                f"configured backup limit ({max_size_bytes} bytes)."
            )
        os.replace(temporary, destination)
        os.chmod(destination, 0o700)
    finally:
        if temporary.exists():
            for item in temporary.iterdir():
                item.unlink(missing_ok=True)
            temporary.rmdir()

    # Prune only complete verified sets, and never remove the newest set.
    snapshots = sorted(
        (item for item in directory.glob("jersey-*") if item.is_dir()),
        key=lambda item: item.name,
        reverse=True,
    )
    retained: list[Path] = []
    retained_size = 0
    for snapshot in snapshots:
        size = sum(item.stat().st_size for item in snapshot.iterdir() if item.is_file())
        if len(retained) < retention_count and retained_size + size <= max_size_bytes:
            retained.append(snapshot)
            retained_size += size
        else:
            for item in snapshot.iterdir():
                if item.is_file():
                    item.unlink(missing_ok=True)
            snapshot.rmdir()
    return destination


def backup_database(
    source: Path,
    directory: Path,
    *,
    retention_days: int = 14,
    max_size_bytes: int = 64 * 1024 * 1024,
) -> Path:
    """Create and verify a consistent SQLite backup before pruning old copies."""
    source = source.expanduser().resolve()
    directory = directory.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"SQLite database does not exist: {source}")
    if retention_days < 1 or max_size_bytes < 1:
        raise ValueError("Backup retention days and size limit must be positive")
    estimated_size = _database_size_estimate(source)
    if estimated_size > max_size_bytes:
        raise OSError(
            f"Estimated backup size ({estimated_size} bytes) exceeds the "
            f"configured backup limit ({max_size_bytes} bytes)."
        )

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
        snapshot_size = temporary.stat().st_size
        if snapshot_size > max_size_bytes:
            raise OSError(
                f"New backup ({snapshot_size} bytes) exceeds the configured "
                f"backup limit ({max_size_bytes} bytes)."
            )
        os.replace(temporary, destination)
        os.chmod(destination, 0o600)
    finally:
        temporary.unlink(missing_ok=True)

    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    backups = sorted(
        directory.glob("jersey-*.sqlite3"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    retained_size = 0
    for old_backup in backups:
        try:
            size = old_backup.stat().st_size
            if old_backup == destination:
                retained_size += size
                continue
            modified = datetime.fromtimestamp(old_backup.stat().st_mtime, UTC)
            if modified >= cutoff and retained_size + size <= max_size_bytes:
                retained_size += size
            else:
                old_backup.unlink()
        except OSError:
            continue
    return destination


def restore_database(
    backup: Path,
    target: Path,
    *,
    pre_restore_directory: Path,
    pre_restore_max_size_bytes: int = 64 * 1024 * 1024,
) -> Path | None:
    """Restore a verified SQLite backup atomically; preserve the pre-restore database."""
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
        pre_restore = backup_database(
            target,
            pre_restore_directory,
            max_size_bytes=pre_restore_max_size_bytes,
        )

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.restore-", suffix=".tmp", dir=target.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        _copy_database(backup, temporary)
        if target.exists():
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
    backup_parser.add_argument("--max-size-mb", type=int, default=settings.backup_max_size_mb)

    all_parser = subparsers.add_parser("backup-all")
    all_parser.add_argument("--directory", type=Path, default=settings.backup_directory)
    all_parser.add_argument("--retention-count", type=int, default=settings.backup_retention_count)
    all_parser.add_argument("--max-size-mb", type=int, default=settings.backup_max_size_mb)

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
        print(
            backup_database(
                args.source,
                args.directory,
                retention_days=args.retention_days,
                max_size_bytes=args.max_size_mb * 1024 * 1024,
            )
        )
        return
    if args.action == "backup-all":
        result = backup_databases(
            _database_path(settings.database_url),
            settings.reddit_state_db,
            args.directory,
            retention_count=args.retention_count,
            max_size_bytes=args.max_size_mb * 1024 * 1024,
        )
        print(result)
        return
    if not args.offline_confirmed:
        parser.error("restore requires --offline-confirmed; stop the bot before restoring")
    pre_restore = restore_database(
        args.backup,
        args.target,
        pre_restore_directory=args.pre_restore_directory,
        pre_restore_max_size_bytes=settings.backup_max_size_mb * 1024 * 1024,
    )
    if pre_restore:
        print(f"Pre-restore backup: {pre_restore}")
    print(f"Restored database: {args.target.resolve()}")


if __name__ == "__main__":
    main()
