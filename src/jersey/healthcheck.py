from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from sqlalchemy.engine import make_url

from jersey.config import settings


def _bot_process_exists(proc_root: Path = Path("/proc")) -> bool:
    children_path = proc_root / "1/task/1/children"
    try:
        child_pids = children_path.read_text(encoding="ascii").split()
    except OSError:
        return False

    for pid in child_pids:
        try:
            command_line = (proc_root / pid / "cmdline").read_bytes()
        except OSError:
            continue
        if b"-m\x00jersey" in command_line:
            return True
    return False


def _database_is_healthy(database_url: str) -> bool:
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite") or not url.database or url.database == ":memory:":
        return False
    path = Path(url.database).expanduser().resolve()
    if not path.is_file():
        return False

    try:
        with closing(
            sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
        ) as connection:
            connection.execute("PRAGMA busy_timeout=5000")
            row = connection.execute(
                "SELECT version_num FROM alembic_version LIMIT 1"
            ).fetchone()
            return row is not None
    except sqlite3.DatabaseError:
        return False


def is_healthy(
    *,
    proc_root: Path = Path("/proc"),
    database_url: str = settings.database_url,
) -> bool:
    return _bot_process_exists(proc_root) and _database_is_healthy(database_url)


def main() -> int:
    return 0 if is_healthy() else 1


if __name__ == "__main__":
    sys.exit(main())
