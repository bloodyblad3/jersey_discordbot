from __future__ import annotations

import sqlite3

from jersey.healthcheck import _bot_process_exists, _database_is_healthy, is_healthy


def test_healthcheck_detects_bot_process_and_migrated_database(tmp_path) -> None:
    proc_root = tmp_path / "proc"
    children = proc_root / "1/task/1/children"
    children.parent.mkdir(parents=True)
    children.write_text("42", encoding="ascii")
    process = proc_root / "42"
    process.mkdir(parents=True)
    (process / "cmdline").write_bytes(b"/usr/local/bin/uv\x00run\x00python\x00-m\x00jersey")

    database = tmp_path / "jersey.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE alembic_version (version_num VARCHAR NOT NULL)")
        connection.execute("INSERT INTO alembic_version VALUES ('0004_reminder_delivery')")

    assert _bot_process_exists(proc_root)
    assert _database_is_healthy(f"sqlite:///{database}")
    assert is_healthy(proc_root=proc_root, database_url=f"sqlite:///{database}")


def test_healthcheck_fails_closed_for_missing_process_or_unmigrated_database(tmp_path) -> None:
    proc_root = tmp_path / "proc"
    children = proc_root / "1/task/1/children"
    children.parent.mkdir(parents=True)
    children.write_text("", encoding="ascii")
    database = tmp_path / "jersey.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")

    assert not _bot_process_exists(proc_root)
    assert not _database_is_healthy(f"sqlite:///{database}")
    assert not is_healthy(proc_root=proc_root, database_url=f"sqlite:///{database}")
